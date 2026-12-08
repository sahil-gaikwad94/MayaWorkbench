-- WP2 — engineering world model.
--
-- The graph is a *derived projection*. Every row records which projection and
-- which source system produced it, plus the contract version it was written
-- with, so a reader can decide whether to trust it instead of assuming that a
-- row exists because the fact is current.
--
-- Identity is content-derived (hashed natural keys), so re-ingesting the same
-- facts is an UPDATE. Edges cascade with either endpoint: a removed file can
-- never leave a dangling relation behind.

CREATE TABLE graph_nodes (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    snapshot_id     TEXT,
    projection      TEXT NOT NULL,
    node_type       TEXT NOT NULL,
    key             TEXT NOT NULL,
    label           TEXT NOT NULL,
    path            TEXT,
    line            INTEGER,
    confidence      TEXT NOT NULL,
    provenance      TEXT NOT NULL,
    source_version  TEXT NOT NULL,
    attrs_json      TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (project_id, node_type, key)
);
CREATE INDEX idx_graph_nodes_snapshot ON graph_nodes(project_id, snapshot_id, node_type);
CREATE INDEX idx_graph_nodes_path ON graph_nodes(project_id, path);
CREATE INDEX idx_graph_nodes_projection ON graph_nodes(project_id, projection, snapshot_id);
CREATE INDEX idx_graph_nodes_type_key ON graph_nodes(node_type, key);

CREATE TABLE graph_edges (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    snapshot_id     TEXT,
    projection      TEXT NOT NULL,
    source_id       TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    target_id       TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    relation        TEXT NOT NULL,
    confidence      TEXT NOT NULL,
    provenance      TEXT NOT NULL,
    source_version  TEXT NOT NULL,
    line            INTEGER,
    evidence_json   TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (source_id, target_id, relation, provenance)
);
CREATE INDEX idx_graph_edges_source ON graph_edges(source_id, relation);
CREATE INDEX idx_graph_edges_target ON graph_edges(target_id, relation);
CREATE INDEX idx_graph_edges_snapshot ON graph_edges(project_id, snapshot_id, relation);
CREATE INDEX idx_graph_edges_projection ON graph_edges(project_id, projection, snapshot_id);

-- One row per (snapshot, projection): the digest of the source facts at the
-- time of ingestion. A query recomputes the digest and refuses to serve rows
-- whose sources have moved on.
CREATE TABLE graph_ingestions (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    snapshot_id     TEXT NOT NULL,
    projection      TEXT NOT NULL,
    source_version  TEXT NOT NULL,
    node_count      INTEGER NOT NULL,
    edge_count      INTEGER NOT NULL,
    digest          TEXT NOT NULL,
    ingested_at     TEXT NOT NULL,
    UNIQUE (project_id, snapshot_id, projection)
);
CREATE INDEX idx_graph_ingestions_project ON graph_ingestions(project_id, snapshot_id);
