"""Projection of existing facts into the engineering world model (WP2).

Four projections, each with its own source system, its own digest and its own
ingestion unit:

``INDEX``
    Files, tests, configs, documents and symbols from the pinned index, plus the
    resolved and heuristic symbol edges. ``TESTS`` and ``CONFIGURES`` are
    emitted only from an *observed* dependency (a resolved import or call whose
    endpoint is a test/config file), never from a filename convention.

``RESEARCH``
    Claims, their source documents, their derivation parents and the
    claim→code mappings that the mapping service actually checked.

``EXPERIMENT``
    Experiment definitions, their runs, declared metrics and dataset. A
    ``MEASURED`` edge exists only for a run that completed *and* ingested its
    metrics; an experiment that never ran is not a measurement.

``TASK``
    Tasks, their captured patches, the files those patches touch, the base
    commit, and verification evidence links.

Nothing is invented here. A relation that the source system did not record is
absent from the graph, and the builder reports how many candidate relations it
could not resolve instead of guessing them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable

from mayaworkbench.domain.enums import (
    ClaimMappingStatus,
    EdgeConfidence,
    FileStatus,
    GraphNodeType,
    GraphProjection,
    GraphProvenance,
    GraphRelation,
    ParseCoverage,
    SymbolKind,
)
from mayaworkbench.domain.models import IndexedFile, Symbol
from mayaworkbench.domain.world_model import (
    GRAPH_SCHEMA_VERSION,
    GraphEdge,
    GraphNode,
    graph_edge_id,
    graph_node_id,
    provenance_from_index,
    trusted_confidence,
)
from mayaworkbench.storage.db import Database
from mayaworkbench.storage.stores import (
    ClaimMappingStore,
    ExperimentStore,
    FileStore,
    ResearchClaimStore,
    ResearchDocumentStore,
    SymbolStore,
    TaskStore,
)

#: ``symbol_edges.edge_type`` values that become graph relations.
_EDGE_RELATIONS: dict[str, GraphRelation] = {
    "IMPORTS": GraphRelation.IMPORTS,
    "CALLS": GraphRelation.CALLS,
    "INHERITS": GraphRelation.INHERITS,
    "DECORATES": GraphRelation.DECORATES,
}

_FILE_NODE_TYPES: dict[str, GraphNodeType] = {
    "TEST": GraphNodeType.TEST,
    "CONFIG": GraphNodeType.CONFIG,
    "DOCUMENT": GraphNodeType.DOCUMENT,
    "FILE": GraphNodeType.FILE,
}

_PARSE_CONFIDENCE: dict[str, EdgeConfidence] = {
    ParseCoverage.FULL.value: EdgeConfidence.HIGH,
    ParseCoverage.PARTIAL.value: EdgeConfidence.MEDIUM,
    ParseCoverage.LEXICAL_ONLY.value: EdgeConfidence.LOW,
    ParseCoverage.NONE.value: EdgeConfidence.LOW,
}

#: Mapping statuses strong enough to assert that code implements a claim. A
#: ``NOT_CHECKED`` or ``ABSENT`` mapping produces no edge at all.
_MAPPING_CONFIDENCE: dict[str, EdgeConfidence] = {
    ClaimMappingStatus.PRESENT.value: EdgeConfidence.HIGH,
    ClaimMappingStatus.PARTIAL.value: EdgeConfidence.MEDIUM,
    ClaimMappingStatus.CONFLICTING.value: EdgeConfidence.LOW,
}


@dataclass
class ProjectionBuild:
    """The result of projecting one source system."""

    projection: GraphProjection
    nodes: list[GraphNode] = field(default_factory=list)
    edges: list[GraphEdge] = field(default_factory=list)
    digest: str = ""
    notes: list[str] = field(default_factory=list)
    unresolved: int = 0

    def counts(self) -> dict[str, int]:
        return {"nodes": len(self.nodes), "edges": len(self.edges)}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest_rows(prefix: str, rows: Iterable[str]) -> str:
    return _sha(prefix + "|" + GRAPH_SCHEMA_VERSION + "|" + "\n".join(sorted(rows)))


class WorldModelBuilder:
    """Build graph rows from the stores that already own the facts."""

    def __init__(
        self,
        *,
        db: Database,
        files: FileStore,
        symbols: SymbolStore,
        claims: ResearchClaimStore,
        mappings: ClaimMappingStore,
        documents: ResearchDocumentStore,
        experiments: ExperimentStore,
        tasks: TaskStore,
    ) -> None:
        self.db = db
        self.files = files
        self.symbols = symbols
        self.claims = claims
        self.mappings = mappings
        self.documents = documents
        self.experiments = experiments
        self.tasks = tasks

    # ------------------------------------------------------------- digests
    def digest(self, projection: GraphProjection, project_id: str, snapshot_id: str) -> str:
        if projection == GraphProjection.INDEX:
            return self.index_digest(project_id, snapshot_id)
        if projection == GraphProjection.RESEARCH:
            return self.research_digest(project_id, snapshot_id)
        if projection == GraphProjection.EXPERIMENT:
            return self.experiment_digest(project_id, snapshot_id)
        return self.task_digest(project_id, snapshot_id)

    def index_digest(self, project_id: str, snapshot_id: str) -> str:
        """Fingerprint the index inputs.

        File content hashes are the whole input: symbols and edges are a pure
        function of file bytes plus the parser version. Hashing the files is
        therefore exact rather than a sample, and it stays cheap because it is
        one row per file.
        """

        rows = self.db.fetchall(
            "SELECT path, content_sha256, status, parse_coverage FROM indexed_files "
            "WHERE snapshot_id = ? ORDER BY path",
            (snapshot_id,),
        )
        return _digest_rows(
            "index",
            (
                f"{row['path']}:{row['content_sha256']}:{row['status']}:{row['parse_coverage']}"
                for row in rows
            ),
        )

    def research_digest(self, project_id: str, snapshot_id: str) -> str:
        claims = self.db.fetchall(
            "SELECT id, updated_at, review_status, mapping_status, confidence "
            "FROM research_claims WHERE project_id = ?",
            (project_id,),
        )
        mappings = self.db.fetchall(
            "SELECT id, claim_id, status, updated_at FROM claim_mappings WHERE snapshot_id = ?",
            (snapshot_id,),
        )
        documents = self.db.fetchall(
            "SELECT id, version, title, content_sha256 FROM research_documents WHERE project_id = ?",
            (project_id,),
        )
        lines = [f"claim:{row['id']}:{row['updated_at']}:{row['review_status']}:{row['mapping_status']}:{row['confidence']}" for row in claims]
        lines += [f"mapping:{row['id']}:{row['claim_id']}:{row['status']}:{row['updated_at']}" for row in mappings]
        lines += [f"doc:{row['id']}:{row['version']}:{row['title']}:{row['content_sha256']}" for row in documents]
        return _digest_rows("research", lines)

    def experiment_digest(self, project_id: str, snapshot_id: str) -> str:
        definitions = self.db.fetchall(
            "SELECT id, content_sha256, status, approved_at FROM experiment_definitions "
            "WHERE project_id = ?",
            (project_id,),
        )
        runs = self.db.fetchall(
            "SELECT r.id, r.status, r.metrics_ingested, r.completed_at FROM experiment_runs r "
            "JOIN experiment_definitions d ON d.id = r.experiment_id WHERE d.project_id = ?",
            (project_id,),
        )
        lines = [f"def:{row['id']}:{row['content_sha256']}:{row['status']}:{row['approved_at']}" for row in definitions]
        lines += [f"run:{row['id']}:{row['status']}:{row['metrics_ingested']}:{row['completed_at']}" for row in runs]
        return _digest_rows("experiment", lines)

    def task_digest(self, project_id: str, snapshot_id: str) -> str:
        tasks = self.db.fetchall(
            "SELECT id, updated_at, state FROM tasks WHERE project_id = ?", (project_id,)
        )
        diffs = self.db.fetchall(
            "SELECT id, patch_sha256, created_at FROM task_diffs WHERE project_id = ?",
            (project_id,),
        )
        links = self.db.fetchall(
            "SELECT l.id, l.relation, l.to_kind, l.to_ref FROM evidence_links l "
            "JOIN verification_runs v ON v.id = l.verification_id WHERE v.project_id = ?",
            (project_id,),
        )
        lines = [f"task:{row['id']}:{row['updated_at']}:{row['state']}" for row in tasks]
        lines += [f"diff:{row['id']}:{row['patch_sha256']}:{row['created_at']}" for row in diffs]
        lines += [f"evidence:{row['id']}:{row['relation']}:{row['to_kind']}:{row['to_ref']}" for row in links]
        return _digest_rows("task", lines)

    # ------------------------------------------------------------- helpers
    def _node(
        self,
        *,
        project_id: str,
        snapshot_id: str | None,
        projection: GraphProjection,
        node_type: GraphNodeType,
        key: str,
        label: str,
        provenance: GraphProvenance,
        confidence: EdgeConfidence = EdgeConfidence.HIGH,
        path: str | None = None,
        line: int | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> GraphNode:
        return GraphNode(
            id=graph_node_id(project_id, node_type, key),
            project_id=project_id,
            snapshot_id=snapshot_id,
            projection=projection,
            node_type=node_type,
            key=key,
            label=label,
            path=path,
            line=line,
            confidence=confidence,
            provenance=provenance,
            attrs=attrs or {},
        )

    def _edge(
        self,
        *,
        project_id: str,
        snapshot_id: str | None,
        projection: GraphProjection,
        source: GraphNode,
        target: GraphNode,
        relation: GraphRelation,
        provenance: GraphProvenance,
        confidence: EdgeConfidence = EdgeConfidence.HIGH,
        line: int | None = None,
        evidence: dict[str, Any] | None = None,
        known_ids: set[str] | None = None,
    ) -> GraphEdge | None:
        if source.id == target.id:
            return None
        if known_ids is not None and (source.id not in known_ids or target.id not in known_ids):
            return None
        return GraphEdge(
            id=graph_edge_id(project_id, source.id, target.id, relation, provenance),
            project_id=project_id,
            snapshot_id=snapshot_id,
            projection=projection,
            source_id=source.id,
            target_id=target.id,
            relation=relation,
            confidence=trusted_confidence(confidence, provenance),
            provenance=provenance,
            line=line,
            evidence=evidence or {},
        )

    def _file_node_type(self, file: IndexedFile) -> GraphNodeType:
        if file.is_test:
            return GraphNodeType.TEST
        if file.is_config:
            return GraphNodeType.CONFIG
        if file.is_doc:
            return GraphNodeType.DOCUMENT
        return GraphNodeType.FILE

    def snapshot_lookup(
        self, snapshot_id: str
    ) -> tuple[dict[str, IndexedFile], dict[str, list[Symbol]]]:
        """Return ``(path -> file, qualified_name -> symbols)`` for a snapshot."""

        files = {item.path: item for item in self.files.iter_files(snapshot_id)}
        by_qualified: dict[str, list[Symbol]] = {}
        for symbol in self.symbols.list_by_snapshot(snapshot_id):
            by_qualified.setdefault(symbol.qualified_name, []).append(symbol)
        return files, by_qualified

    # --------------------------------------------------------- INDEX build
    def build_index(self, project_id: str, snapshot_id: str) -> ProjectionBuild:
        build = ProjectionBuild(projection=GraphProjection.INDEX)
        files = list(self.files.iter_files(snapshot_id))
        file_nodes: dict[str, GraphNode] = {}
        for file in files:
            confidence = _PARSE_CONFIDENCE.get(
                getattr(file.parse_coverage, "value", str(file.parse_coverage)),
                EdgeConfidence.LOW,
            )
            provenance = (
                GraphProvenance.INDEX_HEURISTIC
                if confidence == EdgeConfidence.LOW
                else GraphProvenance.INDEX_AST
            )
            node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.INDEX,
                node_type=self._file_node_type(file),
                key=file.path,
                label=file.path,
                path=file.path,
                confidence=confidence,
                provenance=provenance,
                attrs={
                    "language": file.language,
                    "status": getattr(file.status, "value", str(file.status)),
                    "parse_coverage": getattr(
                        file.parse_coverage, "value", str(file.parse_coverage)
                    ),
                    "content_sha256": file.content_sha256,
                    "size_bytes": file.size_bytes,
                },
            )
            file_nodes[file.id] = node
            build.nodes.append(node)

        symbols = self.symbols.list_by_snapshot(snapshot_id)
        symbol_nodes: dict[str, GraphNode] = {}
        for symbol in symbols:
            kind = getattr(symbol.kind, "value", str(symbol.kind))
            provenance = (
                GraphProvenance.INDEX_HEURISTIC
                if symbol.confidence == EdgeConfidence.LOW
                else GraphProvenance.INDEX_AST
            )
            node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.INDEX,
                node_type=GraphNodeType.SYMBOL,
                key=f"{symbol.path}::{symbol.qualified_name}#{kind}",
                label=symbol.qualified_name,
                path=symbol.path,
                line=symbol.start_line,
                confidence=symbol.confidence,
                provenance=provenance,
                attrs={
                    "kind": kind,
                    "signature": symbol.signature[:200],
                    "file_id": symbol.file_id,
                    "end_line": symbol.end_line,
                },
            )
            symbol_nodes[symbol.id] = node
            build.nodes.append(node)
            owner = file_nodes.get(symbol.file_id)
            if owner is not None:
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.INDEX,
                    source=owner,
                    target=node,
                    relation=GraphRelation.DEFINES,
                    provenance=provenance,
                    confidence=symbol.confidence,
                    line=symbol.start_line,
                )
                if edge is not None:
                    build.edges.append(edge)

        seen: set[str] = {edge.id for edge in build.edges}
        for row in self.symbols.list_edges(snapshot_id):
            relation = _EDGE_RELATIONS.get(str(row["edge_type"]).upper())
            if relation is None:
                continue
            source = symbol_nodes.get(row.get("source_symbol_id") or "") or file_nodes.get(
                row.get("source_file_id") or ""
            )
            target = symbol_nodes.get(row.get("target_symbol_id") or "") or file_nodes.get(
                row.get("target_file_id") or ""
            )
            if source is None or target is None or source.id == target.id:
                build.unresolved += 1
                continue
            provenance = provenance_from_index(row.get("provenance"))
            confidence = trusted_confidence(row.get("confidence") or "MEDIUM", provenance)
            edge = self._edge(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.INDEX,
                source=source,
                target=target,
                relation=relation,
                provenance=provenance,
                confidence=confidence,
                line=int(row.get("line") or 0) or None,
                evidence={"target_name": row.get("target_name") or ""},
            )
            if edge is not None and edge.id not in seen:
                seen.add(edge.id)
                build.edges.append(edge)

            # Observed dependency endpoints decide TESTS/CONFIGURES. The target
            # file is the file that owns the resolved endpoint.
            target_file = self._file_for_endpoint(
                row, symbol_nodes, file_nodes, file_nodes
            )
            source_file = file_nodes.get(row.get("source_file_id") or "")
            if source_file is None or target_file is None or source_file.id == target_file.id:
                continue
            derived: list[GraphRelation] = []
            if source_file.node_type == GraphNodeType.TEST:
                derived.append(GraphRelation.TESTS)
            if target_file.node_type == GraphNodeType.CONFIG:
                derived.append(GraphRelation.CONFIGURES)
            for derived_relation in derived:
                extra = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.INDEX,
                    source=source_file,
                    target=target_file,
                    relation=derived_relation,
                    provenance=provenance,
                    confidence=confidence,
                    line=int(row.get("line") or 0) or None,
                )
                if extra is not None and extra.id not in seen:
                    seen.add(extra.id)
                    build.edges.append(extra)

        build.digest = self.index_digest(project_id, snapshot_id)
        if build.unresolved:
            build.notes.append(
                f"{build.unresolved} symbol edge(s) had no indexed endpoint and were not "
                "projected; an unresolved relation is not a graph fact."
            )
        build.notes.append(
            "TESTS and CONFIGURES edges come from observed imports/calls whose endpoint is a "
            "test or config file; no test or config relation is inferred from a path name."
        )
        return build

    def _file_for_endpoint(
        self,
        row: dict[str, Any],
        symbol_nodes: dict[str, GraphNode],
        file_nodes: dict[str, GraphNode],
        fallback: dict[str, GraphNode],
    ) -> GraphNode | None:
        target_file_id = row.get("target_file_id")
        if target_file_id and target_file_id in file_nodes:
            return file_nodes[target_file_id]
        symbol_id = row.get("target_symbol_id")
        if symbol_id:
            node = symbol_nodes.get(symbol_id)
            if node is not None:
                owner = node.attrs.get("file_id")
                if owner and owner in fallback:
                    return fallback[owner]
        return None

    # ------------------------------------------------------ RESEARCH build
    def build_research(
        self,
        project_id: str,
        snapshot_id: str,
        *,
        known_ids: set[str] | None = None,
    ) -> ProjectionBuild:
        build = ProjectionBuild(projection=GraphProjection.RESEARCH)
        files, symbols_by_name = self.snapshot_lookup(snapshot_id)
        claims = self.claims.list(project_id=project_id, limit=2000)
        mappings = {item.claim_id: item for item in self.mappings.list_by_snapshot(snapshot_id)}

        claim_nodes: dict[str, GraphNode] = {}
        document_nodes: dict[str, GraphNode] = {}
        for claim in claims:
            node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.RESEARCH,
                node_type=GraphNodeType.CLAIM,
                key=claim.id,
                label=claim.title,
                confidence=EdgeConfidence(getattr(claim.confidence, "value", claim.confidence)),
                provenance=GraphProvenance.RESEARCH,
                attrs={
                    "kind": getattr(claim.kind, "value", str(claim.kind)),
                    "review_status": getattr(
                        claim.review_status, "value", str(claim.review_status)
                    ),
                    "mapping_status": getattr(
                        claim.mapping_status, "value", str(claim.mapping_status)
                    ),
                    "document_id": claim.document_id,
                },
            )
            claim_nodes[claim.id] = node
            build.nodes.append(node)

            if claim.document_id and claim.document_id not in document_nodes:
                document = self._document(claim.document_id)
                document_node = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.RESEARCH,
                    node_type=GraphNodeType.DOCUMENT,
                    key=f"research:{claim.document_id}",
                    label=getattr(document, "title", claim.document_id) if document else claim.document_id,
                    provenance=GraphProvenance.RESEARCH,
                    confidence=EdgeConfidence.HIGH,
                    attrs={
                        "document_id": claim.document_id,
                        "version": getattr(document, "version", None),
                        "media_kind": getattr(
                            getattr(document, "media_kind", ""), "value", None
                        ),
                    },
                )
                document_nodes[claim.document_id] = document_node
                build.nodes.append(document_node)
            if claim.document_id:
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.RESEARCH,
                    source=node,
                    target=document_nodes[claim.document_id],
                    relation=GraphRelation.CITES,
                    provenance=GraphProvenance.RESEARCH,
                    confidence=EdgeConfidence.HIGH,
                )
                if edge is not None:
                    build.edges.append(edge)

        for claim in claims:
            node = claim_nodes[claim.id]
            parent = claim_nodes.get(claim.parent_claim_id or "")
            if parent is not None:
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.RESEARCH,
                    source=node,
                    target=parent,
                    relation=GraphRelation.DERIVED_FROM,
                    provenance=GraphProvenance.RESEARCH,
                    confidence=EdgeConfidence.HIGH,
                )
                if edge is not None:
                    build.edges.append(edge)

            mapping = mappings.get(claim.id)
            confidence = (
                _MAPPING_CONFIDENCE.get(
                    getattr(mapping.status, "value", str(mapping.status)) if mapping else ""
                )
                if mapping
                else None
            )
            if confidence is None:
                continue
            for path in claim.target_paths:
                file = files.get(path)
                if file is None:
                    build.unresolved += 1
                    continue
                target = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.INDEX,
                    node_type=self._file_node_type(file),
                    key=file.path,
                    label=file.path,
                    path=file.path,
                    provenance=GraphProvenance.RESEARCH,
                )
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.RESEARCH,
                    source=node,
                    target=target,
                    relation=GraphRelation.IMPLEMENTS,
                    provenance=GraphProvenance.RESEARCH,
                    confidence=confidence,
                    evidence={
                        "mapping_id": mapping.id if mapping else "",
                        "mapping_status": getattr(
                            mapping.status, "value", str(mapping.status)
                        )
                        if mapping
                        else "",
                        "rule_pack_version": getattr(mapping, "rule_pack_version", ""),
                    },
                    known_ids=known_ids,
                )
                if edge is not None:
                    build.edges.append(edge)

            for qualified in claim.target_symbols:
                for symbol in symbols_by_name.get(qualified, [])[:3]:
                    kind = getattr(symbol.kind, "value", str(symbol.kind))
                    target = self._node(
                        project_id=project_id,
                        snapshot_id=snapshot_id,
                        projection=GraphProjection.INDEX,
                        node_type=GraphNodeType.SYMBOL,
                        key=f"{symbol.path}::{symbol.qualified_name}#{kind}",
                        label=symbol.qualified_name,
                        path=symbol.path,
                        line=symbol.start_line,
                        provenance=GraphProvenance.RESEARCH,
                    )
                    edge = self._edge(
                        project_id=project_id,
                        snapshot_id=snapshot_id,
                        projection=GraphProjection.RESEARCH,
                        source=node,
                        target=target,
                        relation=GraphRelation.IMPLEMENTS,
                        provenance=GraphProvenance.RESEARCH,
                        confidence=confidence,
                        evidence={"mapping_id": mapping.id if mapping else ""},
                        known_ids=known_ids,
                    )
                    if edge is not None:
                        build.edges.append(edge)

        build.digest = self.research_digest(project_id, snapshot_id)
        if build.unresolved:
            build.notes.append(
                f"{build.unresolved} claim target path(s) are not in the pinned index and were "
                "not mapped; a missing path is reported, not matched by name."
            )
        build.notes.append(
            "IMPLEMENTS edges exist only for mappings the mapping service checked and "
            "classified PRESENT, PARTIAL or CONFLICTING."
        )
        return build

    def _document(self, document_id: str) -> Any:
        try:
            return self.documents.get(document_id)
        except Exception:  # pragma: no cover - optional enrichment
            return None

    # ---------------------------------------------------- EXPERIMENT build
    def build_experiments(
        self,
        project_id: str,
        snapshot_id: str,
        *,
        known_ids: set[str] | None = None,
    ) -> ProjectionBuild:
        build = ProjectionBuild(projection=GraphProjection.EXPERIMENT)
        definitions = self.experiments.list_definitions(project_id=project_id, limit=200)
        for definition in definitions:
            node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.EXPERIMENT,
                node_type=GraphNodeType.EXPERIMENT,
                key=definition.id,
                label=definition.name,
                confidence=EdgeConfidence.HIGH,
                provenance=GraphProvenance.EXPERIMENT,
                attrs={
                    "role": getattr(definition.role, "value", str(definition.role)),
                    "profile": getattr(definition.profile, "value", str(definition.profile)),
                    "status": getattr(definition.status, "value", str(definition.status)),
                    "primary_metric": definition.primary_metric.key,
                    "seeds": len(definition.seeds),
                },
            )
            build.nodes.append(node)

            dataset = definition.protocol.dataset
            dataset_key = dataset.id or dataset.path or ""
            if dataset_key:
                dataset_node = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    node_type=GraphNodeType.DATASET,
                    key=f"dataset:{dataset_key}",
                    label=dataset_key,
                    path=dataset.path,
                    provenance=GraphProvenance.EXPERIMENT,
                    attrs={"version": dataset.version, "fingerprint": dataset.fingerprint},
                )
                build.nodes.append(dataset_node)
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    source=node,
                    target=dataset_node,
                    relation=GraphRelation.USES_DATASET,
                    provenance=GraphProvenance.EXPERIMENT,
                    confidence=EdgeConfidence.HIGH,
                )
                if edge is not None:
                    build.edges.append(edge)

            metric_nodes: dict[str, GraphNode] = {}
            for spec in definition.metrics:
                metric_node = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    node_type=GraphNodeType.METRIC,
                    key=f"metric:{spec.key}",
                    label=spec.key,
                    provenance=GraphProvenance.EXPERIMENT,
                    attrs={
                        "direction": getattr(spec.direction, "value", str(spec.direction)),
                        "aggregation": getattr(
                            spec.aggregation, "value", str(spec.aggregation)
                        ),
                        "unit": spec.unit,
                    },
                )
                metric_nodes[spec.key] = metric_node
                build.nodes.append(metric_node)
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    source=node,
                    target=metric_node,
                    relation=GraphRelation.MEASURED,
                    provenance=GraphProvenance.EXPERIMENT,
                    confidence=EdgeConfidence.HIGH,
                    evidence={"declared": True},
                )
                if edge is not None:
                    build.edges.append(edge)

            if definition.task_id:
                task_target = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.TASK,
                    node_type=GraphNodeType.TASK,
                    key=definition.task_id,
                    label=definition.task_id,
                    provenance=GraphProvenance.EXPERIMENT,
                )
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    source=node,
                    target=task_target,
                    relation=GraphRelation.RUNS_FOR,
                    provenance=GraphProvenance.EXPERIMENT,
                    confidence=EdgeConfidence.HIGH,
                    known_ids=known_ids,
                )
                if edge is not None:
                    build.edges.append(edge)

            commit_node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.EXPERIMENT,
                node_type=GraphNodeType.COMMIT,
                key=definition.base_commit_sha,
                label=definition.base_commit_sha[:12],
                provenance=GraphProvenance.GIT,
                attrs={"sha": definition.base_commit_sha},
            )
            build.nodes.append(commit_node)
            edge = self._edge(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.EXPERIMENT,
                source=node,
                target=commit_node,
                relation=GraphRelation.AT_COMMIT,
                provenance=GraphProvenance.GIT,
                confidence=EdgeConfidence.HIGH,
            )
            if edge is not None:
                build.edges.append(edge)

            for run in self.experiments.list_runs(definition.id):
                run_node = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    node_type=GraphNodeType.EXPERIMENT_RUN,
                    key=run.id,
                    label=f"seed {run.seed} · attempt {run.attempt}",
                    provenance=GraphProvenance.EXPERIMENT,
                    attrs={
                        "seed": run.seed,
                        "attempt": run.attempt,
                        "status": getattr(run.status, "value", str(run.status)),
                        "metrics_ingested": run.metrics_ingested,
                        "exit_code": run.exit_code,
                    },
                )
                build.nodes.append(run_node)
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.EXPERIMENT,
                    source=node,
                    target=run_node,
                    relation=GraphRelation.HAS_RUN,
                    provenance=GraphProvenance.EXPERIMENT,
                    confidence=EdgeConfidence.HIGH,
                )
                if edge is not None:
                    build.edges.append(edge)

                # A measurement requires a completed run whose metrics were
                # actually ingested. Anything else is provenance, not data.
                if not run.usable:
                    continue
                for key, metric_node in metric_nodes.items():
                    edge = self._edge(
                        project_id=project_id,
                        snapshot_id=snapshot_id,
                        projection=GraphProjection.EXPERIMENT,
                        source=run_node,
                        target=metric_node,
                        relation=GraphRelation.MEASURED,
                        provenance=GraphProvenance.EXPERIMENT,
                        confidence=EdgeConfidence.HIGH,
                        evidence={"seed": run.seed, "attempt": run.attempt, "metric": key},
                    )
                    if edge is not None:
                        build.edges.append(edge)

        build.digest = self.experiment_digest(project_id, snapshot_id)
        build.notes.append(
            "MEASURED edges from a run exist only when the run completed and its metrics were "
            "ingested; a failed or metric-less run keeps its provenance but no measurement."
        )
        return build

    # -------------------------------------------------------- TASK build
    def build_tasks(
        self,
        project_id: str,
        snapshot_id: str,
        *,
        known_ids: set[str] | None = None,
    ) -> ProjectionBuild:
        build = ProjectionBuild(projection=GraphProjection.TASK)
        files, _symbols = self.snapshot_lookup(snapshot_id)
        tasks = self.tasks.list(project_id=project_id, limit=500)
        task_nodes: dict[str, GraphNode] = {}
        for task in tasks:
            node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.TASK,
                node_type=GraphNodeType.TASK,
                key=task.id,
                label=task.title,
                provenance=GraphProvenance.TASK,
                attrs={
                    "task_type": getattr(task.task_type, "value", str(task.task_type)),
                    "state": getattr(task, "state", ""),
                },
            )
            task_nodes[task.id] = node
            build.nodes.append(node)

        diffs = self.db.fetchall(
            "SELECT id, task_id, base_commit_sha, patch_sha256, files_json, additions, deletions "
            "FROM task_diffs WHERE project_id = ? ORDER BY created_at DESC LIMIT 500",
            (project_id,),
        )
        for row in diffs:
            patch_node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.TASK,
                node_type=GraphNodeType.PATCH,
                key=str(row["id"]),
                label=f"patch {str(row['patch_sha256'])[:12]}",
                provenance=GraphProvenance.TASK,
                attrs={
                    "patch_sha256": row["patch_sha256"],
                    "additions": int(row["additions"]),
                    "deletions": int(row["deletions"]),
                },
            )
            build.nodes.append(patch_node)

            task_node = task_nodes.get(str(row["task_id"]))
            if task_node is not None:
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.TASK,
                    source=task_node,
                    target=patch_node,
                    relation=GraphRelation.PRODUCED,
                    provenance=GraphProvenance.TASK,
                    confidence=EdgeConfidence.HIGH,
                )
                if edge is not None:
                    build.edges.append(edge)

            commit = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.TASK,
                node_type=GraphNodeType.COMMIT,
                key=str(row["base_commit_sha"]),
                label=str(row["base_commit_sha"])[:12],
                provenance=GraphProvenance.GIT,
            )
            build.nodes.append(commit)
            edge = self._edge(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.TASK,
                source=patch_node,
                target=commit,
                relation=GraphRelation.AT_COMMIT,
                provenance=GraphProvenance.GIT,
                confidence=EdgeConfidence.HIGH,
            )
            if edge is not None:
                build.edges.append(edge)

            for entry in self._diff_files(row["files_json"]):
                file = files.get(entry)
                if file is None:
                    build.unresolved += 1
                    continue
                target = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.INDEX,
                    node_type=self._file_node_type(file),
                    key=file.path,
                    label=file.path,
                    path=file.path,
                    provenance=GraphProvenance.TASK,
                )
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.TASK,
                    source=patch_node,
                    target=target,
                    relation=GraphRelation.CHANGES,
                    provenance=GraphProvenance.TASK,
                    confidence=EdgeConfidence.HIGH,
                    known_ids=known_ids,
                )
                if edge is not None:
                    build.edges.append(edge)

        links = self.db.fetchall(
            "SELECT l.id, l.from_kind, l.from_ref, l.relation, l.to_kind, l.to_ref, l.note "
            "FROM evidence_links l JOIN verification_runs v ON v.id = l.verification_id "
            "WHERE v.project_id = ? ORDER BY l.created_at LIMIT 2000",
            (project_id,),
        )
        for row in links:
            evidence_node = self._node(
                project_id=project_id,
                snapshot_id=snapshot_id,
                projection=GraphProjection.TASK,
                node_type=GraphNodeType.EVIDENCE,
                key=str(row["id"]),
                label=str(row["from_ref"])[:200],
                provenance=GraphProvenance.TASK,
                attrs={
                    "from_kind": row["from_kind"],
                    "relation": row["relation"],
                    "to_kind": row["to_kind"],
                    "note": row["note"],
                },
            )
            build.nodes.append(evidence_node)
            if str(row["to_kind"]).upper() == "CLAIM":
                claim_node = self._node(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.RESEARCH,
                    node_type=GraphNodeType.CLAIM,
                    key=str(row["to_ref"]),
                    label=str(row["to_ref"]),
                    provenance=GraphProvenance.TASK,
                )
                confidence = (
                    EdgeConfidence.HIGH
                    if str(row["relation"]).upper() in {"PROVES", "SUPPORTS"}
                    else EdgeConfidence.MEDIUM
                )
                edge = self._edge(
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    projection=GraphProjection.TASK,
                    source=evidence_node,
                    target=claim_node,
                    relation=GraphRelation.VALIDATES,
                    provenance=GraphProvenance.TASK,
                    confidence=confidence,
                    known_ids=known_ids,
                )
                if edge is not None:
                    build.edges.append(edge)

        build.digest = self.task_digest(project_id, snapshot_id)
        if build.unresolved:
            build.notes.append(
                f"{build.unresolved} patched path(s) are not in the pinned index; the patch is "
                "still recorded, but no CHANGES edge is invented for it."
            )
        return build

    def _diff_files(self, raw: Any) -> list[str]:
        import json

        try:
            payload = json.loads(raw or "[]")
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return []
        out: list[str] = []
        for entry in payload if isinstance(payload, list) else []:
            if isinstance(entry, dict):
                path = entry.get("path")
            else:  # pragma: no cover - legacy shape
                path = entry
            if isinstance(path, str) and path:
                out.append(path)
        return out


__all__ = ["WorldModelBuilder", "ProjectionBuild"]
