"""WP2 world model property-style tests: determinism, budgets, invalidation."""

from __future__ import annotations

from mayaworkbench.domain.enums import GraphNodeType, GraphProjection, GraphRelation
from mayaworkbench.indexing.graph_updates import GraphUpdater
from mayaworkbench.indexing.world_model import ProjectionBuild
from mayaworkbench.storage.graph_store import GraphStore
from tests.test_world_model import (
    common_builds,
    make_edge,
    make_env,
    make_node,
    service_for,
)

ALL_PROJECTIONS = (
    GraphProjection.INDEX,
    GraphProjection.RESEARCH,
    GraphProjection.TASK,
    GraphProjection.EXPERIMENT,
)


class MutableFakeBuilder:
    """FakeBuilder whose digest follows the current build."""

    def __init__(self) -> None:
        self.builds: dict = {}

    def set(self, projection, build: ProjectionBuild) -> None:
        self.builds[projection] = build

    def digest(self, projection, project_id, snapshot_id) -> str:
        build = self.builds.get(projection)
        if build is None or not build.digest:
            return f"digest:{projection.value}"
        return build.digest

    def _get(self, projection) -> ProjectionBuild:
        if projection not in self.builds:
            self.builds[projection] = ProjectionBuild(projection=projection)
        return self.builds[projection]

    def build_index(self, project_id, snapshot_id, known_ids=None):
        return self._get(GraphProjection.INDEX)

    def build_research(self, project_id, snapshot_id, known_ids=None):
        return self._get(GraphProjection.RESEARCH)

    def build_tasks(self, project_id, snapshot_id, known_ids=None):
        return self._get(GraphProjection.TASK)

    def build_experiments(self, project_id, snapshot_id, known_ids=None):
        return self._get(GraphProjection.EXPERIMENT)


def chain_env(pid, sid):
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    lib.snapshot_id = sid
    test = make_node(
        pid,
        "tests/test_lib.py",
        node_type=GraphNodeType.TEST,
        path="tests/test_lib.py",
    )
    test.snapshot_id = sid
    edge = make_edge(pid, test, lib, GraphRelation.IMPORTS)
    edge.snapshot_id = sid
    return lib, test, edge


def test_ingest_is_deterministic_and_idempotent(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid, sid = project.id, "snap_1"
    lib, test, edge = chain_env(pid, sid)
    graph, updater, service = service_for(db, pid, sid, common_builds(pid, lib, test, edge))
    report = updater.ingest(pid, sid)
    assert report.ingested == 4
    ids_first = set(graph.node_ids(pid, sid))
    counts_first = graph.projection_counts(pid, sid)
    again = updater.ingest(pid, sid)
    assert again.skipped == 4
    assert set(graph.node_ids(pid, sid)) == ids_first
    assert graph.projection_counts(pid, sid) == counts_first


def test_source_change_invalidates_dependents(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid, sid = project.id, "snap_1"
    builder = MutableFakeBuilder()
    lib, test, edge = chain_env(pid, sid)
    for projection in ALL_PROJECTIONS:
        if projection == GraphProjection.INDEX:
            build = ProjectionBuild(
                projection=projection,
                nodes=[lib, test],
                edges=[edge],
                digest="d1",
            )
        else:
            build = ProjectionBuild(projection=projection)
        builder.set(projection, build)
    graph = GraphStore(db)
    updater = GraphUpdater(graph=graph, builder=builder)
    report = updater.ingest(pid, sid)
    assert report.ingested == 4
    assert set(graph.ingestions(pid, sid)) == {p.value for p in ALL_PROJECTIONS}
    # The source file disappears from the index.
    builder.builds[GraphProjection.INDEX].nodes = []
    builder.builds[GraphProjection.INDEX].edges = []
    builder.builds[GraphProjection.INDEX].digest = "d2"
    report = updater.ingest(pid, sid)
    assert report.projections["INDEX"].action == "ingested"
    assert sorted(report.invalidated) == ["EXPERIMENT", "RESEARCH", "TASK"]
    assert set(graph.ingestions(pid, sid)) == {"INDEX"}


def test_traversal_budget_enforced(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid, sid = project.id, "snap_1"
    lib, test, edge = chain_env(pid, sid)
    graph, updater, service = service_for(db, pid, sid, common_builds(pid, lib, test, edge))
    updater.ingest(pid, sid)
    tight = service.explain(pid, sid, "src/lib.py", max_nodes=1)
    assert tight.truncated is True
    assert tight.visited_nodes <= 1
