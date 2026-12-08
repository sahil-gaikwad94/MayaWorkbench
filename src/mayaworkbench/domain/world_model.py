"""Contracts of the engineering world model (WP2).

The world model is a **derived projection** of facts that already have a source
of truth: the pinned index, the research claim graph, the experiment store and
the task/patch/evidence records. Nothing here invents a relation. Every node and
edge carries:

* a ``projection`` — which ingestion unit produced it, so freshness is decided
  per projection instead of pretending one timestamp covers everything;
* a ``provenance`` — which system observed it (AST, a concrete syntax tree, an
  LSP, research, experiment, task or Git);
* a ``confidence`` — the same three-value vocabulary the index already uses.

Two invariants are enforced in this module rather than left to callers:

1. **Identity is content-derived.** Node and edge ids are hashes of their
   natural key, so ingesting the same facts twice updates rows instead of
   duplicating them.
2. **Unknown provenance is not trusted.** A provenance string this module does
   not recognise is mapped to ``INDEX_HEURISTIC`` and its confidence is capped
   at ``LOW``; heuristic evidence can never present itself as a resolved fact.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Iterable

from pydantic import BaseModel, Field, field_validator

from mayaworkbench.domain.enums import (
    EdgeConfidence,
    GraphDirection,
    GraphFreshness,
    GraphNodeType,
    GraphProjection,
    GraphProvenance,
    GraphRelation,
)
from mayaworkbench.domain.models import utcnow

#: Version of the node/edge contract. Stored on every row so a later change to
#: the vocabulary is visible in the data instead of silently reinterpreted.
GRAPH_SCHEMA_VERSION = "1"

#: Bounds shared by ingestion and traversal. Traversal never exceeds them, and
#: a query that would is reported as truncated instead of quietly cut short.
MAX_TRAVERSAL_DEPTH = 12
MAX_TRAVERSAL_NODES = 2_000
MAX_TRAVERSAL_EDGES = 4_000
DEFAULT_TRAVERSAL_DEPTH = 4
DEFAULT_TRAVERSAL_NODES = 200

CONFIDENCE_RANK: dict[str, int] = {
    EdgeConfidence.HIGH.value: 2,
    EdgeConfidence.MEDIUM.value: 1,
    EdgeConfidence.LOW.value: 0,
}

#: Deterministic ordering used to rank equally deep, equally confident results.
NODE_TYPE_ORDER: dict[str, int] = {
    GraphNodeType.TEST.value: 0,
    GraphNodeType.FILE.value: 1,
    GraphNodeType.SYMBOL.value: 2,
    GraphNodeType.CONFIG.value: 3,
    GraphNodeType.DOCUMENT.value: 4,
    GraphNodeType.CLAIM.value: 5,
    GraphNodeType.CLAIM_MAPPING.value: 6,
    GraphNodeType.EVIDENCE.value: 7,
    GraphNodeType.EXPERIMENT.value: 8,
    GraphNodeType.EXPERIMENT_RUN.value: 9,
    GraphNodeType.METRIC.value: 10,
    GraphNodeType.DATASET.value: 11,
    GraphNodeType.TASK.value: 12,
    GraphNodeType.PATCH.value: 13,
    GraphNodeType.COMMIT.value: 14,
}


def _digest(material: Iterable[str]) -> str:
    hasher = hashlib.sha256()
    for part in material:
        hasher.update(part.encode("utf-8"))
        hasher.update(b"\x00")
    return hasher.hexdigest()


def graph_node_id(project_id: str, node_type: str | GraphNodeType, key: str) -> str:
    """Deterministic node id from the natural key that identifies the node."""

    kind = getattr(node_type, "value", str(node_type))
    return "gn_" + _digest([project_id, kind, key])[:32]


def graph_edge_id(
    project_id: str,
    source_id: str,
    target_id: str,
    relation: str | GraphRelation,
    provenance: str | GraphProvenance,
) -> str:
    """Deterministic edge id, so re-ingestion is an update and not a duplicate."""

    rel = getattr(relation, "value", str(relation))
    prov = getattr(provenance, "value", str(provenance))
    return "ge_" + _digest([project_id, source_id, target_id, rel, prov])[:32]


def confidence_rank(confidence: str | EdgeConfidence) -> int:
    return CONFIDENCE_RANK.get(getattr(confidence, "value", str(confidence)), 0)


def cap_confidence(
    confidence: str | EdgeConfidence, ceiling: str | EdgeConfidence
) -> EdgeConfidence:
    """Return the weaker of two confidences as an ``EdgeConfidence``."""

    value = getattr(confidence, "value", str(confidence))
    limit = getattr(ceiling, "value", str(ceiling))
    chosen = value if confidence_rank(value) <= confidence_rank(limit) else limit
    try:
        return EdgeConfidence(chosen)
    except ValueError:  # pragma: no cover - defensive
        return EdgeConfidence.LOW


#: Index provenance strings, mapped onto the world-model vocabulary. Anything
#: unrecognised is heuristic: a new adapter cannot silently claim authority.
_INDEX_PROVENANCE: tuple[tuple[str, GraphProvenance], ...] = (
    ("ast", GraphProvenance.INDEX_AST),
    ("tree_sitter", GraphProvenance.INDEX_CST),
    ("tree-sitter", GraphProvenance.INDEX_CST),
    ("cst", GraphProvenance.INDEX_CST),
    ("lsp", GraphProvenance.LSP),
    ("heuristic", GraphProvenance.INDEX_HEURISTIC),
    ("lexical", GraphProvenance.INDEX_HEURISTIC),
    ("regex", GraphProvenance.INDEX_HEURISTIC),
)


def provenance_from_index(raw: str | None) -> GraphProvenance:
    """Map an index provenance string onto the world-model vocabulary."""

    text = (raw or "").strip().lower()
    if not text:
        return GraphProvenance.INDEX_HEURISTIC
    for prefix, provenance in _INDEX_PROVENANCE:
        if text == prefix or text.startswith(prefix):
            return provenance
    return GraphProvenance.INDEX_HEURISTIC


def is_heuristic(provenance: GraphProvenance | str) -> bool:
    value = getattr(provenance, "value", str(provenance))
    return value == GraphProvenance.INDEX_HEURISTIC.value


def trusted_confidence(
    confidence: str | EdgeConfidence, provenance: GraphProvenance | str
) -> EdgeConfidence:
    """Confidence after applying the heuristic cap.

    This is the single place where the rule lives: heuristic evidence is LOW no
    matter what a parser claimed about it.
    """

    if is_heuristic(provenance):
        return cap_confidence(confidence, EdgeConfidence.LOW)
    return cap_confidence(confidence, EdgeConfidence.HIGH)


class GraphNode(BaseModel):
    """One node of the world model."""

    id: str
    project_id: str
    snapshot_id: str | None = None
    projection: GraphProjection
    node_type: GraphNodeType
    key: str
    label: str
    path: str | None = None
    line: int | None = None
    confidence: EdgeConfidence = EdgeConfidence.HIGH
    provenance: GraphProvenance
    source_version: str = GRAPH_SCHEMA_VERSION
    attrs: dict[str, Any] = Field(default_factory=dict)

    @property
    def sort_key(self) -> tuple[int, str, str]:
        return (
            NODE_TYPE_ORDER.get(self.node_type.value, 99),
            self.label,
            self.id,
        )


class GraphEdge(BaseModel):
    """One directed relation between two world-model nodes."""

    id: str
    project_id: str
    snapshot_id: str | None = None
    projection: GraphProjection
    source_id: str
    target_id: str
    relation: GraphRelation
    confidence: EdgeConfidence = EdgeConfidence.MEDIUM
    provenance: GraphProvenance
    source_version: str = GRAPH_SCHEMA_VERSION
    line: int | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)

    @field_validator("source_id", "target_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("edge endpoints are required")
        return value


class GraphIngestion(BaseModel):
    """Freshness record for one projection of one snapshot."""

    project_id: str
    snapshot_id: str
    projection: GraphProjection
    source_version: str = GRAPH_SCHEMA_VERSION
    node_count: int = 0
    edge_count: int = 0
    digest: str
    ingested_at: datetime = Field(default_factory=utcnow)


class GraphHop(BaseModel):
    """One node on a traversal path, with the edge that reached it."""

    node_id: str
    node_type: GraphNodeType
    label: str
    path: str | None = None
    line: int | None = None
    relation: GraphRelation | None = None
    confidence: EdgeConfidence = EdgeConfidence.HIGH
    provenance: GraphProvenance | None = None


class GraphPath(BaseModel):
    """A bounded, explained path from a root node to a related node."""

    hops: list[GraphHop] = Field(default_factory=list)
    confidence: EdgeConfidence = EdgeConfidence.HIGH
    length: int = 0

    @property
    def target_label(self) -> str:
        return self.hops[-1].label if self.hops else ""

    def explain(self) -> str:
        if not self.hops:
            return "no path"
        parts: list[str] = []
        for index, hop in enumerate(self.hops):
            where = hop.path or hop.label
            if index == 0:
                parts.append(where)
                continue
            relation = hop.relation.value if hop.relation else "RELATED"
            parts.append(f"--{relation}--> {where}")
        return " ".join(parts)


class GraphFreshnessReport(BaseModel):
    """Per-projection freshness for one snapshot."""

    project_id: str
    snapshot_id: str
    projection: dict[str, str] = Field(default_factory=dict)
    current: bool = False
    nodes: int = 0
    edges: int = 0
    notes: list[str] = Field(default_factory=list)

    def status_for(self, projection: GraphProjection | str) -> GraphFreshness:
        value = getattr(projection, "value", str(projection))
        try:
            return GraphFreshness(self.projection.get(value, GraphFreshness.MISSING.value))
        except ValueError:  # pragma: no cover - defensive
            return GraphFreshness.MISSING


class GraphExplanation(BaseModel):
    """A bounded, deterministically ordered answer to "how is this related?"."""

    project_id: str
    snapshot_id: str
    direction: GraphDirection
    root: GraphHop | None = None
    paths: list[GraphPath] = Field(default_factory=list)
    truncated: bool = False
    visited_nodes: int = 0
    visited_edges: int = 0
    freshness: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        payload = self.model_dump(mode="json")
        payload["explanations"] = [path.explain() for path in self.paths]
        return payload


class GraphImpactFile(BaseModel):
    """One file reachable from a set of changed paths."""

    path: str
    depth: int
    relation: GraphRelation
    confidence: EdgeConfidence
    provenance: GraphProvenance
    via: list[str] = Field(default_factory=list)


class GraphImpactReport(BaseModel):
    """Bounded change-impact closure computed from graph edges."""

    project_id: str
    snapshot_id: str
    changed: list[str] = Field(default_factory=list)
    affected_files: list[GraphImpactFile] = Field(default_factory=list)
    affected_tests: list[str] = Field(default_factory=list)
    affected_configs: list[str] = Field(default_factory=list)
    affected_claims: list[str] = Field(default_factory=list)
    truncated: bool = False
    visited_nodes: int = 0
    visited_edges: int = 0
    budget: dict[str, int] = Field(default_factory=dict)
    freshness: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class GraphStats(BaseModel):
    """Row counts for one project, optionally scoped to a snapshot."""

    project_id: str
    snapshot_id: str | None = None
    nodes_by_type: dict[str, int] = Field(default_factory=dict)
    edges_by_relation: dict[str, int] = Field(default_factory=dict)
    edges_by_confidence: dict[str, int] = Field(default_factory=dict)
    edges_by_projection: dict[str, int] = Field(default_factory=dict)
    total_nodes: int = 0
    total_edges: int = 0


__all__ = [
    "GRAPH_SCHEMA_VERSION",
    "MAX_TRAVERSAL_DEPTH",
    "MAX_TRAVERSAL_NODES",
    "MAX_TRAVERSAL_EDGES",
    "DEFAULT_TRAVERSAL_DEPTH",
    "DEFAULT_TRAVERSAL_NODES",
    "CONFIDENCE_RANK",
    "NODE_TYPE_ORDER",
    "graph_node_id",
    "graph_edge_id",
    "confidence_rank",
    "cap_confidence",
    "trusted_confidence",
    "provenance_from_index",
    "is_heuristic",
    "GraphNode",
    "GraphEdge",
    "GraphIngestion",
    "GraphHop",
    "GraphPath",
    "GraphFreshnessReport",
    "GraphExplanation",
    "GraphImpactFile",
    "GraphImpactReport",
    "GraphStats",
]
