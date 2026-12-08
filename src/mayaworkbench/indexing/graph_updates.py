"""Ingestion and freshness for the engineering world model (WP2).

Ingestion is per projection and idempotent: rows are keyed by content-derived
ids, a projection whose source digest is unchanged is skipped entirely, and a
re-run of a changed projection replaces exactly that projection's edges.

Freshness is checked by recomputing each projection's digest from its sources
and comparing it with the digest recorded at ingestion time. A stale projection
is never served: :meth:`GraphUpdater.require_current` raises instead, because an
out-of-date graph answering a question confidently is worse than no answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Sequence

from pydantic import BaseModel, Field

from mayaworkbench.domain.enums import GraphFreshness, GraphProjection
from mayaworkbench.domain.world_model import (
    GraphFreshnessReport,
    GraphIngestion,
)
from mayaworkbench.errors import GraphNotBuiltError, GraphStaleError
from mayaworkbench.indexing.world_model import WorldModelBuilder
from mayaworkbench.storage.graph_store import GraphStore

#: Dependency order. ``TASK`` precedes ``EXPERIMENT`` because an experiment can
#: point at the task it serves; ``INDEX`` precedes everything because research,
#: patches and claims resolve their code targets against it.
PROJECTION_ORDER: tuple[GraphProjection, ...] = (
    GraphProjection.INDEX,
    GraphProjection.RESEARCH,
    GraphProjection.TASK,
    GraphProjection.EXPERIMENT,
)

#: Projections that depend on the index resolving paths and symbols.
_DEPENDENT_ON_INDEX: tuple[GraphProjection, ...] = (
    GraphProjection.RESEARCH,
    GraphProjection.TASK,
    GraphProjection.EXPERIMENT,
)


class ProjectionOutcome(BaseModel):
    projection: GraphProjection
    action: str
    digest: str
    nodes: int = 0
    edges: int = 0
    unresolved: int = 0


class GraphIngestReport(BaseModel):
    project_id: str
    snapshot_id: str
    forced: bool = False
    projections: dict[str, ProjectionOutcome] = Field(default_factory=dict)
    invalidated: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def ingested(self) -> int:
        return sum(1 for item in self.projections.values() if item.action == "ingested")

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.projections.values() if item.action == "skipped")

    @property
    def total_nodes(self) -> int:
        return sum(item.nodes for item in self.projections.values())

    @property
    def total_edges(self) -> int:
        return sum(item.edges for item in self.projections.values())


@dataclass
class InvalidationReport:
    project_id: str
    snapshot_id: str
    removed: dict[str, dict[str, int]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        return {
            "project_id": self.project_id,
            "snapshot_id": self.snapshot_id,
            "removed": self.removed,
            "removed_nodes": sum(item.get("nodes", 0) for item in self.removed.values()),
            "removed_edges": sum(item.get("edges", 0) for item in self.removed.values()),
        }


class GraphUpdater:
    def __init__(self, *, graph: GraphStore, builder: WorldModelBuilder) -> None:
        self.graph = graph
        self.builder = builder

    # ------------------------------------------------------------- ingestion
    def ingest(
        self,
        project_id: str,
        snapshot_id: str,
        *,
        projections: Sequence[GraphProjection] | None = None,
        force: bool = False,
    ) -> GraphIngestReport:
        requested = self._ordered(projections)
        report = GraphIngestReport(
            project_id=project_id, snapshot_id=snapshot_id, forced=force
        )

        purged = self.graph.purge_other_snapshots(project_id, snapshot_id)
        if purged["nodes"] or purged["edges"]:
            report.notes.append(
                "Removed rows from other snapshots: the graph describes one pinned "
                f"snapshot at a time ({purged['nodes']} nodes, {purged['edges']} edges)."
            )

        previous = self.graph.ingestions(project_id, snapshot_id)
        known_ids = self.graph.node_ids(project_id, snapshot_id)

        for projection in requested:
            digest = self.builder.digest(projection, project_id, snapshot_id)
            recorded = previous.get(projection.value)
            if recorded is not None and recorded.digest == digest and not force:
                report.projections[projection.value] = ProjectionOutcome(
                    projection=projection,
                    action="skipped",
                    digest=digest,
                    nodes=recorded.node_count,
                    edges=recorded.edge_count,
                )
                continue

            build = self._build(projection, project_id, snapshot_id, known_ids)
            removed_edges = self.graph.delete_projection_edges(
                project_id, snapshot_id, projection
            )
            pruned = self.graph.prune_nodes(
                project_id,
                snapshot_id,
                projection,
                [node.id for node in build.nodes],
            )
            if pruned:
                # A node that no longer exists takes its edges with it. Every
                # projection that could point at it is invalidated rather than
                # left claiming to be current with missing relations.
                invalidated = self.invalidate(project_id, snapshot_id, _DEPENDENT_ON_INDEX)
                report.invalidated.extend(
                    name for name in invalidated.removed if name not in report.invalidated
                )
                known_ids = self.graph.node_ids(project_id, snapshot_id)
                report.notes.append(
                    f"{pruned} node(s) left the {projection.value} projection; dependent "
                    "projections were invalidated instead of keeping dangling evidence."
                )

            nodes = self.graph.upsert_nodes(build.nodes)
            edges = self.graph.upsert_edges(build.edges)
            self.graph.record_ingestion(
                GraphIngestion(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=projection,
                    node_count=nodes,
                    edge_count=edges,
                    digest=digest,
                )
            )
            known_ids |= {node.id for node in build.nodes}
            report.projections[projection.value] = ProjectionOutcome(
                projection=projection,
                action="ingested",
                digest=digest,
                nodes=nodes,
                edges=edges,
                unresolved=build.unresolved,
            )
            report.notes.extend(build.notes)
            if removed_edges and not edges:
                report.notes.append(
                    f"{projection.value}: removed {removed_edges} edge(s) and wrote none."
                )
        return report

    def _build(
        self,
        projection: GraphProjection,
        project_id: str,
        snapshot_id: str,
        known_ids: set[str],
    ):
        if projection == GraphProjection.INDEX:
            return self.builder.build_index(project_id, snapshot_id)
        if projection == GraphProjection.RESEARCH:
            return self.builder.build_research(
                project_id, snapshot_id, known_ids=known_ids
            )
        if projection == GraphProjection.TASK:
            return self.builder.build_tasks(project_id, snapshot_id, known_ids=known_ids)
        return self.builder.build_experiments(
            project_id, snapshot_id, known_ids=known_ids
        )

    def _ordered(
        self, projections: Sequence[GraphProjection] | None
    ) -> tuple[GraphProjection, ...]:
        if not projections:
            return PROJECTION_ORDER
        wanted = {GraphProjection(item) for item in projections}
        return tuple(item for item in PROJECTION_ORDER if item in wanted)

    # ------------------------------------------------------------- freshness
    def freshness(self, project_id: str, snapshot_id: str) -> GraphFreshnessReport:
        report = GraphFreshnessReport(project_id=project_id, snapshot_id=snapshot_id)
        ingestions = self.graph.ingestions(project_id, snapshot_id)
        counts = self.graph.projection_counts(project_id, snapshot_id)
        report.nodes = sum(item[0] for item in counts.values())
        report.edges = sum(item[1] for item in counts.values())

        for projection in PROJECTION_ORDER:
            recorded = ingestions.get(projection.value)
            if recorded is None:
                report.projection[projection.value] = GraphFreshness.MISSING.value
                continue
            nodes, edges = counts.get(projection.value, (0, 0))
            digest = self.builder.digest(projection, project_id, snapshot_id)
            if digest != recorded.digest:
                report.projection[projection.value] = GraphFreshness.STALE.value
                report.notes.append(
                    f"{projection.value} sources changed after ingestion "
                    f"({recorded.node_count} nodes / {recorded.edge_count} edges recorded)."
                )
            elif nodes != recorded.node_count or edges != recorded.edge_count:
                report.projection[projection.value] = GraphFreshness.STALE.value
                report.notes.append(
                    f"{projection.value} row counts do not match its ingestion record "
                    f"({nodes}/{edges} present, {recorded.node_count}/{recorded.edge_count} recorded)."
                )
            else:
                report.projection[projection.value] = GraphFreshness.CURRENT.value

        present = [
            value
            for value in report.projection.values()
            if value != GraphFreshness.MISSING.value
        ]
        report.current = bool(present) and all(
            value == GraphFreshness.CURRENT.value for value in present
        )
        if not present:
            report.notes.append(
                "The world model has no rows for this snapshot. Run `maya graph ingest`."
            )
        return report

    def require_current(self, project_id: str, snapshot_id: str) -> GraphFreshnessReport:
        report = self.freshness(project_id, snapshot_id)
        stale = [
            name
            for name, value in report.projection.items()
            if value == GraphFreshness.STALE.value
        ]
        if stale:
            raise GraphStaleError(
                "The world model is stale for this snapshot: " + ", ".join(sorted(stale)),
                hint="Run `maya graph ingest` to rebuild it, then retry.",
            )
        if not report.current:
            raise GraphNotBuiltError(
                "The world model has not been built for this snapshot",
                hint="Run `maya graph ingest`, then retry.",
            )
        return report

    # ---------------------------------------------------------- invalidation
    def invalidate(
        self,
        project_id: str,
        snapshot_id: str,
        projections: Iterable[GraphProjection] | None = None,
    ) -> InvalidationReport:
        report = InvalidationReport(project_id=project_id, snapshot_id=snapshot_id)
        for projection in self._ordered(projections):
            report.removed[projection.value] = self.graph.invalidate_projection(
                project_id, snapshot_id, projection
            )
        return report


__all__ = [
    "PROJECTION_ORDER",
    "GraphUpdater",
    "GraphIngestReport",
    "ProjectionOutcome",
    "InvalidationReport",
]
