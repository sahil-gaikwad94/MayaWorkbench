"""Bounded, explained queries over the engineering world model (WP2)."""

from __future__ import annotations

import heapq
from typing import Sequence

from mayaworkbench.domain.enums import (
    EdgeConfidence,
    GraphDirection,
    GraphNodeType,
    GraphRelation,
)
from mayaworkbench.domain.world_model import (
    DEFAULT_TRAVERSAL_DEPTH,
    DEFAULT_TRAVERSAL_NODES,
    MAX_TRAVERSAL_DEPTH,
    MAX_TRAVERSAL_NODES,
    MAX_TRAVERSAL_EDGES,
    NODE_TYPE_ORDER,
    GraphEdge,
    GraphHop,
    GraphImpactFile,
    GraphImpactReport,
    GraphExplanation,
    GraphNode,
    GraphPath,
    confidence_rank,
)
from mayaworkbench.errors import NotFoundError
from mayaworkbench.indexing.graph_updates import GraphUpdater
from mayaworkbench.storage.graph_store import GraphStore

_DEPENDENCY_RELATIONS: tuple[GraphRelation, ...] = (
    GraphRelation.IMPORTS,
    GraphRelation.CALLS,
    GraphRelation.INHERITS,
    GraphRelation.DECORATES,
    GraphRelation.TESTS,
    GraphRelation.CONFIGURES,
    GraphRelation.IMPLEMENTS,
)

_ALL_RELATIONS: tuple[GraphRelation, ...] = tuple(GraphRelation)

_IMPACT_NODE_TYPES = frozenset(
    {
        GraphNodeType.FILE,
        GraphNodeType.TEST,
        GraphNodeType.CONFIG,
        GraphNodeType.DOCUMENT,
        GraphNodeType.CLAIM,
        GraphNodeType.SYMBOL,
    }
)


def _conf_value(confidence: EdgeConfidence | str) -> str:
    return getattr(confidence, "value", str(confidence))


def _weaker(left: EdgeConfidence, right: EdgeConfidence) -> EdgeConfidence:
    return left if confidence_rank(left) <= confidence_rank(right) else right


def _type_rank(node_type: GraphNodeType | str) -> int:
    value = getattr(node_type, "value", str(node_type))
    return NODE_TYPE_ORDER.get(value, 99)


def _type_value(node_type: GraphNodeType | str | None) -> str | None:
    if node_type is None:
        return None
    return getattr(node_type, "value", str(node_type))


class _Reach:
    """One node discovered during a traversal, with best-known path data."""

    __slots__ = ("node", "depth", "confidence", "edge", "parent_id")

    def __init__(self, node: GraphNode, depth: int,
                 confidence: EdgeConfidence, edge: GraphEdge | None,
                 parent_id: str | None = None) -> None:
        self.node = node
        self.depth = depth
        self.confidence = confidence
        self.edge = edge
        self.parent_id = parent_id


class _TraversalResult:
    """Bounded traversal result: reached nodes plus edge budget usage."""

    def __init__(self, reaches: dict[str, _Reach],
                 visited_edges: int, truncated: bool) -> None:
        self.reaches = reaches
        self.visited_edges = visited_edges
        self.truncated = truncated

    @property
    def visited_nodes(self) -> int:
        return len(self.reaches)


def _chain(root_id: str, node_id: str, reaches: dict[str, _Reach]) -> list[str]:
    """Node ids from the root to ``node_id`` along discovered parent edges."""

    ids = [node_id]
    current = node_id
    while current != root_id:
        reach = reaches[current]
        if reach.parent_id is None:  # pragma: no cover - defensive
            break
        current = reach.parent_id
        ids.append(current)
    ids.reverse()
    return ids


