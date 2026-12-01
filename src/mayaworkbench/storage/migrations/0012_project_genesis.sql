-- WP9 — project genesis: idea -> specification -> plan -> scaffold -> task.
--
-- A genesis is the greenfield counterpart of a task. A task starts from a
-- pinned snapshot of an existing repository; a genesis starts from a sentence
-- and has to *create* the first commit it will later pin. The stage ordering is
-- enforced by the domain model, so the columns here only need to record which
-- artefacts exist.
--
-- No row in this schema asserts that generated content is correct. A spec, plan
-- and scaffold are reviewable proposals plus their provenance; verification of
-- the resulting code still happens through the ordinary task and verification
-- pipeline.

CREATE TABLE project_geneses (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    idea            TEXT NOT NULL,
    title           TEXT NOT NULL,
    slug            TEXT NOT NULL,
    status          TEXT NOT NULL,
    spec_id         TEXT,
    plan_id         TEXT,
    scaffold_id     TEXT,
    task_id         TEXT,
    repository_id   TEXT,
    snapshot_id     TEXT,
    strategy        TEXT,
    details_json    TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX ix_geneses_project ON project_geneses(project_id, created_at);
CREATE INDEX ix_geneses_status ON project_geneses(project_id, status);
-- A slug identifies one idea within a project; re-running the same idea must
-- resume the existing genesis instead of forking a second pipeline.
CREATE UNIQUE INDEX ux_geneses_project_slug ON project_geneses(project_id, slug);

CREATE TABLE genesis_questions (
    id              TEXT PRIMARY KEY,
    genesis_id      TEXT NOT NULL REFERENCES project_geneses(id) ON DELETE CASCADE,
    ordinal         INTEGER NOT NULL,
    question        TEXT NOT NULL,
    rationale       TEXT NOT NULL DEFAULT '',
    answer          TEXT,
    assumed         INTEGER NOT NULL DEFAULT 0,
    answered_by     TEXT,
    answered_at     TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX ix_genesis_questions_genesis ON genesis_questions(genesis_id, ordinal);
CREATE UNIQUE INDEX ux_genesis_questions_ordinal ON genesis_questions(genesis_id, ordinal);

CREATE TABLE genesis_decisions (
    id                  TEXT PRIMARY KEY,
    genesis_id          TEXT NOT NULL REFERENCES project_geneses(id) ON DELETE CASCADE,
    key                 TEXT NOT NULL,
    kind                TEXT NOT NULL,
    statement           TEXT NOT NULL,
    rationale           TEXT NOT NULL DEFAULT '',
    alternatives_json   TEXT NOT NULL DEFAULT '[]',
    source_question_id  TEXT,
    created_at          TEXT NOT NULL
);
CREATE INDEX ix_genesis_decisions_genesis ON genesis_decisions(genesis_id, key);

CREATE TABLE genesis_specs (
    id                  TEXT PRIMARY KEY,
    genesis_id          TEXT NOT NULL REFERENCES project_geneses(id) ON DELETE CASCADE,
    version             INTEGER NOT NULL,
    title               TEXT NOT NULL,
    problem             TEXT NOT NULL,
    users_json          TEXT NOT NULL DEFAULT '[]',
    user_stories_json   TEXT NOT NULL DEFAULT '[]',
    criteria_json       TEXT NOT NULL DEFAULT '[]',
    non_goals_json      TEXT NOT NULL DEFAULT '[]',
    constraints_json    TEXT NOT NULL DEFAULT '[]',
    assumptions_json    TEXT NOT NULL DEFAULT '[]',
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    content_sha256      TEXT NOT NULL,
    artifact_id         TEXT,
    created_at          TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_genesis_specs_version ON genesis_specs(genesis_id, version);

CREATE TABLE genesis_plans (
    id                      TEXT PRIMARY KEY,
    genesis_id              TEXT NOT NULL REFERENCES project_geneses(id) ON DELETE CASCADE,
    spec_id                 TEXT NOT NULL REFERENCES genesis_specs(id) ON DELETE CASCADE,
    version                 INTEGER NOT NULL,
    summary                 TEXT NOT NULL,
    stack_json              TEXT NOT NULL DEFAULT '[]',
    modules_json            TEXT NOT NULL DEFAULT '[]',
    milestones_json         TEXT NOT NULL DEFAULT '[]',
    risks_json              TEXT NOT NULL DEFAULT '[]',
    commands_json           TEXT NOT NULL DEFAULT '[]',
    content_sha256          TEXT NOT NULL,
    artifact_id             TEXT,
    model_invocation_id     TEXT,
    created_at              TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_genesis_plans_version ON genesis_plans(genesis_id, version);

CREATE TABLE genesis_scaffolds (
    id              TEXT PRIMARY KEY,
    genesis_id      TEXT NOT NULL REFERENCES project_geneses(id) ON DELETE CASCADE,
    plan_id         TEXT NOT NULL REFERENCES genesis_plans(id) ON DELETE CASCADE,
    strategy        TEXT NOT NULL,
    repository_id   TEXT,
    snapshot_id     TEXT,
    commit_sha      TEXT,
    root_path       TEXT NOT NULL DEFAULT '',
    files_json      TEXT NOT NULL DEFAULT '[]',
    total_bytes     INTEGER NOT NULL DEFAULT 0,
    warnings_json   TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL
);
CREATE INDEX ix_genesis_scaffolds_genesis ON genesis_scaffolds(genesis_id, created_at);
