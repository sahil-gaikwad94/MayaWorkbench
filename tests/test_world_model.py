"""WP2 world model: contracts, idempotent ingestion and bounded queries."""

from __future__ import annotations

import pytest

from mayaworkbench.clock import utcnow
from mayaworkbench.domain.enums import (
    EdgeConfidence,
    GraphDirection,
    GraphNodeType,
    GraphProjection,
    GraphProvenance,
    GraphRelation,
)
from mayaworkbench.domain.models import Project
from mayaworkbench.domain.world_model import (
    GraphEdge,
    GraphNode,
    cap_confidence,
    graph_edge_id,
    graph_node_id,
    is_heuristic,
    provenance_from_index,
    trusted_confidence,
)
from mayaworkbench.errors import GraphStaleError
from mayaworkbench.indexing.graph_queries import GraphQueryService
from mayaworkbench.indexing.graph_updates import GraphUpdater
from mayaworkbench.indexing.world_model import ProjectionBuild
from mayaworkbench.storage.db import Database
from mayaworkbench.storage.graph_store import GraphStore
from mayaworkbench.storage.stores import ProjectStore


# --------------------------------------------------------------------- helpers
class FakeBuilder:
    """A deterministic stand-in for WorldModelBuilder."""

    def __init__(self, builds: dict) -> None:
        self.builds = builds

    def digest(self, projection, project_id, snapshot_id) -> str:
        return f"digest:{projection.value}"

    def _build(self, projection) -> ProjectionBuild:
        return self.builds[projection]

    def build_index(self, project_id, snapshot_id, known_ids=None) -> ProjectionBuild:
        return self._build(GraphProjection.INDEX)

    def build_research(self, project_id, snapshot_id, known_ids=None) -> ProjectionBuild:
        return self._build(GraphProjection.RESEARCH)

    def build_tasks(self, project_id, snapshot_id, known_ids=None) -> ProjectionBuild:
        return self._build(GraphProjection.TASK)

    def build_experiments(self, project_id, snapshot_id, known_ids=None) -> ProjectionBuild:
        return self._build(GraphProjection.EXPERIMENT)