class GraphQueryService:
    """Query layer over the graph store; traversal is bounded and deterministic."""

    def __init__(self, *, graph: GraphStore, updater: GraphUpdater) -> None:
        self.graph = graph
        self.updater = updater

    # ------------------------------------------------------------ resolution
    def resolve(
        self,
        project_id: str,
        snapshot_id: str,
        query: str,
        *,
        node_type: GraphNodeType | str | None = None,
    ) -> list[GraphNode]:
        text = (query or "").strip()
        if not text:
            return []
        kind = _type_value(node_type)
        if text.startswith("gn_"):
            node = self.graph.get_node(text)
            if node is not None and (kind is None or node.node_type.value == kind):
                return [node]
            return []
        exact = self.graph.find_nodes(
            project_id, path=text, snapshot_id=snapshot_id, limit=10
        )
        if kind is not None:
            exact = [node for node in exact if node.node_type.value == kind]
        if exact:
            return exact
        by_key = self.graph.find_nodes(
            project_id, key=text, snapshot_id=snapshot_id, limit=10
        )
        if kind is not None:
            by_key = [node for node in by_key if node.node_type.value == kind]
        if by_key:
            return by_key
        return self.graph.find_nodes(
            project_id,
            label_like=text,
            snapshot_id=snapshot_id,
            limit=10,
        )

    def resolve_one(
        self,
        project_id: str,
        snapshot_id: str,
        query: str,
        *,
        node_type: GraphNodeType | str | None = None,
    ) -> GraphNode:
        matches = self.resolve(project_id, snapshot_id, query, node_type=node_type)
        if not matches:
            raise NotFoundError(
                f"No world-model node matches {query!r}",
                hint="Try a snapshot-relative path, a qualified symbol name, "
                "or `maya graph status`.",
            )
        return matches[0]

    # --------------------------------------------------------------- explain
    def explain(
        self,
        project_id: str,
        snapshot_id: str,
        query: str,
        *,
        direction: GraphDirection | str = GraphDirection.DEPENDENTS,
        max_depth: int = DEFAULT_TRAVERSAL_DEPTH,
        max_nodes: int = DEFAULT_TRAVERSAL_NODES,
        relations: Sequence[GraphRelation | str] | None = None,
        min_confidence: EdgeConfidence | str = EdgeConfidence.LOW,
    ) -> GraphExplanation:
        freshness = self.updater.require_current(project_id, snapshot_id)
        walk = GraphDirection(getattr(direction, "value", direction))
        depth_cap = max(0, min(int(max_depth), MAX_TRAVERSAL_DEPTH))
        node_cap = max(1, min(int(max_nodes), MAX_TRAVERSAL_NODES))
        floor = EdgeConfidence(_conf_value(min_confidence))
        if relations:
            wanted = tuple(
                GraphRelation(getattr(item, "value", item)) for item in relations
            )
        else:
            wanted = _ALL_RELATIONS

        root = self.resolve_one(project_id, snapshot_id, query)
        result = self._traverse(
            root,
            direction=walk,
            relations=wanted,
            max_depth=depth_cap,
            max_nodes=node_cap,
            max_edges=MAX_TRAVERSAL_EDGES,
            min_confidence=floor,
        )
        paths = self._paths_for_result(root, result)
        notes = [
            "Static projection: dynamic dispatch, reflection and "
            "runtime injection are absent.",
            "Path confidence is the weakest edge on the path; "
            "heuristic edges are LOW.",
            f"Traversal bounded at depth {depth_cap} and {node_cap} node(s).",
        ]
        if result.truncated:
            notes.append(
                "A traversal bound was reached; the result is a prefix, "
                "not the full closure."
            )
        for path in paths:
            for hop in path.hops[1:]:
                if hop.provenance is not None and _conf_value(hop.provenance) == "INDEX_HEURISTIC":
                    notes.append(
                        "Some paths include heuristic evidence; treat them as hints, not proof."
                    )
                    break
        return GraphExplanation(
            project_id=project_id,
            snapshot_id=snapshot_id,
            direction=walk,
            root=self._root_hop(root),
            paths=paths,
            truncated=result.truncated,
            visited_nodes=len(result.reaches),
            visited_edges=result.visited_edges,
            freshness=freshness.projection,
            notes=notes,
        )

    # --------------------------------------------------------------- impact
    def impact(
        self,
        project_id: str,
        snapshot_id: str,
        changed_paths: Sequence[str],
        *,
        max_depth: int = 6,
        max_nodes: int = 400,
        min_confidence: EdgeConfidence | str = EdgeConfidence.LOW,
    ) -> GraphImpactReport:
        freshness = self.updater.require_current(project_id, snapshot_id)
        depth_cap = max(0, min(int(max_depth), MAX_TRAVERSAL_DEPTH))
        node_cap = max(1, min(int(max_nodes), MAX_TRAVERSAL_NODES))
        floor = EdgeConfidence(_conf_value(min_confidence))

        roots: list[GraphNode] = []
        unmatched: list[str] = []
        for raw in changed_paths:
            path = raw.strip().replace("\\", "/").lstrip("./")
            node = self._node_for_path(project_id, snapshot_id, path)
            if node is None:
                unmatched.append(raw)
            elif all(node.id != item.id for item in roots):
                roots.append(node)

        best: dict[str, _Reach] = {}
        source: dict[str, tuple[GraphNode, "_TraversalResult"]] = {}
        truncated = False
        visited_nodes = 0
        visited_edges = 0

        for root in roots:
            result = self._traverse(
                root,
                direction=GraphDirection.DEPENDENTS,
                relations=_DEPENDENCY_RELATIONS,
                max_depth=depth_cap,
                max_nodes=node_cap,
                max_edges=MAX_TRAVERSAL_EDGES,
                min_confidence=floor,
            )
            truncated = truncated or result.truncated
            visited_nodes += len(result.reaches)
            visited_edges += result.visited_edges
            for node_id, reach in result.reaches.items():
                if node_id == root.id:
                    continue
                if reach.node.node_type not in _IMPACT_NODE_TYPES:
                    continue
                current = best.get(node_id)
                if current is not None:
                    current_key = (
                        current.depth,
                        -confidence_rank(current.confidence),
                        _type_rank(current.node.node_type),
                        current.node.label,
                        node_id,
                    )
                    new_key = (
                        reach.depth,
                        -confidence_rank(reach.confidence),
                        _type_rank(reach.node.node_type),
                        reach.node.label,
                        node_id,
                    )
                    if new_key >= current_key:
                        continue
                best[node_id] = reach
                source[node_id] = (root, result)

        entries: list[GraphImpactFile] = []
        tests: list[str] = []
        configs: list[str] = []
        claims: list[str] = []
        for node_id in sorted(best, key=lambda key: (
            best[key].depth,
            -confidence_rank(best[key].confidence),
            _type_rank(best[key].node.node_type),
            best[key].node.label,
            key,
        )):
            reach = best[node_id]
            target = reach.node
            if reach.edge is None:  # pragma: no cover - defensive
                continue
            root, result = source[node_id]
            chain = _chain(root.id, node_id, result.reaches)
            via = [
                (item.path or item.label)
                for item in (self.graph.get_node(part) for part in chain[1:-1])
                if item is not None
            ]
            entry = GraphImpactFile(
                path=target.path or target.label,
                depth=reach.depth,
                relation=reach.edge.relation,
                confidence=reach.confidence,
                provenance=reach.edge.provenance,
                via=via,
            )
            entries.append(entry)
            if target.node_type == GraphNodeType.TEST:
                tests.append(entry.path)
            elif target.node_type == GraphNodeType.CONFIG:
                configs.append(entry.path)
            elif target.node_type == GraphNodeType.CLAIM:
                claims.append(entry.path)

        entries.sort(key=lambda item: (item.depth, item.path))

        notes = [
            "Reverse traversal over observed dependency relations only.",
            "Dynamic dispatch, reflection and generated code are not "
            "resolved; the affected set is a lower bound.",
            "Confidence is the weakest edge on the path; heuristic "
            "edges are LOW.",
            f"Bounded at depth {depth_cap} and {node_cap} node(s).",
        ]
        if unmatched:
            notes.append(
                "Changed paths not present in the pinned index: "
                + ", ".join(sorted(unmatched))
            )
        if truncated:
            notes.append(
                "A traversal bound was reached; the affected set is a "
                "prefix, not the closure."
            )
        return GraphImpactReport(
            project_id=project_id,
            snapshot_id=snapshot_id,
            changed=list(changed_paths),
            affected_files=entries,
            affected_tests=sorted(set(tests)),
            affected_configs=sorted(set(configs)),
            affected_claims=sorted(set(claims)),
            truncated=truncated,
            visited_nodes=visited_nodes,
            visited_edges=visited_edges,
            budget={
                "depth": depth_cap,
                "nodes": node_cap,
                "edges": MAX_TRAVERSAL_EDGES,
            },
            freshness=freshness.projection,
            notes=notes,
        )

    # ------------------------------------------------------------ internals
    def _node_for_path(
        self, project_id: str, snapshot_id: str, path: str
    ) -> GraphNode | None:
        if not path:
            return None
        matches = self.graph.find_nodes(
            project_id, path=path, snapshot_id=snapshot_id, limit=10
        )
        return matches[0] if matches else None

    def _traverse(
        self,
        root: GraphNode,
        *,
        direction: GraphDirection,
        relations: Sequence[GraphRelation],
        max_depth: int,
        max_nodes: int,
        max_edges: int,
        min_confidence: EdgeConfidence,
    ) -> _TraversalResult:
        relation_values = [relation.value for relation in relations]
        reaches: dict[str, _Reach] = {
            root.id: _Reach(root, 0, root.confidence, None)
        }
        heap: list[tuple[int, int, int, str, str]] = [
            (0, 0, _type_rank(root.node_type), root.label, root.id)
        ]
        visited_edges = 0
        truncated = False

        while heap:
            depth, _neg, _trank, _label, node_id = heapq.heappop(heap)
            if depth >= max_depth:
                break
            neighbours = self.graph.neighbours(
                node_id,
                direction=direction,
                relations=relation_values,
                min_confidence=min_confidence.value,
            )
            for edge, other in neighbours:
                visited_edges += 1
                if visited_edges > max_edges:
                    truncated = True
                    break
                if other.id in reaches:
                    continue
                if len(reaches) >= max_nodes:
                    truncated = True
                    break
                new_depth = depth + 1
                new_confidence = _weaker(reaches[node_id].confidence, edge.confidence)
                reaches[other.id] = _Reach(
                    other, new_depth, new_confidence, edge, node_id
                )
                heapq.heappush(
                    heap,
                    (
                        new_depth,
                        -confidence_rank(new_confidence),
                        _type_rank(other.node_type),
                        other.label,
                        other.id,
                    ),
                )
            if truncated:
                break
        return _TraversalResult(reaches, visited_edges, truncated)

    # ------------------------------------------------------------ path helpers
    def _root_hop(self, root: GraphNode) -> GraphHop:
        return GraphHop(
            node_id=root.id,
            node_type=root.node_type,
            label=root.label,
            path=root.path,
            line=root.line,
            relation=None,
            confidence=root.confidence,
            provenance=root.provenance,
        )

    def _paths_for_result(
        self, root: GraphNode, result: _TraversalResult
    ) -> list[GraphPath]:
        paths: list[GraphPath] = []
        for node_id in sorted(result.reaches, key=lambda key: (
            result.reaches[key].depth,
            _type_rank(result.reaches[key].node.node_type),
            result.reaches[key].node.label,
            key,
        )):
            reach = result.reaches[node_id]
            if node_id == root.id:
                continue
            chain = _chain(root.id, node_id, result.reaches)
            hops: list[GraphHop] = [self._root_hop(root)]
            for index in range(1, len(chain)):
                hop_node = self.graph.get_node(chain[index])
                if hop_node is None:  # pragma: no cover - defensive
                    continue
                edge = result.reaches[chain[index]].edge
                if edge is None:  # pragma: no cover - defensive
                    continue
                hops.append(
                    GraphHop(
                        node_id=hop_node.id,
                        node_type=hop_node.node_type,
                        label=hop_node.label,
                        path=hop_node.path,
                        line=hop_node.line,
                        relation=edge.relation,
                        confidence=edge.confidence,
                        provenance=edge.provenance,
                    )
                )
            paths.append(
                GraphPath(
                    hops=hops,
                    confidence=reach.confidence,
                    length=max(len(hops) - 1, 0),
                )
            )
        paths.sort(
            key=lambda path: (
                len(path.hops) - 1,
                _type_rank(path.hops[-1].node_type),
                path.hops[-1].label,
                path.hops[-1].node_id,
            )
        )
        return paths

