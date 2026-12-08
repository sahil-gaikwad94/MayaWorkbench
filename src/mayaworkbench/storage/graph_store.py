"""Storage for the engineering world model (WP2).

Plain relational tables, not a graph database: the traversal this workbench
performs is bounded (a handful of hops inside one snapshot), and a graph
extension would add a second query language to a product whose whole point is
that every fact can be explained from SQL.

The store owns no policy. It does not decide what is current, what is trusted or
what a traversal may cost — those live in ``indexing/graph_updates.py`` and
``indexing/graph_queries.py``.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Iterable, Sequence

from mayaworkbench.domain.enums import (
    EdgeConfidence,
    GraphDirection,
    GraphProjection,
)
from mayaworkbench.domain.models import utcnow
from mayaworkbench.domain.world_model import (
    GraphEdge,
    GraphIngestion,
    GraphNode,
    GraphStats,
)
from mayaworkbench.storage.db import Database


def _json(value: Any) -> str:
    return json.dumps(value or {}, sort_keys=True, separators=(",", ":"))


def _row_to_node(row: Any) -> GraphNode:
    return GraphNode(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        snapshot_id=row["snapshot_id"],
        projection=GraphProjection(str(row["projection"])),
        node_type=str(row["node_type"]),
        key=str(row["key"]),
        label=str(row["label"]),
        path=row["path"],
        line=row["line"],
        confidence=EdgeConfidence(str(row["confidence"])),
        provenance=str(row["provenance"]),
        source_version=str(row["source_version"]),
        attrs=json.loads(row["attrs_json"] or "{}"),
    )


def _row_to_edge(row: Any) -> GraphEdge:
    return GraphEdge(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        snapshot_id=row["snapshot_id"],
        projection=GraphProjection(str(row["projection"])),
        source_id=str(row["source_id"]),
        target_id=str(row["target_id"]),
        relation=str(row["relation"]),
        confidence=EdgeConfidence(str(row["confidence"])),
        provenance=str(row["provenance"]),
        source_version=str(row["source_version"]),
        line=row["line"],
        evidence=json.loads(row["evidence_json"] or "{}"),
    )


class GraphStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------- ingestion
    def upsert_nodes(self, nodes: Sequence[GraphNode]) -> int:
        if not nodes:
            return 0
        now = utcnow().isoformat()
        rows = [
            (
                node.id,
                node.project_id,
                node.snapshot_id,
                node.projection.value,
                node.node_type.value,
                node.key,
                node.label,
                node.path,
                node.line,
                node.confidence.value,
                node.provenance.value,
                node.source_version,
                _json(node.attrs),
                now,
                now,
            )
            for node in nodes
        ]
        self.db.executemany(
            """
            INSERT INTO graph_nodes (
                id, project_id, snapshot_id, projection, node_type, key, label,
                path, line, confidence, provenance, source_version, attrs_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                snapshot_id = excluded.snapshot_id,
                projection = excluded.projection,
                label = excluded.label,
                path = excluded.path,
                line = excluded.line,
                confidence = excluded.confidence,
                provenance = excluded.provenance,
                source_version = excluded.source_version,
                attrs_json = excluded.attrs_json,
                updated_at = excluded.updated_at
            """,
            rows,
        )
        return len(rows)

    def upsert_edges(self, edges: Sequence[GraphEdge]) -> int:
        if not edges:
            return 0
        now = utcnow().isoformat()
        rows = [
            (
                edge.id,
                edge.project_id,
                edge.snapshot_id,
                edge.projection.value,
                edge.source_id,
                edge.target_id,
                edge.relation.value,
                edge.confidence.value,
                edge.provenance.value,
                edge.source_version,
                edge.line,
                _json(edge.evidence),
                now,
                now,
            )
            for edge in edges
        ]
        self.db.executemany(
            """
            INSERT INTO graph_edges (
                id, project_id, snapshot_id, projection, source_id, target_id,
                relation, confidence, provenance, source_version, line,
                evidence_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                snapshot_id = excluded.snapshot_id,
                projection = excluded.projection,
                relation = excluded.relation,
                confidence = excluded.confidence,
                provenance = excluded.provenance,
                source_version = excluded.source_version,
                line = excluded.line,
                evidence_json = excluded.evidence_json,
                updated_at = excluded.updated_at
            """,
            rows,
        )
        return len(rows)

    def delete_projection_edges(
        self, project_id: str, snapshot_id: str, projection: GraphProjection | str
    ) -> int:
        value = getattr(projection, "value", str(projection))
        row = self.db.fetchone(
            "SELECT COUNT(*) FROM graph_edges WHERE project_id = ? AND snapshot_id = ? "
            "AND projection = ?",
            (project_id, snapshot_id, value),
        )
        count = int(row[0]) if row else 0
        self.db.execute(
            "DELETE FROM graph_edges WHERE project_id = ? AND snapshot_id = ? AND projection = ?",
            (project_id, snapshot_id, value),
        )
        return count

    def invalidate_projection(
        self, project_id: str, snapshot_id: str, projection: GraphProjection | str
    ) -> dict[str, int]:
        """Remove every row of one projection and its ingestion record.

        Removing the rows (rather than keeping them flagged) is deliberate: an
        invalidated projection must contribute nothing at all, so a query can
        never mix invalidated facts into an answer while reporting the rest as
        current.
        """

        value = getattr(projection, "value", str(projection))
        removed_edges = self.delete_projection_edges(project_id, snapshot_id, value)
        node_row = self.db.fetchone(
            "SELECT COUNT(*) FROM graph_nodes WHERE project_id = ? AND snapshot_id = ? "
            "AND projection = ?",
            (project_id, snapshot_id, value),
        )
        removed_nodes = int(node_row[0]) if node_row else 0
        self.db.execute(
            "DELETE FROM graph_nodes WHERE project_id = ? AND snapshot_id = ? AND projection = ?",
            (project_id, snapshot_id, value),
        )
        self.db.execute(
            "DELETE FROM graph_ingestions WHERE project_id = ? AND snapshot_id = ? AND projection = ?",
            (project_id, snapshot_id, value),
        )
        return {"edges": removed_edges, "nodes": removed_nodes}

    def purge_other_snapshots(self, project_id: str, snapshot_id: str) -> dict[str, int]:
        """Keep one snapshot's graph per project.

        Two snapshots' edges would otherwise share node ids and make
        ``UNIQUE (source_id, target_id, relation, provenance)`` ambiguous: the
        same relation from two snapshots is one row, and the older one would win
        or silently block the newer. One graph at a time is also the honest
        reading of "these rows describe the pinned snapshot".
        """

        edge_row = self.db.fetchone(
            "SELECT COUNT(*) FROM graph_edges WHERE project_id = ? "
            "AND snapshot_id IS NOT NULL AND snapshot_id != ?",
            (project_id, snapshot_id),
        )
        node_row = self.db.fetchone(
            "SELECT COUNT(*) FROM graph_nodes WHERE project_id = ? "
            "AND snapshot_id IS NOT NULL AND snapshot_id != ?",
            (project_id, snapshot_id),
        )
        edges = int(edge_row[0]) if edge_row else 0
        nodes = int(node_row[0]) if node_row else 0
        self.db.execute(
            "DELETE FROM graph_edges WHERE project_id = ? "
            "AND snapshot_id IS NOT NULL AND snapshot_id != ?",
            (project_id, snapshot_id),
        )
        self.db.execute(
            "DELETE FROM graph_nodes WHERE project_id = ? "
            "AND snapshot_id IS NOT NULL AND snapshot_id != ?",
            (project_id, snapshot_id),
        )
        self.db.execute(
            "DELETE FROM graph_ingestions WHERE project_id = ? AND snapshot_id != ?",
            (project_id, snapshot_id),
        )
        return {"edges": edges, "nodes": nodes}

    def prune_nodes(
        self,
        project_id: str,
        snapshot_id: str,
        projection: GraphProjection | str,
        keep_ids: Iterable[str],
    ) -> int:
        """Delete nodes of one projection that no longer exist in the source."""

        value = getattr(projection, "value", str(projection))
        keep = list(dict.fromkeys(keep_ids))
        rows = self.db.fetchall(
            "SELECT id FROM graph_nodes WHERE project_id = ? AND snapshot_id = ? "
            "AND projection = ?",
            (project_id, snapshot_id, value),
        )
        stale = [str(row["id"]) for row in rows if str(row["id"]) not in set(keep)]
        if stale:
            self.db.executemany(
                "DELETE FROM graph_nodes WHERE id = ?", [(node_id,) for node_id in stale]
            )
        return len(stale)

    def record_ingestion(self, ingestion: GraphIngestion) -> None:
        self.db.execute(
            """
            INSERT INTO graph_ingestions (
                id, project_id, snapshot_id, projection, source_version,
                node_count, edge_count, digest, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, snapshot_id, projection) DO UPDATE SET
                source_version = excluded.source_version,
                node_count = excluded.node_count,
                edge_count = excluded.edge_count,
                digest = excluded.digest,
                ingested_at = excluded.ingested_at
            """,
            (
                f"{ingestion.project_id}:{ingestion.snapshot_id}:{ingestion.projection.value}",
                ingestion.project_id,
                ingestion.snapshot_id,
                ingestion.projection.value,
                ingestion.source_version,
                ingestion.node_count,
                ingestion.edge_count,
                ingestion.digest,
                ingestion.ingested_at.isoformat(),
            ),
        )

    def ingestions(self, project_id: str, snapshot_id: str) -> dict[str, GraphIngestion]:
        rows = self.db.fetchall(
            "SELECT * FROM graph_ingestions WHERE project_id = ? AND snapshot_id = ?",
            (project_id, snapshot_id),
        )
        out: dict[str, GraphIngestion] = {}
        for row in rows:
            ingestion = GraphIngestion(
                project_id=str(row["project_id"]),
                snapshot_id=str(row["snapshot_id"]),
                projection=GraphProjection(str(row["projection"])),
                source_version=str(row["source_version"]),
                node_count=int(row["node_count"]),
                edge_count=int(row["edge_count"]),
                digest=str(row["digest"]),
                ingested_at=datetime.fromisoformat(str(row["ingested_at"])),
            )
            out[ingestion.projection.value] = ingestion
        return out

    # ----------------------------------------------------------------- reads
    def get_node(self, node_id: str) -> GraphNode | None:
        row = self.db.fetchone("SELECT * FROM graph_nodes WHERE id = ?", (node_id,))
        return None if row is None else _row_to_node(row)

    def find_nodes(
        self,
        project_id: str,
        *,
        node_type: str | None = None,
        path: str | None = None,
        key: str | None = None,
        label_like: str | None = None,
        snapshot_id: str | None = None,
        limit: int = 25,
    ) -> list[GraphNode]:
        clauses = ["project_id = ?"]
        params: list[Any] = [project_id]
        if node_type:
            clauses.append("node_type = ?")
            params.append(node_type)
        if path:
            clauses.append("path = ?")
            params.append(path)
        if key:
            clauses.append("key = ?")
            params.append(key)
        if label_like:
            clauses.append("(label LIKE ? ESCAPE '\\\\' OR key LIKE ? ESCAPE '\\\\')")
            pattern = "%" + label_like.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params.extend([pattern, pattern])
        if snapshot_id:
            clauses.append("snapshot_id = ?")
            params.append(snapshot_id)
        params.append(limit)
        rows = self.db.fetchall(
            f"SELECT * FROM graph_nodes WHERE {' AND '.join(clauses)} "
            "ORDER BY node_type, label, id LIMIT ?",
            params,
        )
        return [_row_to_node(row) for row in rows]

    def node_ids(self, project_id: str, snapshot_id: str | None = None) -> set[str]:
        """Ids of all node rows for a project, optionally snapshot-scoped."""

        sql = "SELECT id FROM graph_nodes WHERE project_id = ?"
        params: list[Any] = [project_id]
        if snapshot_id is not None:
            sql += " AND snapshot_id = ?"
            params.append(snapshot_id)
        rows = self.db.fetchall(sql, params)
        return {str(row["id"]) for row in rows}

    def projection_counts(
        self, project_id: str, snapshot_id: str
    ) -> dict[str, tuple[int, int]]:
        """``(nodes, edges)`` per projection for one snapshot."""

        sql = """
            SELECT p.projection,
                   (SELECT COUNT(*) FROM graph_nodes n
                     WHERE n.project_id = ? AND n.snapshot_id = ? AND n.projection = p.projection) AS nodes,
                   (SELECT COUNT(*) FROM graph_edges e
                     WHERE e.project_id = ? AND e.snapshot_id = ? AND e.projection = p.projection) AS edges
            FROM (SELECT DISTINCT projection FROM graph_nodes
                   WHERE project_id = ? AND snapshot_id = ?) AS p
        """
        params: list[Any] = [
            project_id, snapshot_id,
            project_id, snapshot_id,
            project_id, snapshot_id,
        ]
        out: dict[str, tuple[int, int]] = {}
        for row in self.db.fetchall(sql, params):
            out[str(row["projection"])] = (int(row["nodes"]), int(row["edges"]))
        for row in self.db.fetchall(
            "SELECT DISTINCT projection FROM graph_edges WHERE project_id = ? AND snapshot_id = ?",
            (project_id, snapshot_id),
        ):
            value = str(row["projection"])
            if value not in out:
                nodes = self.db.fetchone(
                    "SELECT COUNT(*) FROM graph_nodes WHERE project_id = ? AND snapshot_id = ? AND projection = ?",
                    (project_id, snapshot_id, value),
                )
                edges = self.db.fetchone(
                    "SELECT COUNT(*) FROM graph_edges WHERE project_id = ? AND snapshot_id = ? AND projection = ?",
                    (project_id, snapshot_id, value),
                )
                out[value] = (
                    int(nodes[0]) if nodes else 0,
                    int(edges[0]) if edges else 0,
                )
        return out

    def neighbours(
        self,
        node_id: str,
        *,
        direction: GraphDirection,
        relations: Sequence[str] | None = None,
        min_confidence: str = EdgeConfidence.LOW.value,
        limit: int = 500,
    ) -> list[tuple[GraphEdge, GraphNode]]:
        """Return ``(edge, other_endpoint)`` pairs in one deterministic order."""

        out: list[tuple[GraphEdge, GraphNode]] = []
        where = (
            "e.target_id = ?"
            if direction == GraphDirection.DEPENDENTS
            else "e.source_id = ?"
        )
        sql = (
            "SELECT e.id, e.project_id, e.snapshot_id, e.projection, e.source_id, "
            "e.target_id, e.relation, e.confidence, e.provenance, e.source_version, "
            "e.line, e.evidence_json FROM graph_edges e WHERE " + where
        )
        params: list[Any] = [node_id]
        if relations:
            placeholders = ", ".join("?" for _ in relations)
            sql += f" AND e.relation IN ({placeholders})"
            params.extend(list(relations))
        rank_of = {"HIGH": 2, "MEDIUM": 1, "LOW": 0}
        floor = rank_of.get(min_confidence, 0)
        sql += (
            " AND (CASE e.confidence WHEN 'HIGH' THEN 2"
            " WHEN 'MEDIUM' THEN 1 ELSE 0 END) >= ?"
        )
        params.append(floor)
        params.append(limit)
        sql += " ORDER BY e.relation, e.confidence DESC, e.target_id, e.source_id LIMIT ?"
        rows = self.db.fetchall(sql, params)
        for row in rows:
            edge = _row_to_edge(row)
            other_id = edge.source_id if direction == GraphDirection.DEPENDENTS else edge.target_id
            node = self.get_node(other_id)
            if node is None:  # pragma: no cover - cascading delete race
                continue
            out.append((edge, node))
        return out

    def stats(self, project_id: str, snapshot_id: str | None = None) -> GraphStats:
        node_clause = "project_id = ?"
        node_params: list[Any] = [project_id]
        edge_clause = "project_id = ?"
        edge_params: list[Any] = [project_id]
        if snapshot_id:
            node_clause += " AND snapshot_id = ?"
            node_params.append(snapshot_id)
            edge_clause += " AND snapshot_id = ?"
            edge_params.append(snapshot_id)

        nodes_by_type = {
            str(row["node_type"]): int(row["n"])
            for row in self.db.fetchall(
                f"SELECT node_type, COUNT(*) AS n FROM graph_nodes WHERE {node_clause} "
                "GROUP BY node_type",
                node_params,
            )
        }
        edges_by_relation = {
            str(row["relation"]): int(row["n"])
            for row in self.db.fetchall(
                f"SELECT relation, COUNT(*) AS n FROM graph_edges WHERE {edge_clause} "
                "GROUP BY relation",
                edge_params,
            )
        }
        edges_by_confidence = {
            str(row["confidence"]): int(row["n"])
            for row in self.db.fetchall(
                f"SELECT confidence, COUNT(*) AS n FROM graph_edges WHERE {edge_clause} "
                "GROUP BY confidence",
                edge_params,
            )
        }
        edges_by_projection = {
            str(row["projection"]): int(row["n"])
            for row in self.db.fetchall(
                f"SELECT projection, COUNT(*) AS n FROM graph_edges WHERE {edge_clause} "
                "GROUP BY projection",
                edge_params,
            )
        }
        return GraphStats(
            project_id=project_id,
            snapshot_id=snapshot_id,
            nodes_by_type=nodes_by_type,
            edges_by_relation=edges_by_relation,
            edges_by_confidence=edges_by_confidence,
            edges_by_projection=edges_by_projection,
            total_nodes=sum(nodes_by_type.values()),
            total_edges=sum(edges_by_relation.values()),
        )

    def relations_present(self, project_id: str, snapshot_id: str) -> set[str]:
        rows = self.db.fetchall(
            "SELECT DISTINCT relation FROM graph_edges WHERE project_id = ? AND snapshot_id = ?",
            (project_id, snapshot_id),
        )
        return {str(row["relation"]) for row in rows}


__all__ = ["GraphStore"]