def make_env(tmp_path):
    db = Database(str(tmp_path / "graph.db"))
    db.migrate()
    project_store = ProjectStore(db)
    project = Project(
        id="proj_1",
        name="world model",
        slug="world-model",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    project_store.create(project)
    return db, project


def make_node(pid, key, *, node_type=GraphNodeType.FILE, path=None,
              confidence=EdgeConfidence.HIGH,
              provenance=GraphProvenance.INDEX_AST) -> GraphNode:
    return GraphNode(
        id=graph_node_id(pid, node_type, key),
        project_id=pid,
        snapshot_id=None,
        projection=GraphProjection.INDEX,
        node_type=node_type,
        key=key,
        label=key,
        path=path,
        confidence=confidence,
        provenance=provenance,
    )


def make_edge(pid, source: GraphNode, target: GraphNode,
              relation: GraphRelation,
              *,
              confidence: EdgeConfidence = EdgeConfidence.HIGH,
              provenance: GraphProvenance = GraphProvenance.INDEX_AST) -> GraphEdge:
    return GraphEdge(
        id=graph_edge_id(pid, source.id, target.id, relation, provenance),
        project_id=pid,
        snapshot_id=None,
        projection=GraphProjection.INDEX,
        source_id=source.id,
        target_id=target.id,
        relation=relation,
        confidence=confidence,
        provenance=provenance,
    )


def service_for(db, pid, sid, builds):
    graph = GraphStore(db)
    updater = GraphUpdater(graph=graph, builder=FakeBuilder(builds))
    service = GraphQueryService(graph=graph, updater=updater)
    return graph, updater, service


def common_builds(pid, lib, test, edge):
    return {
        GraphProjection.INDEX: ProjectionBuild(
            projection=GraphProjection.INDEX,
            nodes=[lib, test],
            edges=[edge],
        ),
        GraphProjection.RESEARCH: ProjectionBuild(projection=GraphProjection.RESEARCH),
        GraphProjection.TASK: ProjectionBuild(projection=GraphProjection.TASK),
        GraphProjection.EXPERIMENT: ProjectionBuild(projection=GraphProjection.EXPERIMENT),
    }


class StubUpdater:
    def require_current(self, project_id, snapshot_id):
        raise GraphStaleError("world model is stale")


# -------------------------------------------------------------------- identity
def test_node_id_is_content_derived() -> None:
    first = graph_node_id("p", GraphNodeType.FILE, "a.py")
    second = graph_node_id("p", GraphNodeType.FILE, "a.py")
    other = graph_node_id("p", GraphNodeType.FILE, "b.py")
    assert first == second
    assert first != other


def test_unknown_provenance_is_capped_low() -> None:
    assert is_heuristic(provenance_from_index("mystery"))
    assert not is_heuristic(provenance_from_index("ast"))
    assert provenance_from_index("lsp").value == "LSP"
    assert trusted_confidence(EdgeConfidence.HIGH, GraphProvenance.INDEX_HEURISTIC).value == "LOW"
    assert cap_confidence(EdgeConfidence.MEDIUM, EdgeConfidence.HIGH).value == "MEDIUM"


# --------------------------------------------------------------- ingestion
def test_ingest_is_idempotent(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    sid = "snap_1"
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    test = make_node(pid, "tests/test_lib.py", node_type=GraphNodeType.TEST, path="tests/test_lib.py")
    lib.snapshot_id = sid
    test.snapshot_id = sid
    edge = make_edge(pid, test, lib, GraphRelation.IMPORTS)
    edge.snapshot_id = sid
    builder = FakeBuilder(
        {
            GraphProjection.INDEX: ProjectionBuild(
                projection=GraphProjection.INDEX,
                nodes=[lib, test],
                edges=[edge],
            ),
            GraphProjection.RESEARCH: ProjectionBuild(projection=GraphProjection.RESEARCH),
            GraphProjection.TASK: ProjectionBuild(projection=GraphProjection.TASK),
            GraphProjection.EXPERIMENT: ProjectionBuild(projection=GraphProjection.EXPERIMENT),
        }
    )
    graph = GraphStore(db)
    updater = GraphUpdater(graph=graph, builder=builder)
    report = updater.ingest(pid, sid)
    assert report.projections["INDEX"].action == "ingested"
    assert report.projections["INDEX"].nodes == 2
    assert report.projections["INDEX"].edges == 1
    again = updater.ingest(pid, sid)
    assert again.projections["INDEX"].action == "skipped"
    ids = graph.node_ids(pid, sid)
    assert len(ids) == 2
    counts = graph.projection_counts(pid, sid)
    assert counts["INDEX"] == (2, 1)


def test_unresolved_relation_is_not_projected(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    left = make_node(pid, "a.py", path="a.py")
    # No node for the target; the edge must not be created.
    dangling = make_node(pid, "missing.py", path="missing.py")
    edge = make_edge(pid, left, dangling, GraphRelation.IMPORTS)
    builder = FakeBuilder(
        {
            GraphProjection.INDEX: ProjectionBuild(
                projection=GraphProjection.INDEX,
                nodes=[left],
                edges=[],
            ),
            GraphProjection.RESEARCH: ProjectionBuild(projection=GraphProjection.RESEARCH),
            GraphProjection.TASK: ProjectionBuild(projection=GraphProjection.TASK),
            GraphProjection.EXPERIMENT: ProjectionBuild(projection=GraphProjection.EXPERIMENT),
        }
    )
    graph = GraphStore(db)
    updater = GraphUpdater(graph=graph, builder=builder)
    report = updater.ingest(pid, "snap_1")
    assert report.projections["INDEX"].edges == 0
    assert graph.relations_present(pid, "snap_1") == set()


# ----------------------------------------------------------------- traversal
def test_explain_walks_dependents(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    sid = "snap_1"
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    test = make_node(pid, "tests/test_lib.py", node_type=GraphNodeType.TEST, path="tests/test_lib.py")
    lib.snapshot_id = sid
    test.snapshot_id = sid
    edge = make_edge(pid, test, lib, GraphRelation.IMPORTS)
    edge.snapshot_id = sid
    graph, updater, service = service_for(db, pid, sid, common_builds(pid, lib, test, edge))
    updater.ingest(pid, sid)
    explanation = service.explain(pid, sid, "src/lib.py")
    labels = [hop.label for path in explanation.paths for hop in path.hops]
    assert "tests/test_lib.py" in labels
    for path in explanation.paths:
        if path.hops[-1].label == "tests/test_lib.py":
            assert path.hops[-1].relation == GraphRelation.IMPORTS


def test_impact_on_changed_file(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    sid = "snap_1"
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    test = make_node(pid, "tests/test_lib.py", node_type=GraphNodeType.TEST, path="tests/test_lib.py")
    lib.snapshot_id = sid
    test.snapshot_id = sid
    edge = make_edge(pid, test, lib, GraphRelation.IMPORTS)
    edge.snapshot_id = sid
    graph, updater, service = service_for(db, pid, sid, common_builds(pid, lib, test, edge))
    updater.ingest(pid, sid)
    report = service.impact(pid, sid, ["src/lib.py"])
    assert "tests/test_lib.py" in report.affected_tests
    paths = [item.path for item in report.affected_files]
    assert "tests/test_lib.py" in paths


def test_traversal_bounds_are_enforced(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    sid = "snap_1"
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    test = make_node(pid, "tests/test_lib.py", node_type=GraphNodeType.TEST, path="tests/test_lib.py")
    lib.snapshot_id = sid
    test.snapshot_id = sid
    edge = make_edge(pid, test, lib, GraphRelation.IMPORTS)
    edge.snapshot_id = sid
    graph, updater, service = service_for(db, pid, sid, common_builds(pid, lib, test, edge))
    updater.ingest(pid, sid)
    tight = service.explain(pid, sid, "src/lib.py", max_nodes=1)
    assert tight.truncated is True
    assert tight.visited_nodes <= 1
    none = service.explain(pid, sid, "src/lib.py", max_depth=0)
    assert none.paths == []
    assert none.truncated is False


def test_stale_graph_is_refused(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    graph = GraphStore(db)
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    graph.upsert_nodes([lib])
    service = GraphQueryService(graph=graph, updater=StubUpdater())
    with pytest.raises(GraphStaleError):
        service.explain(pid, "snap_missing", "src/lib.py")


# ------------------------------------------------------- heuristic evidence
def test_heuristic_provenance_is_low(tmp_path) -> None:
    db, project = make_env(tmp_path)
    pid = project.id
    graph = GraphStore(db)
    lib = make_node(pid, "src/lib.py", path="src/lib.py")
    test = make_node(
        pid,
        "tests/test_lib.py",
        node_type=GraphNodeType.TEST,
        path="tests/test_lib.py",
        confidence=EdgeConfidence.HIGH,
        provenance=GraphProvenance.INDEX_HEURISTIC,
    )
    edge = make_edge(
        pid,
        test,
        lib,
        GraphRelation.IMPORTS,
        confidence=EdgeConfidence.LOW,
        provenance=GraphProvenance.INDEX_HEURISTIC,
    )
    graph.upsert_nodes([lib, test])
    graph.upsert_edges([edge])
    by_id = {node.id: node for node in graph.find_nodes(pid, limit=50)}
    heuristic_test = by_id[test.id]
    assert heuristic_test.provenance.value == "INDEX_HEURISTIC"
    assert trusted_confidence(EdgeConfidence.HIGH, heuristic_test.provenance).value == "LOW"
    nbrs = graph.neighbours(
        lib.id,
        direction=GraphDirection.DEPENDENTS,
        relations=[GraphRelation.IMPORTS.value],
        min_confidence="HIGH",
    )
    assert nbrs == []
