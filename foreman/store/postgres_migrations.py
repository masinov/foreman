"""The Postgres schema, by migration number.

The list starts from one baseline, which builds the schema the SQLite store
had at ``POSTGRES_BASELINE_VERSION`` under that same number
(``docs/guide/moving-the-store-to-postgres.md``); the SQLite history before it
is gone with SQLite (FOR-191). Every later migration is appended here. A
migration's description is kept as it was first written: it is in the ledger
of every database that applied it.

Types: times are ``timestamptz``, JSON is ``json`` (the text as written, key order and spacing kept) and flags are ``boolean``;
the connection's loaders (``postgres.py``) return the first two as text, as
the models hold them. Two columns that hold text that is not JSON
(``tasks.completion_evidence_json`` holds ``''`` until a task has evidence,
``tasks.step_start_dirty`` a text the history module reads) stay ``text``.
"""

from __future__ import annotations

#: The schema version the baseline builds: the SQLite store's at that number.
POSTGRES_BASELINE_VERSION = 46

_BASELINE = """
CREATE TABLE projects (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    repo_path        TEXT NOT NULL,
    spec_path        TEXT,
    methodology      TEXT NOT NULL DEFAULT 'development',
    workflow_id      TEXT NOT NULL,
    default_branch   TEXT NOT NULL DEFAULT 'main',
    settings_json    JSON NOT NULL DEFAULT '{}',
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL,
    autonomy_level   TEXT NOT NULL DEFAULT 'supervised'
                     CHECK (autonomy_level IN ('directed', 'supervised', 'autonomous')),
    task_key_prefix  TEXT NOT NULL DEFAULT '',
    task_key_seq     INTEGER NOT NULL DEFAULT 0,
    finding_key_seq  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE sprints (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    title         TEXT NOT NULL,
    goal          TEXT,
    status        TEXT NOT NULL DEFAULT 'planned'
                  CHECK (status IN ('planned', 'active', 'completed', 'cancelled')),
    order_index   INTEGER NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL,
    started_at    TIMESTAMPTZ,
    completed_at  TIMESTAMPTZ,
    kind          TEXT NOT NULL DEFAULT 'sprint' CHECK (kind IN ('sprint', 'backlog')),
    CONSTRAINT sprints_backlog_status
        CHECK (kind <> 'backlog' OR status = 'planned')
);

CREATE TABLE tasks (
    id                        TEXT PRIMARY KEY,
    sprint_id                 TEXT NOT NULL REFERENCES sprints(id),
    project_id                TEXT NOT NULL REFERENCES projects(id),
    title                     TEXT NOT NULL,
    description               TEXT,
    status                    TEXT NOT NULL DEFAULT 'todo'
                              CHECK (status IN ('triage', 'todo', 'in_progress', 'blocked',
                                                'done', 'cancelled', 'declined')),
    task_type                 TEXT NOT NULL DEFAULT 'feature'
                              CHECK (task_type IN ('feature', 'fix', 'refactor', 'docs',
                                                   'spike', 'chore')),
    priority                  INTEGER NOT NULL DEFAULT 0,
    order_index               INTEGER NOT NULL DEFAULT 0,
    branch_name               TEXT,
    assigned_role             TEXT,
    acceptance_criteria       TEXT,
    blocked_reason            TEXT,
    created_by                TEXT NOT NULL DEFAULT 'human',
    depends_on_task_ids       JSON NOT NULL DEFAULT '[]',
    workflow_current_step     TEXT,
    workflow_carried_output   TEXT,
    step_visit_counts         JSON NOT NULL DEFAULT '{}',
    created_at                TIMESTAMPTZ NOT NULL,
    started_at                TIMESTAMPTZ,
    completed_at              TIMESTAMPTZ,
    completion_evidence_json  TEXT NOT NULL DEFAULT '',
    executor_overrides_json   JSON NOT NULL DEFAULT '{}',
    task_key                  TEXT NOT NULL DEFAULT '',
    worktree_path             TEXT,
    source_system             TEXT,
    source_ref                TEXT,
    source_url                TEXT,
    reporter                  TEXT,
    paused_at                 TIMESTAMPTZ,
    paused_by                 TEXT,
    pause_mode                TEXT CHECK (pause_mode IS NULL
                                          OR pause_mode IN ('finish_step', 'now')),
    block_requested           TEXT,
    step_failures             JSON NOT NULL DEFAULT '{}',
    rests_on_json             JSON NOT NULL DEFAULT '[]',
    labels_json               JSON NOT NULL DEFAULT '[]',
    step_start_step           TEXT,
    step_start_head           TEXT,
    frozen_json               JSON NOT NULL DEFAULT '{}',
    step_start_dirty          TEXT,
    runs_pruned               BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE runs (
    id                     TEXT PRIMARY KEY,
    task_id                TEXT NOT NULL REFERENCES tasks(id),
    project_id             TEXT NOT NULL REFERENCES projects(id),
    role_id                TEXT NOT NULL,
    workflow_step          TEXT NOT NULL,
    status                 TEXT NOT NULL DEFAULT 'pending'
                           CHECK (status IN ('pending', 'running', 'completed', 'failed',
                                             'killed', 'timeout')),
    outcome                TEXT,
    outcome_detail         TEXT,
    agent_backend          TEXT NOT NULL,
    model                  TEXT,
    session_id             TEXT,
    branch_name            TEXT,
    prompt_text            TEXT,
    cost_usd               DOUBLE PRECISION DEFAULT 0.0,
    token_count            BIGINT DEFAULT 0,
    duration_ms            BIGINT,
    retry_count            INTEGER DEFAULT 0,
    started_at             TIMESTAMPTZ,
    completed_at           TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL,
    failure_type           TEXT,
    input_tokens           BIGINT NOT NULL DEFAULT 0,
    output_tokens          BIGINT NOT NULL DEFAULT 0,
    cache_read_tokens      BIGINT NOT NULL DEFAULT 0,
    cache_creation_tokens  BIGINT NOT NULL DEFAULT 0,
    commit_sha             TEXT,
    session_cost_usd       DOUBLE PRECISION,
    record_json            JSON,
    verdict_refused        BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE findings (
    id                      TEXT PRIMARY KEY,
    project_id              TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    finding_key             TEXT NOT NULL,
    title                   TEXT NOT NULL,
    detail                  TEXT,
    severity                TEXT NOT NULL CHECK (severity IN ('S1', 'S2', 'S3', 'S4')),
    evidence                TEXT,
    path                    TEXT,
    match_key               TEXT NOT NULL,
    source                  TEXT NOT NULL CHECK (source IN ('agent', 'review', 'person')),
    reported_by             TEXT NOT NULL,
    found_task_key          TEXT,
    found_run_id            TEXT,
    found_commit            TEXT,
    recurrence_of           TEXT REFERENCES findings(id),
    decision                TEXT CHECK (decision IS NULL
                                        OR decision IN ('accepted', 'duplicate', 'declined')),
    task_key                TEXT,
    duplicate_of            TEXT REFERENCES findings(id),
    decline_reason          TEXT,
    decided_by              TEXT,
    decided_at              TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL,
    introduced_by           TEXT,
    missed_by               TEXT CHECK (missed_by IS NULL OR missed_by IN
                                ('criteria', 'tests', 'review', 'caught_by_review',
                                 'person', 'no_check')),
    missing_check           TEXT,
    introduced_built_by     TEXT,
    introduced_reviewed_by  TEXT,
    check_kind              TEXT CHECK (check_kind IS NULL
                                        OR check_kind IN ('verified', 'person')),
    check_path              TEXT,
    check_task_key          TEXT,
    check_commit            TEXT,
    check_note              TEXT,
    check_added_by          TEXT,
    check_added_at          TIMESTAMPTZ,
    UNIQUE (project_id, finding_key),
    CHECK (COALESCE(decision = 'accepted', FALSE) = (task_key IS NOT NULL)),
    CHECK (COALESCE(decision = 'duplicate', FALSE) = (duplicate_of IS NOT NULL)),
    CHECK (duplicate_of IS NULL OR duplicate_of <> id)
);

CREATE TABLE events (
    id            TEXT PRIMARY KEY,
    run_id        TEXT REFERENCES runs(id),
    task_id       TEXT,
    sprint_id     TEXT REFERENCES sprints(id) ON DELETE CASCADE,
    project_id    TEXT NOT NULL,
    event_type    TEXT NOT NULL,
    role_id       TEXT,
    timestamp     TIMESTAMPTZ NOT NULL,
    payload_json  JSON NOT NULL DEFAULT '{}',
    finding_id    TEXT REFERENCES findings(id),
    CHECK ((run_id IS NULL) = (task_id IS NULL)),
    CHECK (run_id IS NULL OR sprint_id IS NULL)
);

CREATE TABLE agent_task_filings (
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    digest          TEXT NOT NULL,
    task_key        TEXT NOT NULL,
    filed_task_key  TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, digest)
);

CREATE TABLE api_tokens (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    token_hash    TEXT NOT NULL,
    scopes_json   JSON NOT NULL DEFAULT '["intake"]',
    created_by    TEXT NOT NULL DEFAULT 'human',
    created_at    TIMESTAMPTZ NOT NULL,
    last_used_at  TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ
);

CREATE TABLE decision_gates (
    id                    TEXT PRIMARY KEY,
    project_id            TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sprint_id             TEXT NOT NULL REFERENCES sprints(id) ON DELETE CASCADE,
    raised_at             TIMESTAMPTZ NOT NULL,
    conflict_description  TEXT NOT NULL,
    suggested_order       JSON NOT NULL DEFAULT '[]',
    suggested_reason      TEXT NOT NULL DEFAULT '',
    status                TEXT NOT NULL DEFAULT 'pending',
    resolved_at           TIMESTAMPTZ,
    resolved_by           TEXT
);

CREATE TABLE definitions (
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('role', 'workflow')),
    definition_id  TEXT NOT NULL,
    revision       INTEGER NOT NULL,
    body           TEXT NOT NULL,
    removed        BOOLEAN NOT NULL DEFAULT FALSE,
    changed_by     TEXT NOT NULL,
    changed_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, kind, definition_id, revision)
);

CREATE TABLE workspace_definitions (
    kind           TEXT NOT NULL CHECK (kind IN ('role', 'workflow')),
    definition_id  TEXT NOT NULL,
    revision       INTEGER NOT NULL,
    body           TEXT NOT NULL,
    removed        BOOLEAN NOT NULL DEFAULT FALSE,
    changed_by     TEXT NOT NULL,
    changed_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (kind, definition_id, revision)
);

CREATE TABLE engine_commands (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    command          TEXT NOT NULL
                     CHECK (command IN ('pause', 'resume', 'run_task',
                                        'stop_task', 'steer_task', 'shutdown')),
    task_id          TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    requested_by     TEXT NOT NULL,
    requested_at     TIMESTAMPTZ NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'acknowledged', 'completed', 'rejected')),
    acknowledged_at  TIMESTAMPTZ,
    completed_at     TIMESTAMPTZ,
    result_detail    TEXT
);

CREATE TABLE holds (
    scope       TEXT NOT NULL CHECK (scope IN ('sprint', 'workspace')),
    scope_id    TEXT NOT NULL,
    project_id  TEXT REFERENCES projects(id) ON DELETE CASCADE,
    reason      TEXT NOT NULL,
    set_by      TEXT NOT NULL,
    set_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (scope, scope_id)
);

CREATE TABLE human_gate_decisions (
    id                TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    workflow_step     TEXT NOT NULL,
    decision          TEXT NOT NULL CHECK (decision IN ('approve', 'deny', 'steer')),
    note              TEXT,
    decided_by        TEXT NOT NULL DEFAULT 'human',
    decided_at        TIMESTAMPTZ NOT NULL,
    run_id            TEXT REFERENCES runs(id) ON DELETE SET NULL,
    branch_sha        TEXT,
    base_sha          TEXT,
    plan_fingerprint  TEXT,
    plan_run_id       TEXT,
    version_named     BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE leases (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL,
    resource_type  TEXT NOT NULL,
    resource_id    TEXT NOT NULL,
    holder_id      TEXT NOT NULL,
    lease_token    TEXT NOT NULL,
    fencing_token  INTEGER NOT NULL DEFAULT 1,
    status         TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active', 'released', 'expired')),
    acquired_at    TIMESTAMPTZ NOT NULL,
    heartbeat_at   TIMESTAMPTZ NOT NULL,
    expires_at     TIMESTAMPTZ NOT NULL,
    released_at    TIMESTAMPTZ
);

CREATE TABLE merge_waivers (
    id            TEXT PRIMARY KEY,
    task_id       TEXT NOT NULL,
    project_id    TEXT NOT NULL,
    waiver_type   TEXT NOT NULL,
    reason        TEXT NOT NULL,
    approved_by   TEXT NOT NULL,
    approved_at   TIMESTAMPTZ NOT NULL,
    branch_name   TEXT NOT NULL,
    head_sha      TEXT NOT NULL,
    base_sha      TEXT NOT NULL,
    expires_at    TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ
);

CREATE TABLE meta_sessions (
    project_id  TEXT PRIMARY KEY REFERENCES projects(id),
    session_id  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE meta_turns (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id),
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    text            TEXT NOT NULL,
    tool_uses_json  JSON NOT NULL DEFAULT '[]',
    origin          TEXT NOT NULL DEFAULT 'chat',
    created_at      TIMESTAMPTZ NOT NULL
);

CREATE TABLE notification_destinations (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'webhook',
    target       TEXT NOT NULL,
    config_json  JSON NOT NULL DEFAULT '{}',
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL
);

CREATE TABLE notification_deliveries (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    destination_id   TEXT NOT NULL REFERENCES notification_destinations(id)
                     ON DELETE CASCADE,
    task_id          TEXT,
    event_id         TEXT,
    kind             TEXT NOT NULL,
    payload_json     JSON NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'delivered', 'failed')),
    attempts         INTEGER NOT NULL DEFAULT 0,
    max_attempts     INTEGER NOT NULL DEFAULT 5,
    next_attempt_at  TIMESTAMPTZ NOT NULL,
    last_error       TEXT,
    created_at       TIMESTAMPTZ NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL,
    delivered_at     TIMESTAMPTZ
);

CREATE TABLE proposals (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    proposed_by      TEXT NOT NULL,
    session_id       TEXT,
    turn_id          TEXT,
    reason           TEXT NOT NULL,
    operations_json  JSON NOT NULL,
    leaves_json      JSON NOT NULL DEFAULT '[]',
    names_json       JSON NOT NULL DEFAULT '{}',
    state            TEXT NOT NULL DEFAULT 'proposed'
                     CHECK (state IN ('proposed', 'confirmed', 'declined', 'failed')),
    created_at       TIMESTAMPTZ NOT NULL,
    decided_by       TEXT,
    decided_at       TIMESTAMPTZ,
    outcome_json     JSON NOT NULL DEFAULT '{}'
);

CREATE TABLE review_collections (
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_key        TEXT NOT NULL,
    merge_event_id  TEXT NOT NULL,
    merged_at       TIMESTAMPTZ NOT NULL,
    collected_at    TIMESTAMPTZ,
    collected_by    TEXT,
    reported        INTEGER,
    sighted         INTEGER,
    failed_at       TIMESTAMPTZ,
    error           TEXT,
    PRIMARY KEY (project_id, task_key)
);

CREATE TABLE task_merges (
    event_id       TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_key       TEXT NOT NULL,
    merged_at      TIMESTAMPTZ NOT NULL,
    sha            TEXT,
    target_before  TEXT
);

CREATE INDEX idx_agent_task_filings_task ON agent_task_filings(project_id, task_key);
CREATE UNIQUE INDEX idx_api_tokens_hash ON api_tokens(token_hash);
CREATE INDEX idx_api_tokens_project ON api_tokens(project_id, created_at);
CREATE INDEX idx_decision_gates_project ON decision_gates(project_id, status);
CREATE INDEX idx_engine_commands_project_status
    ON engine_commands(project_id, status, requested_at);
CREATE INDEX idx_events_finding ON events(finding_id, timestamp);
CREATE INDEX idx_events_project ON events(project_id, timestamp);
CREATE INDEX idx_events_run ON events(run_id, timestamp);
CREATE INDEX idx_events_sprint ON events(sprint_id, timestamp);
CREATE INDEX idx_events_task ON events(task_id, timestamp);
CREATE INDEX idx_events_type ON events(event_type, timestamp);
CREATE INDEX idx_findings_duplicate ON findings(duplicate_of);
CREATE INDEX idx_findings_found_task ON findings(project_id, found_task_key);
CREATE INDEX idx_findings_introduced ON findings(project_id, introduced_by);
CREATE INDEX idx_findings_match ON findings(project_id, match_key);
CREATE INDEX idx_findings_project ON findings(project_id, created_at);
CREATE INDEX idx_findings_task ON findings(project_id, task_key);
CREATE INDEX idx_human_gate_decisions_task ON human_gate_decisions(task_id, workflow_step);
CREATE UNIQUE INDEX idx_leases_active_resource_unique
    ON leases(project_id, resource_type, resource_id) WHERE status = 'active';
CREATE INDEX idx_leases_expires ON leases(expires_at) WHERE status = 'active';
CREATE INDEX idx_leases_holder ON leases(holder_id) WHERE status = 'active';
CREATE INDEX idx_leases_project_resource
    ON leases(project_id, resource_type, resource_id) WHERE status = 'active';
CREATE INDEX idx_merge_waivers_task ON merge_waivers(task_id);
CREATE INDEX idx_meta_turns_project ON meta_turns(project_id, created_at);
CREATE INDEX idx_notification_deliveries_due
    ON notification_deliveries(project_id, status, next_attempt_at);
CREATE UNIQUE INDEX idx_notification_deliveries_event
    ON notification_deliveries(destination_id, event_id) WHERE event_id IS NOT NULL;
CREATE UNIQUE INDEX idx_notification_destinations_name
    ON notification_destinations(project_id, name);
CREATE INDEX idx_proposals_project ON proposals(project_id, created_at);
CREATE INDEX idx_proposals_turn ON proposals(turn_id) WHERE turn_id IS NOT NULL;
CREATE INDEX idx_review_collections_waiting
    ON review_collections(project_id) WHERE collected_at IS NULL AND failed_at IS NULL;
CREATE INDEX idx_runs_project ON runs(project_id, created_at);
CREATE INDEX idx_runs_project_completed ON runs(project_id, completed_at);
CREATE INDEX idx_runs_task ON runs(task_id, created_at);
CREATE UNIQUE INDEX idx_sprints_active_project ON sprints(project_id) WHERE status = 'active';
CREATE UNIQUE INDEX idx_sprints_backlog_project ON sprints(project_id) WHERE kind = 'backlog';
CREATE INDEX idx_task_merges_task ON task_merges(project_id, task_key);
CREATE INDEX idx_tasks_project ON tasks(project_id);
CREATE INDEX idx_tasks_source ON tasks(project_id, source_system, source_ref);
CREATE INDEX idx_tasks_sprint ON tasks(sprint_id);
CREATE INDEX idx_tasks_task_key ON tasks(project_id, task_key);
CREATE UNIQUE INDEX idx_tasks_task_key_unique
    ON tasks(project_id, task_key) WHERE task_key <> '';

-- SQLite's events_merge_* triggers: a merge event records the task's merge and,
-- for the task's first merge, a review that waits to be collected.
CREATE FUNCTION events_record_merge() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    IF NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL THEN
        INSERT INTO task_merges
            (event_id, project_id, task_key, merged_at, sha, target_before)
        SELECT NEW.id, t.project_id, t.task_key, NEW.timestamp,
               NEW.payload_json->>'sha', NEW.payload_json->>'target_before'
        FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
          AND NOT EXISTS (SELECT 1 FROM task_merges m WHERE m.event_id = NEW.id);

        INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
        SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
        FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
          AND NOT EXISTS (SELECT 1 FROM review_collections c
                          WHERE c.project_id = t.project_id AND c.task_key = t.task_key)
          AND NOT EXISTS (SELECT 1 FROM task_merges m
                          WHERE m.project_id = t.project_id AND m.task_key = t.task_key
                            AND m.event_id <> NEW.id);
    END IF;
    RETURN NULL;
END
$body$;

CREATE TRIGGER events_merge_records AFTER INSERT ON events
    FOR EACH ROW EXECUTE FUNCTION events_record_merge();
CREATE TRIGGER events_merge_records_on_update AFTER UPDATE OF event_type, task_id ON events
    FOR EACH ROW EXECUTE FUNCTION events_record_merge();
"""

#: (version, description, sql), as ``MIGRATIONS`` is.
POSTGRES_MIGRATIONS: list[tuple[int, str, str]] = [
    (
        POSTGRES_BASELINE_VERSION,
        "baseline: the schema SQLite has at this version",
        _BASELINE,
    ),
    (
        47,
        "events are numbered per project in commit order: projects.event_seq, events.seq (ADR-0047 section 2)",
        """
ALTER TABLE projects ADD COLUMN event_seq INTEGER NOT NULL DEFAULT 0;
ALTER TABLE events ADD COLUMN seq INTEGER NOT NULL DEFAULT 0;
UPDATE events SET seq = n FROM (
    SELECT id, ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY timestamp, id) AS n
    FROM events
) numbered WHERE numbered.id = events.id;
UPDATE projects SET event_seq = COALESCE(
    (SELECT MAX(seq) FROM events WHERE events.project_id = projects.id), 0);
CREATE UNIQUE INDEX idx_events_project_seq ON events(project_id, seq);
""",
    ),
    (
        48,
        "whole numbers are bigint, as SQLite's INTEGER is 64-bit: a priority of 3000000000 fits on both",
        """
DO $body$
DECLARE
    col record;
BEGIN
    FOR col IN
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = current_schema() AND data_type IN ('integer', 'smallint')
        ORDER BY table_name, ordinal_position
    LOOP
        EXECUTE format('ALTER TABLE %I ALTER COLUMN %I TYPE BIGINT', col.table_name, col.column_name);
    END LOOP;
END
$body$;
""",
    ),
    (
        49,
        "people, their sessions and one-time password links (ADR-0050 section 1, ADR-0047 section 3)",
        """
CREATE TABLE people (
    id                      TEXT PRIMARY KEY,
    login                   TEXT NOT NULL,
    name                    TEXT NOT NULL,
    password_hash           TEXT NOT NULL DEFAULT '',
    is_administrator        BOOLEAN NOT NULL DEFAULT FALSE,
    disabled_at             TIMESTAMPTZ,
    created_by              TEXT NOT NULL DEFAULT '',
    created_at              TIMESTAMPTZ NOT NULL,
    failed_sign_ins         BIGINT NOT NULL DEFAULT 0,
    last_failed_sign_in_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_people_login ON people (lower(login));

CREATE TABLE sessions (
    id            TEXT PRIMARY KEY,
    person_id     TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    token_hash    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL,
    last_seen_at  TIMESTAMPTZ NOT NULL,
    expires_at    TIMESTAMPTZ NOT NULL,
    ended_at      TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_sessions_token_hash ON sessions (token_hash);
CREATE INDEX idx_sessions_person ON sessions (person_id);

CREATE TABLE password_links (
    id          TEXT PRIMARY KEY,
    person_id   TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_password_links_token_hash ON password_links (token_hash);
CREATE INDEX idx_password_links_person ON password_links (person_id);
""",
    ),
    (
        50,
        "a project's owners and members (ADR-0050 section 2)",
        """
CREATE TABLE project_members (
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    person_id   TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('owner', 'member')),
    added_by    TEXT NOT NULL DEFAULT '',
    added_at    TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, person_id)
);
CREATE INDEX idx_project_members_person ON project_members (person_id);
""",
    ),
    (
        51,
        "who wrote a turn of the manager's conversation, and for whom the manager proposed (ADR-0050 section 4)",
        """
ALTER TABLE meta_turns ADD COLUMN actor TEXT;
ALTER TABLE proposals ADD COLUMN on_behalf_of TEXT;
""",
    ),
    (
        52,
        "a person's tokens and the command line's device codes (ADR-0047 section 3, ADR-0050 section 5)",
        """
CREATE TABLE personal_tokens (
    id            TEXT PRIMARY KEY,
    person_id     TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('personal', 'cli')),
    token_hash    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL,
    expires_at    TIMESTAMPTZ NOT NULL,
    last_used_at  TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_personal_tokens_hash ON personal_tokens (token_hash);
CREATE INDEX idx_personal_tokens_person ON personal_tokens (person_id);

CREATE TABLE device_codes (
    id                TEXT PRIMARY KEY,
    device_code_hash  TEXT NOT NULL,
    user_code         TEXT NOT NULL,
    client_name       TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL,
    expires_at        TIMESTAMPTZ NOT NULL,
    approved_by       TEXT REFERENCES people(id) ON DELETE CASCADE,
    decided_at        TIMESTAMPTZ,
    denied            BOOLEAN NOT NULL DEFAULT FALSE,
    consumed_at       TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_device_codes_hash ON device_codes (device_code_hash);
CREATE UNIQUE INDEX idx_device_codes_user_code ON device_codes (user_code);
""",
    ),
    (
        53,
        "a task's responsible person, and the person an API token's work is filed for (ADR-0050 section 3)",
        """
ALTER TABLE tasks ADD COLUMN responsible_id TEXT REFERENCES people(id) ON DELETE SET NULL;
CREATE INDEX idx_tasks_responsible ON tasks (responsible_id) WHERE responsible_id IS NOT NULL;
ALTER TABLE api_tokens ADD COLUMN responsible_id TEXT REFERENCES people(id) ON DELETE SET NULL;
""",
    ),
    (
        54,
        "workers, the steps sent to them and the events they send back (ADR-0047 section 4)",
        """
CREATE TABLE workers (
    id                TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    labels_json       JSON NOT NULL DEFAULT '[]',
    project_ids_json  JSON NOT NULL DEFAULT '[]',
    enrol_hash        TEXT,
    enrol_expires_at  TIMESTAMPTZ,
    credential_hash   TEXT,
    created_by        TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL,
    enrolled_at       TIMESTAMPTZ,
    last_seen_at      TIMESTAMPTZ,
    revoked_at        TIMESTAMPTZ
);
CREATE UNIQUE INDEX idx_workers_name ON workers (name);
CREATE UNIQUE INDEX idx_workers_enrol ON workers (enrol_hash) WHERE enrol_hash IS NOT NULL;
CREATE UNIQUE INDEX idx_workers_credential ON workers (credential_hash) WHERE credential_hash IS NOT NULL;

CREATE TABLE worker_steps (
    id                TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id           TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    backend           TEXT NOT NULL,
    config_json       JSON NOT NULL DEFAULT '{}',
    labels_json       JSON NOT NULL DEFAULT '[]',
    pinned_worker_id  TEXT REFERENCES workers(id) ON DELETE SET NULL,
    state             TEXT NOT NULL DEFAULT 'queued'
                      CHECK (state IN ('queued', 'running', 'finished', 'lost', 'cancelled')),
    worker_id         TEXT REFERENCES workers(id) ON DELETE SET NULL,
    fencing           BIGINT NOT NULL DEFAULT 0,
    step_token_hash   TEXT,
    lease_expires_at  TIMESTAMPTZ,
    last_event_seq    BIGINT NOT NULL DEFAULT 0,
    result_json       JSON NOT NULL DEFAULT '{}',
    created_at        TIMESTAMPTZ NOT NULL,
    acquired_at       TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ
);
CREATE INDEX idx_worker_steps_queued ON worker_steps (created_at) WHERE state = 'queued';
CREATE INDEX idx_worker_steps_task ON worker_steps (task_id, created_at);
CREATE UNIQUE INDEX idx_worker_steps_token ON worker_steps (step_token_hash) WHERE step_token_hash IS NOT NULL;

CREATE TABLE worker_step_events (
    step_id       TEXT NOT NULL REFERENCES worker_steps(id) ON DELETE CASCADE,
    seq           BIGINT NOT NULL,
    event_type    TEXT NOT NULL,
    payload_json  JSON NOT NULL DEFAULT '{}',
    timestamp     TEXT NOT NULL,
    PRIMARY KEY (step_id, seq)
);
""",
    ),
    (
        55,
        "the model gateway: a step's gateway credential and the tokens counted for it (ADR-0047 section 7)",
        """
ALTER TABLE worker_steps ADD COLUMN gateway_token_hash TEXT;
CREATE UNIQUE INDEX idx_worker_steps_gateway ON worker_steps (gateway_token_hash)
    WHERE gateway_token_hash IS NOT NULL;

CREATE TABLE gateway_usage (
    step_id                      TEXT NOT NULL,
    provider                     TEXT NOT NULL,
    model                        TEXT NOT NULL,
    project_id                   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id                      TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    requests                     BIGINT NOT NULL DEFAULT 0,
    input_tokens                 BIGINT NOT NULL DEFAULT 0,
    output_tokens                BIGINT NOT NULL DEFAULT 0,
    cache_creation_input_tokens  BIGINT NOT NULL DEFAULT 0,
    cache_read_input_tokens      BIGINT NOT NULL DEFAULT 0,
    first_at                     TIMESTAMPTZ NOT NULL,
    last_at                      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (step_id, provider, model)
);
CREATE INDEX idx_gateway_usage_task ON gateway_usage (task_id);
""",
    ),
    (
        56,
        "an engine command lifts the wait for a backend's usage window: retry",
        """
ALTER TABLE engine_commands DROP CONSTRAINT IF EXISTS engine_commands_command_check;
ALTER TABLE engine_commands ADD CONSTRAINT engine_commands_command_check
    CHECK (command IN ('pause', 'resume', 'run_task', 'stop_task', 'steer_task',
                       'retry', 'shutdown'));
""",
    ),
    (
        57,
        "a worker's last self-update: what it did when it looked at the server's commit",
        """
ALTER TABLE workers ADD COLUMN self_update_json JSON NOT NULL DEFAULT '{}';
""",
    ),
    (
        58,
        "a spent usage window per backend: the resident engine's waits, and the backend a retry names (ADR-0051)",
        """
ALTER TABLE engine_commands ADD COLUMN backend TEXT;

CREATE TABLE backend_waits (
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    backend      TEXT NOT NULL,
    holder_id    TEXT NOT NULL,
    until_at     TIMESTAMPTZ NOT NULL,
    retry_after  TEXT,
    detail       TEXT NOT NULL DEFAULT '',
    recorded_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, backend)
);
""",
    ),
    (
        59,
        "priority sorts one way, a higher number first: the unfinished tasks of a sprint have their "
        "priority negated, so no sprint changes its order (the backlog already took a higher number first)",
        """
UPDATE tasks SET priority = -priority
WHERE priority <> 0
  AND status NOT IN ('done', 'cancelled')
  AND sprint_id IN (SELECT id FROM sprints WHERE kind = 'sprint');
""",
    ),
    (
        60,
        "a registry of resources: at the server, a project or a worker, with who decides its use, "
        "and the server's resources a project names (ADR-0051 decision 9)",
        """
CREATE TABLE resources (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    place        TEXT NOT NULL CHECK (place IN ('server', 'project', 'worker')),
    project_id   TEXT REFERENCES projects(id) ON DELETE CASCADE,
    worker_id    TEXT REFERENCES workers(id) ON DELETE CASCADE,
    decided_by   TEXT NOT NULL CHECK (decided_by IN ('nobody', 'foreman', 'manager')),
    holders      BIGINT,
    manager      TEXT NOT NULL DEFAULT '',
    description  TEXT NOT NULL DEFAULT '',
    location     TEXT NOT NULL DEFAULT '',
    secret_ref   TEXT NOT NULL DEFAULT '',
    created_by   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL,
    CONSTRAINT resources_owner CHECK (
        (place = 'server' AND project_id IS NULL AND worker_id IS NULL)
        OR (place = 'project' AND project_id IS NOT NULL AND worker_id IS NULL)
        OR (place = 'worker' AND worker_id IS NOT NULL AND project_id IS NULL)
    ),
    CONSTRAINT resources_holders CHECK (
        (decided_by = 'foreman' AND holders IS NOT NULL AND holders >= 1)
        OR (decided_by <> 'foreman' AND holders IS NULL)
    ),
    CONSTRAINT resources_manager CHECK ((decided_by = 'manager') = (manager <> ''))
);
CREATE UNIQUE INDEX idx_resources_name ON resources
    (place, COALESCE(project_id, ''), COALESCE(worker_id, ''), name);
CREATE INDEX idx_resources_project ON resources (project_id) WHERE project_id IS NOT NULL;
CREATE INDEX idx_resources_worker ON resources (worker_id) WHERE worker_id IS NOT NULL;

CREATE TABLE project_resources (
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    resource_id  TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    added_by     TEXT NOT NULL DEFAULT '',
    added_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, resource_id)
);
CREATE INDEX idx_project_resources_resource ON project_resources (resource_id);
CREATE INDEX idx_leases_resource ON leases (resource_type, resource_id) WHERE status = 'active';
""",
    ),
    (
        61,
        "a workflow step's resources are held for it: a resource's lease names the task and run "
        "that hold it, a resource has as many active leases as its holders (the one-active-lease "
        "rule stays for every other kind), and a step that waits for resources is recorded "
        "(ADR-0051 decision 9)",
        """
ALTER TABLE leases ADD COLUMN task_id TEXT;
ALTER TABLE leases ADD COLUMN run_id TEXT;
DROP INDEX idx_leases_active_resource_unique;
CREATE UNIQUE INDEX idx_leases_active_resource_unique
    ON leases(project_id, resource_type, resource_id)
    WHERE status = 'active' AND resource_type <> 'resource';
CREATE INDEX idx_leases_task_resources ON leases (task_id)
    WHERE status = 'active' AND resource_type = 'resource';

CREATE TABLE resource_waits (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id       TEXT NOT NULL,
    step          TEXT NOT NULL,
    holder_id     TEXT NOT NULL,
    needs         TEXT[] NOT NULL,
    resource_ids  TEXT[] NOT NULL,
    blocking_ids  TEXT[] NOT NULL DEFAULT '{}',
    waited        JSONB NOT NULL DEFAULT '{}'::jsonb,
    asked_at      TIMESTAMPTZ NOT NULL,
    seen_at       TIMESTAMPTZ NOT NULL,
    ended_at      TIMESTAMPTZ,
    outcome       TEXT CHECK (outcome IS NULL OR outcome IN ('taken', 'left'))
);
CREATE UNIQUE INDEX idx_resource_waits_open_task ON resource_waits (task_id) WHERE ended_at IS NULL;
CREATE INDEX idx_resource_waits_open ON resource_waits (asked_at, id) WHERE ended_at IS NULL;
CREATE INDEX idx_resource_waits_project ON resource_waits (project_id, task_id);
""",
    ),
    (
        62,
        "every project has its merge as a resource of its own, of one holder: merges of one "
        "project are taken one at a time (ADR-0051 decision 4)",
        """
INSERT INTO resources (
    id, name, place, project_id, worker_id, decided_by, holders, manager,
    description, location, secret_ref, created_by, created_at
)
SELECT 'resource-merge-' || p.id, 'merge', 'project', p.id, NULL, 'foreman', 1, '',
       'The project''s merge: one merge at a time (built in)', '', '', 'foreman',
       clock_timestamp()
FROM projects p
ON CONFLICT DO NOTHING;
""",
    ),
    (
        63,
        "an agent holds a resource for one command (ADR-0051 decision 9): a resource's lease "
        "says whether a step or a command holds it and, for a command, the time it must be "
        "given back by; a task may wait for its step's resources and for a command's apart",
        """
ALTER TABLE leases ADD COLUMN hold_kind TEXT NOT NULL DEFAULT 'step'
    CHECK (hold_kind IN ('step', 'command'));
ALTER TABLE leases ADD COLUMN limit_at TIMESTAMPTZ;
ALTER TABLE resource_waits ADD COLUMN kind TEXT NOT NULL DEFAULT 'step'
    CHECK (kind IN ('step', 'command'));
DROP INDEX idx_resource_waits_open_task;
CREATE UNIQUE INDEX idx_resource_waits_open_task ON resource_waits (task_id, kind)
    WHERE ended_at IS NULL;
""",
    ),
    (
        64,
        "a task's block is on record: its kind, its step and what carrying on needs "
        "(tasks.block_json), and a Block waiting for a step's end carries its own "
        "(tasks.block_requested_json); a task that is not blocked holds none (ADR-0053 decision 6)",
        """
ALTER TABLE tasks ADD COLUMN block_json JSONB
    CHECK (block_json IS NULL OR block_json->>'kind' IN ('gate', 'question', 'step_cap', 'step_lost', 'step_timed_out', 'project_limit', 'models_exhausted', 'write_scope', 'route_unreadable', 'step_start', 'person', 'engine_error', 'branch', 'plan_refused', 'asks_exceeded', 'resource_refused', 'no_route', 'agent_blocker', 'unrecorded'));
ALTER TABLE tasks ADD COLUMN block_requested_json JSONB
    CHECK (block_requested_json IS NULL OR block_requested_json->>'kind' IN ('gate', 'question', 'step_cap', 'step_lost', 'step_timed_out', 'project_limit', 'models_exhausted', 'write_scope', 'route_unreadable', 'step_start', 'person', 'engine_error', 'branch', 'plan_refused', 'asks_exceeded', 'resource_refused', 'no_route', 'agent_blocker', 'unrecorded'));
-- An engine of the version before writes neither: whatever unblocks a task,
-- or withdraws a waiting Block, leaves no record of it behind, so a block it
-- makes later is never read with an older block's record.
CREATE FUNCTION tasks_block_record_cleared() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    IF NEW.status <> 'blocked' THEN
        NEW.block_json := NULL;
    END IF;
    IF NEW.block_requested IS NULL THEN
        NEW.block_requested_json := NULL;
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER tasks_block_record_cleared BEFORE INSERT OR UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION tasks_block_record_cleared();
""",
    ),
    (
        65,
        "why a task that could start does not, as the selector recorded it: the reason, the "
        "tasks it waits for and since when (task_start_waits); a block's scope is on its record "
        "(tasks.block_json), so a waiting task gives its place back and still counts in what "
        "conflicts (ADR-0053 decision 6)",
        """
CREATE TABLE task_start_waits (
    task_id      TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    reason       TEXT NOT NULL
        CHECK (reason IN ('places_taken', 'depends_on', 'overlaps', 'alone', 'queue_held')),
    waits_for    JSONB NOT NULL DEFAULT '[]'::jsonb,
    paths        JSONB NOT NULL DEFAULT '[]'::jsonb,
    since        TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_task_start_waits_project ON task_start_waits (project_id);
""",
    ),
    (
        66,
        "a task keeps the workflow it started with: a workflow instance pins its definition "
        "(workflow_instances, kept for good), ended when its task is done or cancelled; and a "
        "run records the digest of its role's definition (runs.role_digest) (ADR-0053 decision 1)",
        """
CREATE TABLE workflow_instances (
    id                 TEXT PRIMARY KEY,
    owner_kind         TEXT NOT NULL CHECK (owner_kind IN ('task', 'sprint')),
    -- No reference to tasks or sprints: an instance outlives its owner.
    owner_id           TEXT NOT NULL,
    project_id         TEXT NOT NULL REFERENCES projects(id),
    workflow_id        TEXT NOT NULL,
    definition_text    TEXT NOT NULL,
    definition_digest  TEXT NOT NULL,
    chosen_by          TEXT NOT NULL,
    started_at         TIMESTAMPTZ NOT NULL,
    ended_at           TIMESTAMPTZ,
    UNIQUE (owner_kind, owner_id)
);
CREATE INDEX idx_workflow_instances_project ON workflow_instances (project_id);
ALTER TABLE runs ADD COLUMN role_digest TEXT;
-- A task's instance ends when the task does, and goes on when it is
-- reopened, whichever engine (or person) wrote the status: one of the
-- version before included.
CREATE FUNCTION tasks_workflow_instance_ended() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    IF NEW.status IN ('done', 'cancelled') AND OLD.status NOT IN ('done', 'cancelled') THEN
        UPDATE workflow_instances SET ended_at = clock_timestamp()
        WHERE owner_kind = 'task' AND owner_id = NEW.id AND ended_at IS NULL;
    ELSIF NEW.status NOT IN ('done', 'cancelled') AND OLD.status IN ('done', 'cancelled') THEN
        UPDATE workflow_instances SET ended_at = NULL
        WHERE owner_kind = 'task' AND owner_id = NEW.id;
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER tasks_workflow_instance_ended AFTER UPDATE OF status ON tasks
    FOR EACH ROW EXECUTE FUNCTION tasks_workflow_instance_ended();
""",
    ),
    (
        67,
        "a task may name its workflow (tasks.named_workflow_id), and a project's workflow_rules "
        "may choose one by its type and labels; an instance records the rule that chose "
        "(workflow_instances.rule_position, rule_text) (ADR-0053 decision 1)",
        """
-- Written when a task is filed and changed only by set_task_named_workflow,
-- before the task's instance exists: an engine of the version before never
-- writes it, and reads the project's workflow as it did.
ALTER TABLE tasks ADD COLUMN named_workflow_id TEXT;
ALTER TABLE workflow_instances ADD COLUMN rule_position INTEGER;
ALTER TABLE workflow_instances ADD COLUMN rule_text TEXT;
""",
    ),
    (
        68,
        "every move of a task through its workflow is one transition, kept for good "
        "(transitions, a ledger nothing deletes or changes); and who asked for a block "
        "that waits for the task's step (tasks.block_requested_by) (ADR-0053 decision 2)",
        """
-- One row per move of an instance from a step to a step. No reference to
-- tasks, runs or instances: a row outlives the task, its run (pruned) and
-- everything else, and keeps their ids. An engine of the version before
-- writes none, and reads nothing here.
CREATE TABLE transitions (
    id            TEXT PRIMARY KEY,
    seq           BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    project_id    TEXT NOT NULL,
    owner_kind    TEXT NOT NULL CHECK (owner_kind IN ('task', 'sprint')),
    owner_id      TEXT NOT NULL,
    instance_id   TEXT,
    from_step     TEXT,
    to_step       TEXT,
    outcome       TEXT NOT NULL,
    made_by       TEXT NOT NULL CHECK (made_by IN ('step', 'policy', 'override')),
    actor         TEXT,
    reason        TEXT,
    subject       TEXT,
    run_id        TEXT,
    visit         INTEGER,
    facts_json    JSONB,
    default_step  TEXT,
    at            TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_transitions_owner ON transitions (owner_kind, owner_id, seq);
CREATE INDEX idx_transitions_project ON transitions (project_id);
-- The ledger is kept: a row is never deleted, nor changed once written.
CREATE FUNCTION transitions_kept() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    RAISE EXCEPTION 'transitions are a ledger: a row is neither deleted nor changed';
END
$body$;
CREATE TRIGGER transitions_kept BEFORE UPDATE OR DELETE ON transitions
    FOR EACH ROW EXECUTE FUNCTION transitions_kept();
-- Who asked for a Block that waits for the task's step to end: the move the
-- Block makes when it is applied names them. An engine of the version before
-- neither writes nor reads it.
ALTER TABLE tasks ADD COLUMN block_requested_by TEXT;
""",
    ),
    (
        69,
        "every recorded fact says who established it and what it is about: facts, a "
        "ledger nothing deletes or changes, written when a step ends (ADR-0053 decision 3)",
        """
-- One row per fact of an owner's step. No reference to tasks, runs or
-- instances: a row outlives the task, its run (pruned) and everything else,
-- and keeps their ids. The name is one of the registry in code
-- (foreman/domain/facts.py); the level is held here too. An engine of the
-- version before writes none, and reads nothing here.
CREATE TABLE facts (
    id            TEXT PRIMARY KEY,
    seq           BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    project_id    TEXT NOT NULL,
    owner_kind    TEXT NOT NULL CHECK (owner_kind IN ('task', 'sprint')),
    owner_id      TEXT NOT NULL,
    instance_id   TEXT,
    step          TEXT,
    visit         INTEGER,
    run_id        TEXT,
    name          TEXT NOT NULL,
    value_json    JSONB,
    level         TEXT NOT NULL
        CHECK (level IN ('engine_ran', 'engine_saw', 'agent_said', 'person_said')),
    actor         TEXT NOT NULL,
    subject_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    at            TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_facts_owner ON facts (owner_kind, owner_id, seq);
CREATE INDEX idx_facts_project ON facts (project_id);
-- The ledger is kept: a row is never deleted, nor changed once written.
CREATE FUNCTION facts_kept() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    RAISE EXCEPTION 'facts are a ledger: a row is neither deleted nor changed';
END
$body$;
CREATE TRIGGER facts_kept BEFORE UPDATE OR DELETE ON facts
    FOR EACH ROW EXECUTE FUNCTION facts_kept();
""",
    ),
    (
        70,
        "a visit of a step has a number of its own, apart from the cap's count: "
        "tasks.step_visit_numbers, never given back nor set back (FOR-F120)",
        """
-- The number of each step's latest visit, by step. The cap's count
-- (step_visit_counts) is given back and set back; this is not, so a step's
-- moves and facts are written under a number no other visit has. It starts
-- from the highest number a step already has: its count, or a visit its
-- moves or facts were written under. An engine of the version before
-- neither writes nor reads it.
ALTER TABLE tasks ADD COLUMN step_visit_numbers JSON NOT NULL DEFAULT '{}';
UPDATE tasks AS t SET step_visit_numbers = numbered.numbers
FROM (
    SELECT owner_id, json_object_agg(step, number) AS numbers
    FROM (
        SELECT owner_id, step, MAX(number) AS number
        FROM (
            SELECT tasks.id AS owner_id, counted.key AS step, counted.value::integer AS number
            FROM tasks, json_each_text(tasks.step_visit_counts) AS counted
            UNION ALL
            SELECT owner_id, from_step, visit FROM transitions
            WHERE owner_kind = 'task' AND from_step IS NOT NULL AND visit IS NOT NULL
            UNION ALL
            SELECT owner_id, step, visit FROM facts
            WHERE owner_kind = 'task' AND step IS NOT NULL AND visit IS NOT NULL
        ) AS known
        GROUP BY owner_id, step
        HAVING MAX(number) > 0
    ) AS highest
    GROUP BY owner_id
) AS numbered
WHERE t.id = numbered.owner_id;
""",
    ),
    (
        71,
        "a run keeps the fallback's text beside its prompt's: runs.fallback_text, the text "
        "step.given's fallback digest is of (FOR-296)",
        """
-- The whole prompt a step that resumes a session starts with instead when
-- the backend refuses the session. Null for a run that has none, and for
-- one recorded before. An engine of the version before neither writes nor
-- reads it; pruning old prompts nulls it with prompt_text.
ALTER TABLE runs ADD COLUMN fallback_text TEXT;
""",
    ),
    (
        72,
        "a person's move names where the task's last outcome had led and each check it passed "
        "over (transitions.led_to_json, transitions.passed_over_json); a merge waiver is such a "
        "move, the waivers given before are copied into the ledger, and a revocation is a row "
        "of its own (override_revocations) (ADR-0053 decision 2)",
        """
-- Where the task's last outcome had led, and each check the person passed
-- over, on a person's move (made_by 'override'). Null on every other move. An
-- engine of the version before writes neither, and reads nothing new.
ALTER TABLE transitions ADD COLUMN led_to_json JSONB;
ALTER TABLE transitions ADD COLUMN passed_over_json JSONB;
-- A person withdrawing what an override passed over: the move stays as it was
-- (the ledger is not changed), and this row says it no longer holds.
CREATE TABLE override_revocations (
    transition_id  TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL,
    owner_kind     TEXT NOT NULL,
    owner_id       TEXT NOT NULL,
    revoked_by     TEXT NOT NULL,
    revoked_at     TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_override_revocations_owner ON override_revocations (owner_kind, owner_id);
-- Every merge waiver given before is an override move of its task, under its
-- own id, with the check, the branch and the commits it was given at, so it
-- holds as it held. The step it was given at was not recorded: the move names
-- none. merge_waivers stays, unread, for a later migration to drop; an engine
-- of the version before still writes and reads it.
INSERT INTO transitions (
    id, project_id, owner_kind, owner_id, instance_id, from_step, to_step,
    outcome, made_by, actor, reason, subject, passed_over_json, at
)
SELECT
    w.id, w.project_id, 'task', w.task_id,
    (SELECT i.id FROM workflow_instances AS i WHERE i.owner_kind = 'task' AND i.owner_id = w.task_id),
    NULL, NULL, 'waive', 'override', w.approved_by, w.reason, NULLIF(w.head_sha, ''),
    jsonb_build_array(jsonb_strip_nulls(jsonb_build_object(
        'check', w.waiver_type,
        'branch', w.branch_name,
        'commit', NULLIF(w.head_sha, ''),
        'base', NULLIF(w.base_sha, ''),
        'expires_at', to_char(w.expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
    ))),
    w.approved_at
FROM merge_waivers AS w
ORDER BY w.approved_at, w.id
ON CONFLICT (id) DO NOTHING;
INSERT INTO override_revocations (transition_id, project_id, owner_kind, owner_id, revoked_by, revoked_at)
SELECT w.id, w.project_id, 'task', w.task_id, 'unrecorded', w.revoked_at
FROM merge_waivers AS w
WHERE w.revoked_at IS NOT NULL
ON CONFLICT (transition_id) DO NOTHING;
""",
    ),
    (
        73,
        "a worker's word is a level of its own: facts.level may be 'worker_said', what a "
        "worker says it did on its machine (a message it added to the text a step was "
        "handed: step.added), by the worker (FOR-298)",
        """
-- The levels are the code's list (foreman/domain/facts.py LEVELS). An engine
-- of the version before writes no worker_said fact; one reading a row of it
-- shows it as said, not as the engine's.
ALTER TABLE facts DROP CONSTRAINT IF EXISTS facts_level_check;
ALTER TABLE facts ADD CONSTRAINT facts_level_check
    CHECK (level IN ('engine_ran', 'engine_saw', 'worker_said', 'agent_said', 'person_said'));
""",
    ),
    (
        74,
        "a run, an event, a worker's step and a step's gateway usage carry the workflow "
        "instance they belong to (instance_id), and one whose instance a sprint owns has no "
        "task: runs.task_id, worker_steps.task_id and gateway_usage.task_id may be null, and "
        "an event of a run has a task or an instance (ADR-0053, FOR-278)",
        """
-- Each row names the instance it belongs to. A row for a task carries its
-- task's instance, filled in by the writer from the task (a row written
-- before its task's instance started, or before this, has none). A row of a
-- sprint's instance has no task. An engine of the version before writes
-- every row with a task and no instance, as before, and those stay valid.
ALTER TABLE runs ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
ALTER TABLE runs ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE runs ADD CONSTRAINT runs_task_or_instance
    CHECK (task_id IS NOT NULL OR instance_id IS NOT NULL);
CREATE INDEX idx_runs_instance ON runs (instance_id, created_at) WHERE instance_id IS NOT NULL;

ALTER TABLE worker_steps ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
ALTER TABLE worker_steps ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE worker_steps ADD CONSTRAINT worker_steps_task_or_instance
    CHECK (task_id IS NOT NULL OR instance_id IS NOT NULL);

ALTER TABLE gateway_usage ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
ALTER TABLE gateway_usage ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE gateway_usage ADD CONSTRAINT gateway_usage_task_or_instance
    CHECK (task_id IS NOT NULL OR instance_id IS NOT NULL);

-- An event of a task is of one of its runs, as before; an event of a run
-- is of a task or of an instance (a sprint's run has no task).
ALTER TABLE events ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
DO $body$
DECLARE
    found RECORD;
BEGIN
    FOR found IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'events'::regclass AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%(run_id IS NULL) = (task_id IS NULL)%'
    LOOP
        EXECUTE format('ALTER TABLE events DROP CONSTRAINT %I', found.conname);
    END LOOP;
END
$body$;
ALTER TABLE events ADD CONSTRAINT events_task_has_run
    CHECK (task_id IS NULL OR run_id IS NOT NULL);
ALTER TABLE events ADD CONSTRAINT events_run_has_owner
    CHECK (run_id IS NULL OR task_id IS NOT NULL OR instance_id IS NOT NULL);
CREATE INDEX idx_events_instance ON events (instance_id, timestamp) WHERE instance_id IS NOT NULL;

-- A row's instance is its project's, and is its task's when it has a task;
-- a row with no task is of an instance a sprint owns. Exactly that is
-- allowed: a sprint's instance's row has no task, a task's row no other
-- owner's instance.
CREATE FUNCTION rows_belong_to_their_instance() RETURNS trigger LANGUAGE plpgsql AS $body$
DECLARE
    owner RECORD;
BEGIN
    IF NEW.instance_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT owner_kind, owner_id, project_id INTO owner
    FROM workflow_instances WHERE id = NEW.instance_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- the reference refuses it
    END IF;
    IF owner.project_id <> NEW.project_id THEN
        RAISE EXCEPTION 'a % row of project % names instance % of project %',
            TG_TABLE_NAME, NEW.project_id, NEW.instance_id, owner.project_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF owner.owner_kind = 'sprint' AND NEW.task_id IS NOT NULL THEN
        RAISE EXCEPTION 'a % row of task % names instance %, which sprint % owns',
            TG_TABLE_NAME, NEW.task_id, NEW.instance_id, owner.owner_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF owner.owner_kind = 'task' AND NEW.task_id IS DISTINCT FROM owner.owner_id THEN
        RAISE EXCEPTION 'a % row of task % names instance %, which task % owns',
            TG_TABLE_NAME, COALESCE(NEW.task_id, '(none)'), NEW.instance_id, owner.owner_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER runs_belong_to_their_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON runs FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();
CREATE TRIGGER events_belong_to_their_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON events FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();
CREATE TRIGGER worker_steps_belong_to_their_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON worker_steps FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();
CREATE TRIGGER gateway_usage_belongs_to_its_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON gateway_usage FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();
""",
    ),
    (
        75,
        "a sprint runs through a workflow: a sprint may name its workflow "
        "(sprints.named_workflow_id), a sprint's instance keeps its place "
        "(workflow_instances.current_step, step_visit_numbers), and a sprint's instance "
        "ends when the sprint does (ADR-0053 decision 1, FOR-279)",
        """
-- Written when a sprint is made or edited before it is activated; read when
-- its instance pins the definition. An engine of the version before never
-- reads it, and runs every sprint as it did.
ALTER TABLE sprints ADD COLUMN named_workflow_id TEXT;
-- Where a sprint's instance is in its workflow, and the number of each
-- step's latest visit. A task's place stays on the task until it moves here.
ALTER TABLE workflow_instances ADD COLUMN current_step TEXT;
ALTER TABLE workflow_instances ADD COLUMN step_visit_numbers JSON NOT NULL DEFAULT '{}';
-- A sprint's instance ends when the sprint is completed or cancelled, and
-- goes on when it is reopened, whoever wrote the status: an engine of the
-- version before, which completes a sprint in its own code, included.
CREATE FUNCTION sprints_workflow_instance_ended() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    IF NEW.status IN ('completed', 'cancelled') AND OLD.status NOT IN ('completed', 'cancelled') THEN
        UPDATE workflow_instances SET ended_at = clock_timestamp()
        WHERE owner_kind = 'sprint' AND owner_id = NEW.id AND ended_at IS NULL;
    ELSIF NEW.status NOT IN ('completed', 'cancelled') AND OLD.status IN ('completed', 'cancelled') THEN
        UPDATE workflow_instances SET ended_at = NULL
        WHERE owner_kind = 'sprint' AND owner_id = NEW.id;
    END IF;
    RETURN NEW;
END
$body$;
CREATE TRIGGER sprints_workflow_instance_ended AFTER UPDATE OF status ON sprints
    FOR EACH ROW EXECUTE FUNCTION sprints_workflow_instance_ended();
""",
    ),
    (
        76,
        "a step of a sprint's workflow creates tasks: which step of which sprint made each "
        "task, from what, kept for good (task_origins; ADR-0053 decision 5, FOR-280)",
        """
-- One row per task a step created: the instance and its owner (the sprint),
-- the step and its visit, and whether it was made from the step's own
-- declaration (a template) or from the recorded failure of a check. Written
-- with the task, in one transaction. No reference to the task: a creating
-- step's cap counts what it created, and a task deleted since still counts.
-- An engine of the version before creates no task from a step and never
-- reads it.
CREATE TABLE task_origins (
    task_id      TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    instance_id  TEXT NOT NULL REFERENCES workflow_instances(id),
    owner_kind   TEXT NOT NULL CHECK (owner_kind IN ('sprint')),
    owner_id     TEXT NOT NULL,
    step         TEXT NOT NULL,
    visit        INTEGER,
    made_from    TEXT NOT NULL CHECK (made_from IN ('template', 'failure')),
    failed_step  TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX idx_task_origins_instance ON task_origins (instance_id, step);
""",
    ),
    (
        77,
        "a sprint's workflow step may hold and wait for resources: leases and resource_waits "
        "carry instance_id, resource_waits.task_id may be null, and a row belongs to its task "
        "or its sprint's workflow instance (FOR-309)",
        """
-- A resource's lease and wait carry the workflow instance they belong to, as
-- runs, events and worker_steps do (migration 74). A task's row keeps its
-- task_id (and carries its task's instance once started); a sprint's row has
-- no task and carries its sprint's instance. An engine of the version before
-- writes task_id with instance_id NULL, which stays valid.
ALTER TABLE leases ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
CREATE INDEX idx_leases_instance_resources ON leases (instance_id)
    WHERE status = 'active' AND resource_type = 'resource' AND instance_id IS NOT NULL;
CREATE TRIGGER leases_belong_to_their_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON leases FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();

ALTER TABLE resource_waits ADD COLUMN instance_id TEXT REFERENCES workflow_instances(id);
ALTER TABLE resource_waits ALTER COLUMN task_id DROP NOT NULL;
ALTER TABLE resource_waits ADD CONSTRAINT resource_waits_task_or_instance
    CHECK (task_id IS NOT NULL OR instance_id IS NOT NULL);
DROP INDEX idx_resource_waits_open_task;
CREATE UNIQUE INDEX idx_resource_waits_open_task ON resource_waits (task_id, kind)
    WHERE ended_at IS NULL AND task_id IS NOT NULL;
CREATE UNIQUE INDEX idx_resource_waits_open_instance ON resource_waits (instance_id, kind)
    WHERE ended_at IS NULL AND task_id IS NULL;
CREATE TRIGGER resource_waits_belong_to_their_instance BEFORE INSERT OR UPDATE OF instance_id, task_id, project_id
    ON resource_waits FOR EACH ROW EXECUTE FUNCTION rows_belong_to_their_instance();
""",
    ),
    (
        78,
        "notes for whoever works next: a note's text, what it is about, who wrote it, its "
        "state and reasons, and the projects a person kept it for (notes, note_projects, "
        "projects.note_key_seq; ADR-0053 decision 7, FOR-281)",
        """
-- A note (foreman/domain/notes.py). Written by an agent's signal or by a
-- person; the engine writes none. The closed lists are the code's
-- (ABOUT_KINDS, AUTHOR_KINDS, NOTE_STATES). An engine of the version before
-- writes no note and never reads one.
ALTER TABLE projects ADD COLUMN note_key_seq INTEGER NOT NULL DEFAULT 0;
CREATE TABLE notes (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    note_key       TEXT NOT NULL,
    text           TEXT NOT NULL CHECK (char_length(text) BETWEEN 1 AND 500),
    about_kind     TEXT NOT NULL CHECK (about_kind IN ('project', 'worker', 'resource', 'backend')),
    about_id       TEXT,
    author_kind    TEXT NOT NULL CHECK (author_kind IN ('run', 'person')),
    run_id         TEXT,
    role_id        TEXT,
    task_key       TEXT,
    person         TEXT,
    state          TEXT NOT NULL
                   CHECK (state IN ('reported', 'kept', 'discarded', 'reported_wrong', 'ended')),
    finding_id     TEXT REFERENCES findings(id) ON DELETE SET NULL,
    ends_at        TIMESTAMPTZ,
    kept_by        TEXT,
    kept_at        TIMESTAMPTZ,
    wrong_reason   TEXT,
    wrong_run_id   TEXT,
    wrong_role_id  TEXT,
    wrong_at       TIMESTAMPTZ,
    signal_digest  TEXT,
    created_at     TIMESTAMPTZ NOT NULL,
    updated_at     TIMESTAMPTZ NOT NULL,
    CONSTRAINT notes_about_names_one
        CHECK ((about_kind = 'project') = (about_id IS NULL)),
    CONSTRAINT notes_written_by
        CHECK ((author_kind = 'run' AND run_id IS NOT NULL AND role_id IS NOT NULL AND person IS NULL)
            OR (author_kind = 'person' AND person IS NOT NULL AND run_id IS NULL)),
    CONSTRAINT notes_kept_by_a_person
        CHECK (state <> 'kept' OR kept_by IS NOT NULL)
);
CREATE UNIQUE INDEX idx_notes_key ON notes (project_id, note_key);
CREATE UNIQUE INDEX idx_notes_signal ON notes (project_id, signal_digest)
    WHERE signal_digest IS NOT NULL;
CREATE INDEX idx_notes_about ON notes (about_kind, about_id);
CREATE INDEX idx_notes_task ON notes (project_id, task_key) WHERE run_id IS NOT NULL;
-- The other projects a person kept a note about a worker, a resource or a
-- backend for: such a note reaches them only from then.
-- project_id is the note's own project, so that a copy of one project's
-- rows keeps its notes' rows whole; for_project_id is the project it is kept
-- for, by id, with no reference: such a copy carries no other project.
CREATE TABLE note_projects (
    note_id         TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    for_project_id  TEXT NOT NULL,
    kept_by         TEXT NOT NULL,
    kept_at         TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (note_id, for_project_id),
    CHECK (for_project_id <> project_id)
);
CREATE INDEX idx_note_projects_for ON note_projects (for_project_id);
""",
    ),
    (
        79,
        "a person decides notes: keeping for all projects, discarding with a reason, "
        "ending when a finding closes, and a history of decisions (note_decisions; "
        "ADR-0053 decision 7, FOR-282)",
        """
-- Additive only: an engine of the version before keeps working on the migrated
-- database. kept_for_all defaults to FALSE, and discard/end columns default to
-- NULL.
ALTER TABLE notes ADD COLUMN kept_for_all BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE notes ADD COLUMN discard_reason TEXT;
ALTER TABLE notes ADD COLUMN discarded_by TEXT;
ALTER TABLE notes ADD COLUMN discarded_at TIMESTAMPTZ;
ALTER TABLE notes ADD COLUMN ended_at TIMESTAMPTZ;
ALTER TABLE notes ADD COLUMN ended_reason TEXT;
ALTER TABLE notes ADD CONSTRAINT notes_kept_for_all_shared
    CHECK (NOT kept_for_all OR about_kind <> 'project');
CREATE INDEX idx_notes_finding ON notes (finding_id) WHERE finding_id IS NOT NULL;
CREATE INDEX idx_notes_kept_for_all ON notes (about_kind, about_id) WHERE kept_for_all = TRUE;

-- Every decision on a note, in order, with who made it and when. Kept for good
-- (not pruned with events) while the note exists.
CREATE TABLE note_decisions (
    id          TEXT PRIMARY KEY,
    seq         BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    note_id     TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL
                CHECK (kind IN ('kept', 'discarded', 'fixed', 'reported_wrong', 'ended')),
    actor       TEXT NOT NULL,
    via         TEXT,
    reason      TEXT,
    detail_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    at          TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_note_decisions_note ON note_decisions (note_id, seq);
CREATE INDEX idx_note_decisions_project ON note_decisions (project_id);

-- Backfill history for notes kept or reported wrong before this migration.
INSERT INTO note_decisions (id, note_id, project_id, kind, actor, detail_json, at)
SELECT
    'ndec-backfill-kept-' || n.id,
    n.id,
    n.project_id,
    'kept',
    n.kept_by,
    jsonb_build_object('written_kept', n.author_kind = 'person'),
    n.kept_at
FROM notes n
WHERE n.kept_by IS NOT NULL AND n.kept_at IS NOT NULL
ORDER BY n.kept_at, n.id;

INSERT INTO note_decisions (id, note_id, project_id, kind, actor, via, reason, detail_json, at)
SELECT
    'ndec-backfill-wrong-' || n.id,
    n.id,
    n.project_id,
    'reported_wrong',
    'agent:' || COALESCE(n.wrong_role_id, 'unknown'),
    'signal',
    n.wrong_reason,
    jsonb_build_object('run_id', n.wrong_run_id, 'role_id', n.wrong_role_id),
    n.wrong_at
FROM notes n
WHERE n.wrong_at IS NOT NULL
ORDER BY n.wrong_at, n.id;
""",
    ),
    (
        80,
        "index step.given facts by run and seq so reading which steps a note was given to "
        "scans only step hand-overs (ADR-0053 decision 7, FOR-283)",
        """
-- Additive index only: an engine of the version before keeps working unchanged.
CREATE INDEX idx_facts_step_given ON facts (run_id, seq DESC) WHERE name = 'step.given';
""",
    ),
    (
        81,
        "a corrected merge record is kept beside the one that replaces it: "
        "task_merges.superseded_by (docs/adr/ADR-0060-a-merge-record-is-corrected-by-its-own-act.md, FOR-287)",
        """
-- The event (human.merge_corrected) whose row replaces this one; NULL for a
-- merge that stands. Additive only: an engine of the version before writes
-- rows without it, which stand, and reads the replaced ones as merges too.
ALTER TABLE task_merges ADD COLUMN superseded_by TEXT;
""",
    ),
    (
        82,
        "a resource says which task or person made it, how to remove it, and who last changed "
        "its record (ADR-0051 decision 9, FOR-366)",
        """
-- Columns only: an engine of the version before writes rows without them. A row
-- with no made_by and no task says its maker is not known. The task is kept by
-- id, key and project with no reference, so a deleted task leaves the record whole.
ALTER TABLE resources ADD COLUMN made_by TEXT NOT NULL DEFAULT '';
ALTER TABLE resources ADD COLUMN made_by_task_id TEXT;
ALTER TABLE resources ADD COLUMN made_by_task_key TEXT;
ALTER TABLE resources ADD COLUMN made_by_project_id TEXT;
ALTER TABLE resources ADD COLUMN remove_how TEXT NOT NULL DEFAULT '';
ALTER TABLE resources ADD COLUMN changed_by TEXT NOT NULL DEFAULT '';
ALTER TABLE resources ADD COLUMN changed_at TIMESTAMPTZ;
""",
    ),
    (
        83,
        "a resource an agent reported it made, who confirmed it, and the reports recorded "
        "(ADR agents-report-resources, FOR-367)",
        """
-- Additive only: a row an engine of the version before writes was recorded by
-- a person, with reported_by empty, and waits for nobody.
ALTER TABLE resources ADD COLUMN reported_by TEXT NOT NULL DEFAULT '';
ALTER TABLE resources ADD COLUMN confirmed_by TEXT NOT NULL DEFAULT '';
ALTER TABLE resources ADD COLUMN confirmed_at TIMESTAMPTZ;

-- Each report recorded, by its digest: the same one again changes nothing,
-- also once a person corrected the resource or removed it.
CREATE TABLE agent_resource_reports (
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    digest         TEXT NOT NULL,
    task_key       TEXT NOT NULL,
    resource_name  TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (project_id, digest)
);
CREATE INDEX idx_agent_resource_reports_task ON agent_resource_reports (project_id, task_key);
""",
    ),
    (
        84,
        "a merge record says when it was recorded: task_merges.recorded_at, which retention keeps, "
        "so whether a merge was recorded since a reopening never depends on its event (FOR-370)",
        """
-- Additive only. NULL where nothing says (a correction an engine of the version
-- before writes, a store moved from SQLite): readers then ask the row's event,
-- else its merged_at.
ALTER TABLE task_merges ADD COLUMN recorded_at TIMESTAMPTZ;

-- What is on record already. An event says it itself. Where retention has
-- pruned the event: a correction's fact, by the record it replaced; for a merge
-- a person recorded, its run's record, or else the task's last close by hand (a
-- merge is recorded with that close or after it, and a merged task is not
-- reopened). Any other merge was recorded when it was made.
UPDATE task_merges m SET recorded_at = COALESCE(
    (SELECT CASE WHEN e.event_type = 'engine.merge'
                 THEN COALESCE((e.payload_json->>'recorded_at')::timestamptz, e.timestamp)
                 ELSE e.timestamp END
     FROM events e WHERE e.id = m.event_id),
    (SELECT f.at FROM task_merges r
     JOIN tasks t ON t.project_id = r.project_id AND t.task_key = r.task_key
     JOIN facts f ON f.owner_kind = 'task' AND f.owner_id = t.id AND f.name = 'merge.corrected'
                 AND f.value_json->'earlier'->>'event_id' = r.event_id
     WHERE r.superseded_by = m.event_id
     ORDER BY f.seq DESC LIMIT 1),
    (SELECT COALESCE(
                (SELECT (run.record_json->'fields'->>'recorded_at')::timestamptz
                 FROM runs run WHERE run.id = f.run_id),
                (SELECT max(tr.at) FROM transitions tr
                 WHERE tr.owner_kind = 'task' AND tr.owner_id = t.id
                   AND tr.made_by = 'override' AND tr.outcome = 'complete'))
     FROM tasks t
     JOIN facts f ON f.owner_kind = 'task' AND f.owner_id = t.id AND f.name = 'merge.landed'
                 AND f.level = 'person_said' AND f.value_json->>'sha' = m.sha
     WHERE t.project_id = m.project_id AND t.task_key = m.task_key
     ORDER BY f.seq DESC LIMIT 1),
    m.merged_at
);

CREATE OR REPLACE FUNCTION events_record_merge() RETURNS trigger LANGUAGE plpgsql AS $body$
BEGIN
    IF NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL THEN
        INSERT INTO task_merges
            (event_id, project_id, task_key, merged_at, sha, target_before, recorded_at)
        SELECT NEW.id, t.project_id, t.task_key, NEW.timestamp,
               NEW.payload_json->>'sha', NEW.payload_json->>'target_before',
               COALESCE((NEW.payload_json->>'recorded_at')::timestamptz, NEW.timestamp)
        FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
          AND NOT EXISTS (SELECT 1 FROM task_merges m WHERE m.event_id = NEW.id);

        INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
        SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
        FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
          AND NOT EXISTS (SELECT 1 FROM review_collections c
                          WHERE c.project_id = t.project_id AND c.task_key = t.task_key)
          AND NOT EXISTS (SELECT 1 FROM task_merges m
                          WHERE m.project_id = t.project_id AND m.task_key = t.task_key
                            AND m.event_id <> NEW.id);
    END IF;
    RETURN NULL;
END
$body$;
""",
    ),
    (
        85,
        "why a task waits may be new_code: the engine starts nothing more until the running "
        "tasks end and it restarts onto newer code (task_start_waits.reason, FOR-372)",
        """
ALTER TABLE task_start_waits DROP CONSTRAINT task_start_waits_reason_check;
ALTER TABLE task_start_waits ADD CONSTRAINT task_start_waits_reason_check
    CHECK (reason IN ('places_taken', 'depends_on', 'overlaps', 'alone', 'queue_held', 'new_code'));
""",
    ),
    (
        86,
        "a move names the records of the ledger its outcome was read from: "
        "transitions.rested_on_json (ADR-0053 decision 2, FOR-301)",
        """
-- A list of {"kind": "fact" or "move", "id": ...}; an empty one is a move whose
-- outcome was read from no record. NULL on every move written before, and on
-- one an engine of the version before writes: which records it rested on is not
-- known, and is not filled in. Additive only.
ALTER TABLE transitions ADD COLUMN rested_on_json JSONB;
""",
    ),
    (
        87,
        "a finding may be one the engine established itself: findings.source is engine "
        "(ADR a-pass-after-a-failure-is-marked, FOR-396)",
        """
-- An engine of the version before writes no such row, and shows one as it is.
ALTER TABLE findings DROP CONSTRAINT findings_source_check;
ALTER TABLE findings ADD CONSTRAINT findings_source_check
    CHECK (source IN ('agent', 'review', 'person', 'engine'));
""",
    ),
    (
        88,
        "a person puts the manager in charge of a project: mandates, what the manager decided "
        "under them, and what its turns cost; proposals.mandate_id and waits_json "
        "(ADR manager-in-charge, FOR-419)",
        """
-- Additive only: an engine of the version before reads and writes none of it.
CREATE TABLE mandates (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    goal            TEXT NOT NULL CHECK (goal <> ''),
    -- The sprints it covers, as the person named them: a list of ids.
    sprint_ids_json JSONB NOT NULL,
    -- NULL: until the work of those sprints is finished.
    until_at        TIMESTAMPTZ,
    daily_limit_usd DOUBLE PRECISION NOT NULL CHECK (daily_limit_usd > 0),
    given_by        TEXT NOT NULL,
    given_at        TIMESTAMPTZ NOT NULL,
    changed_by      TEXT,
    changed_at      TIMESTAMPTZ,
    ended_at        TIMESTAMPTZ,
    ended_by        TEXT,
    ended_kind      TEXT CHECK (ended_kind IN ('person', 'time', 'work_finished', 'right_lost')),
    ended_why       TEXT,
    -- The day and the limit a person was last told of.
    told_limit      TEXT,
    CHECK ((ended_at IS NULL) = (ended_kind IS NULL))
);
CREATE UNIQUE INDEX mandates_one_running ON mandates (project_id) WHERE ended_at IS NULL;
CREATE INDEX mandates_project ON mandates (project_id, given_at);

-- One row per operation the manager decided itself, kept for good.
CREATE TABLE mandate_decisions (
    id              TEXT PRIMARY KEY,
    seq             BIGINT GENERATED ALWAYS AS IDENTITY,
    mandate_id      TEXT NOT NULL REFERENCES mandates(id) ON DELETE CASCADE,
    project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    proposal_id     TEXT NOT NULL,
    position        INTEGER NOT NULL,
    kind            TEXT NOT NULL,
    task_ids        TEXT[] NOT NULL DEFAULT '{}',
    sprint_id       TEXT,
    step            TEXT,
    subject         TEXT,
    what            TEXT NOT NULL,
    why             TEXT NOT NULL,
    on_behalf_of    TEXT NOT NULL,
    at              TIMESTAMPTZ NOT NULL,
    UNIQUE (proposal_id, position)
);
CREATE INDEX mandate_decisions_mandate ON mandate_decisions (mandate_id, seq);
CREATE INDEX mandate_decisions_project ON mandate_decisions (project_id, seq);
CREATE INDEX mandate_decisions_tasks ON mandate_decisions USING gin (task_ids);

-- What each turn of the manager cost. Of its own, because clearing the
-- conversation deletes its turns and not what they cost.
CREATE TABLE manager_turn_costs (
    id                TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    turn_id           TEXT,
    session_id        TEXT,
    cost_usd          DOUBLE PRECISION NOT NULL CHECK (cost_usd >= 0),
    -- The program's own total for the conversation, which the next turn's is counted from.
    session_total_usd DOUBLE PRECISION,
    at                TIMESTAMPTZ NOT NULL
);
CREATE INDEX manager_turn_costs_project ON manager_turn_costs (project_id, at);
CREATE INDEX manager_turn_costs_session ON manager_turn_costs (session_id, at);

-- The mandate it was applied under, and which operation made it wait for a person.
ALTER TABLE proposals ADD COLUMN mandate_id TEXT;
ALTER TABLE proposals ADD COLUMN waits_json JSONB;
""",
    ),
    (
        89,
        "what CI said of each commit the remote's default branch was seen at, how reading it goes, "
        "and how many requests a forge was sent (ADR ci-on-the-default-branch, FOR-382)",
        """
-- Additive only: an engine of the version before reads and writes none of it.
CREATE TABLE ci_commits (
    seq           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    commit_sha    TEXT NOT NULL,
    branch        TEXT NOT NULL,
    -- The repository at the forge: its host, owner and name, and never a login.
    source        TEXT NOT NULL,
    previous_sha  TEXT,
    seen_at       TIMESTAMPTZ NOT NULL,
    state         TEXT NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'passed', 'failed', 'none')),
    -- Why there is no result, where there is none.
    detail        TEXT NOT NULL DEFAULT '',
    -- The jobs that failed: a list of {"name", "url"}. A name is text from outside.
    jobs_json     JSONB NOT NULL DEFAULT '[]',
    task_ids      TEXT[] NOT NULL DEFAULT '{}',
    settled_at    TIMESTAMPTZ,
    -- When CI passed again after it failed here, and on which commit.
    green_at      TIMESTAMPTZ,
    green_sha     TEXT,
    aside_at      TIMESTAMPTZ,
    aside_by      TEXT,
    aside_reason  TEXT,
    told_at       TIMESTAMPTZ,
    UNIQUE (project_id, commit_sha),
    CHECK ((state = 'waiting') = (settled_at IS NULL))
);
CREATE INDEX ci_commits_project ON ci_commits (project_id, seq);
CREATE INDEX ci_commits_open ON ci_commits (project_id) WHERE state = 'failed' AND green_at IS NULL AND aside_at IS NULL;

CREATE TABLE ci_readings (
    project_id    TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    source        TEXT NOT NULL,
    -- The name of the variable the token is read from, and never the token.
    token_env     TEXT NOT NULL DEFAULT '',
    read_at       TIMESTAMPTZ,
    next_at       TIMESTAMPTZ,
    failing_since TIMESTAMPTZ,
    failures      INTEGER NOT NULL DEFAULT 0,
    problem       TEXT NOT NULL DEFAULT '',
    told_at       TIMESTAMPTZ
);

-- The requests of the last hour, over every project: a forge counts them by
-- the server's address, or by the token, whichever project asks.
CREATE TABLE forge_allowances (
    name          TEXT PRIMARY KEY,
    -- No request before this moment, by the forge's own word.
    closed_until  TIMESTAMPTZ
);
CREATE TABLE forge_requests (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    allowance     TEXT NOT NULL REFERENCES forge_allowances(name) ON DELETE CASCADE,
    asked_at      TIMESTAMPTZ NOT NULL
);
CREATE INDEX forge_requests_allowance ON forge_requests (allowance, asked_at);
""",
    ),
]
