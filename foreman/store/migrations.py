"""Ordered schema migrations for the Foreman SQLite store.

Each entry is a tuple of (version, description, sql).  Versions must be
consecutive integers starting at 1.  The migration runner in
``ForemanStore.migrate()`` applies any version whose id is not yet recorded in
the ``schema_migrations`` table.

Rules for adding a migration:
- Append to the end of MIGRATIONS.  Never reorder or remove existing entries.
- Separate statements with semicolons.  The runner splits the script into
  statements and applies every statement of one migration plus its ledger row
  inside a single ``BEGIN IMMEDIATE`` transaction, so a failing migration
  leaves the database exactly as it was.
- Prefer ``ALTER TABLE ... ADD COLUMN`` for additive schema changes.
- Never mutate data inside a migration unless the change is idempotent and safe
  to replay on a live database.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

# Each tuple: (version: int, description: str, sql: str)
MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "baseline schema — projects, sprints, tasks, runs, events",
        """
        CREATE TABLE IF NOT EXISTS projects (
            id              TEXT PRIMARY KEY,
            name            TEXT NOT NULL,
            repo_path       TEXT NOT NULL,
            spec_path       TEXT,
            methodology     TEXT NOT NULL DEFAULT 'development',
            workflow_id     TEXT NOT NULL,
            default_branch  TEXT NOT NULL DEFAULT 'main',
            settings_json   TEXT NOT NULL DEFAULT '{}',
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sprints (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id),
            title           TEXT NOT NULL,
            goal            TEXT,
            status          TEXT NOT NULL DEFAULT 'planned',
            order_index     INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT NOT NULL,
            started_at      TEXT,
            completed_at    TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_sprints_active_project
        ON sprints(project_id) WHERE status = 'active';

        CREATE TABLE IF NOT EXISTS tasks (
            id                      TEXT PRIMARY KEY,
            sprint_id               TEXT NOT NULL REFERENCES sprints(id),
            project_id              TEXT NOT NULL REFERENCES projects(id),
            title                   TEXT NOT NULL,
            description             TEXT,
            status                  TEXT NOT NULL DEFAULT 'todo',
            task_type               TEXT NOT NULL DEFAULT 'feature',
            priority                INTEGER NOT NULL DEFAULT 0,
            order_index             INTEGER NOT NULL DEFAULT 0,
            branch_name             TEXT,
            assigned_role           TEXT,
            acceptance_criteria     TEXT,
            blocked_reason          TEXT,
            created_by              TEXT NOT NULL DEFAULT 'human',
            depends_on_task_ids     TEXT NOT NULL DEFAULT '[]',
            workflow_current_step   TEXT,
            workflow_carried_output TEXT,
            step_visit_counts       TEXT NOT NULL DEFAULT '{}',
            created_at              TEXT NOT NULL,
            started_at              TEXT,
            completed_at            TEXT
        );

        CREATE TABLE IF NOT EXISTS runs (
            id              TEXT PRIMARY KEY,
            task_id         TEXT NOT NULL REFERENCES tasks(id),
            project_id      TEXT NOT NULL REFERENCES projects(id),
            role_id         TEXT NOT NULL,
            workflow_step   TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending',
            outcome         TEXT,
            outcome_detail  TEXT,
            agent_backend   TEXT NOT NULL,
            model           TEXT,
            session_id      TEXT,
            branch_name     TEXT,
            prompt_text     TEXT,
            cost_usd        REAL DEFAULT 0.0,
            token_count     INTEGER DEFAULT 0,
            duration_ms     INTEGER,
            retry_count     INTEGER DEFAULT 0,
            started_at      TEXT,
            completed_at    TEXT,
            created_at      TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS events (
            id              TEXT PRIMARY KEY,
            run_id          TEXT NOT NULL REFERENCES runs(id),
            task_id         TEXT NOT NULL,
            project_id      TEXT NOT NULL,
            event_type      TEXT NOT NULL,
            role_id         TEXT,
            timestamp       TEXT NOT NULL,
            payload_json    TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id);
        CREATE INDEX IF NOT EXISTS idx_tasks_sprint ON tasks(sprint_id);
        CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, timestamp);
        """,
    ),
    (
        2,
        "add idx_runs_project_completed for efficient run retention queries",
        """
        CREATE INDEX IF NOT EXISTS idx_runs_project_completed
        ON runs(project_id, completed_at);
        """,
    ),
    (
        3,
        "add autonomy_level to projects",
        """
        ALTER TABLE projects ADD COLUMN autonomy_level TEXT NOT NULL DEFAULT 'supervised';
        """,
    ),
    (
        4,
        "add decision_gates table for supervised-mode conflict notifications",
        """
        CREATE TABLE IF NOT EXISTS decision_gates (
            id                   TEXT PRIMARY KEY,
            project_id           TEXT NOT NULL REFERENCES projects(id),
            sprint_id            TEXT NOT NULL REFERENCES sprints(id),
            raised_at            TEXT NOT NULL,
            conflict_description TEXT NOT NULL,
            suggested_order      TEXT NOT NULL DEFAULT '[]',
            suggested_reason     TEXT NOT NULL DEFAULT '',
            status               TEXT NOT NULL DEFAULT 'pending',
            resolved_at          TEXT,
            resolved_by          TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_decision_gates_project
        ON decision_gates(project_id, status);
        """,
    ),
    (
        5,
        "add completion_evidence_json to tasks for structured completion verdicts",
        """
        ALTER TABLE tasks ADD COLUMN completion_evidence_json TEXT NOT NULL DEFAULT '';
        """,
    ),
    (
        6,
        "add leases table for first-class resource locking",
        """
        CREATE TABLE IF NOT EXISTS leases (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL,
            resource_type   TEXT NOT NULL,
            resource_id     TEXT NOT NULL,
            holder_id       TEXT NOT NULL,
            lease_token     TEXT NOT NULL,
            fencing_token   INTEGER NOT NULL DEFAULT 1,
            status          TEXT NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'released', 'expired')),
            acquired_at     TEXT NOT NULL,
            heartbeat_at    TEXT NOT NULL,
            expires_at      TEXT NOT NULL,
            released_at     TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_leases_project_resource
        ON leases(project_id, resource_type, resource_id)
        WHERE status = 'active';

        CREATE INDEX IF NOT EXISTS idx_leases_holder
        ON leases(holder_id)
        WHERE status = 'active';

        CREATE INDEX IF NOT EXISTS idx_leases_expires
        ON leases(expires_at)
        WHERE status = 'active';
        """,
    ),
    (
        7,
        "add human_gate_decisions table for durable human approval records",
        """
        CREATE TABLE IF NOT EXISTS human_gate_decisions (
            id              TEXT PRIMARY KEY,
            task_id         TEXT NOT NULL REFERENCES tasks(id),
            project_id      TEXT NOT NULL REFERENCES projects(id),
            workflow_step   TEXT NOT NULL,
            decision        TEXT NOT NULL CHECK (decision IN ('approve', 'deny', 'steer')),
            note            TEXT,
            decided_by      TEXT NOT NULL DEFAULT 'human',
            decided_at      TEXT NOT NULL,
            run_id          TEXT REFERENCES runs(id)
        );

        CREATE INDEX IF NOT EXISTS idx_human_gate_decisions_task
        ON human_gate_decisions(task_id, workflow_step);
        """,
    ),
    (
        8,
        "add failure_type to runs for classified failure diagnosis",
        """
        ALTER TABLE runs ADD COLUMN failure_type TEXT;
        """,
    ),
    (
        9,
        "add unique partial index enforcing one active lease per resource",
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_leases_active_resource_unique
        ON leases(project_id, resource_type, resource_id)
        WHERE status = 'active';
        """,
    ),
    (
        10,
        "add merge_waivers table for human override of proof gate",
        """
        CREATE TABLE IF NOT EXISTS merge_waivers (
            id              TEXT PRIMARY KEY,
            task_id         TEXT NOT NULL,
            project_id      TEXT NOT NULL,
            waiver_type     TEXT NOT NULL,
            reason          TEXT NOT NULL,
            approved_by     TEXT NOT NULL,
            approved_at     TEXT NOT NULL,
            branch_name     TEXT NOT NULL,
            head_sha        TEXT NOT NULL,
            base_sha        TEXT NOT NULL,
            expires_at      TEXT,
            revoked_at      TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_merge_waivers_task
        ON merge_waivers(task_id);
        """,
    ),
    (
        11,
        "add meta_sessions and meta_turns for durable meta-agent chat",
        """
        CREATE TABLE IF NOT EXISTS meta_sessions (
            project_id   TEXT PRIMARY KEY REFERENCES projects(id),
            session_id   TEXT,
            updated_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS meta_turns (
            id             TEXT PRIMARY KEY,
            project_id     TEXT NOT NULL REFERENCES projects(id),
            role           TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
            text           TEXT NOT NULL,
            tool_uses_json TEXT NOT NULL DEFAULT '[]',
            origin         TEXT NOT NULL DEFAULT 'chat',
            created_at     TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_meta_turns_project
        ON meta_turns(project_id, created_at);
        """,
    ),
    (
        12,
        "add per-task executor overrides and architect complexity",
        """
        ALTER TABLE tasks ADD COLUMN executor_overrides_json TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE tasks ADD COLUMN complexity TEXT;
        """,
    ),
    (
        13,
        "add Jira-style task keys (per-project prefix + task key)",
        """
        ALTER TABLE projects ADD COLUMN task_key_prefix TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN task_key TEXT NOT NULL DEFAULT '';

        CREATE INDEX IF NOT EXISTS idx_tasks_task_key
        ON tasks(project_id, task_key);
        """,
    ),
    (
        14,
        "store safety: cascading gate tables, events(task_id) index, task-key sequence",
        """
        -- human_gate_decisions: rebuild with ON DELETE rules so pruning runs
        -- keeps the decision (run_id -> NULL) and deleting a task or project
        -- removes its decisions instead of failing the foreign-key check.
        CREATE TABLE human_gate_decisions_v14 (
            id              TEXT PRIMARY KEY,
            task_id         TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            workflow_step   TEXT NOT NULL,
            decision        TEXT NOT NULL CHECK (decision IN ('approve', 'deny', 'steer')),
            note            TEXT,
            decided_by      TEXT NOT NULL DEFAULT 'human',
            decided_at      TEXT NOT NULL,
            run_id          TEXT REFERENCES runs(id) ON DELETE SET NULL
        );
        INSERT INTO human_gate_decisions_v14 (
            id, task_id, project_id, workflow_step, decision, note, decided_by,
            decided_at, run_id
        )
        SELECT id, task_id, project_id, workflow_step, decision, note, decided_by,
               decided_at, run_id
        FROM human_gate_decisions;
        DROP TABLE human_gate_decisions;
        ALTER TABLE human_gate_decisions_v14 RENAME TO human_gate_decisions;
        CREATE INDEX IF NOT EXISTS idx_human_gate_decisions_task
        ON human_gate_decisions(task_id, workflow_step);

        -- decision_gates: rebuild so deleting a sprint or project cascades.
        CREATE TABLE decision_gates_v14 (
            id                   TEXT PRIMARY KEY,
            project_id           TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            sprint_id            TEXT NOT NULL REFERENCES sprints(id) ON DELETE CASCADE,
            raised_at            TEXT NOT NULL,
            conflict_description TEXT NOT NULL,
            suggested_order      TEXT NOT NULL DEFAULT '[]',
            suggested_reason     TEXT NOT NULL DEFAULT '',
            status               TEXT NOT NULL DEFAULT 'pending',
            resolved_at          TEXT,
            resolved_by          TEXT
        );
        INSERT INTO decision_gates_v14 (
            id, project_id, sprint_id, raised_at, conflict_description,
            suggested_order, suggested_reason, status, resolved_at, resolved_by
        )
        SELECT id, project_id, sprint_id, raised_at, conflict_description,
               suggested_order, suggested_reason, status, resolved_at, resolved_by
        FROM decision_gates;
        DROP TABLE decision_gates;
        ALTER TABLE decision_gates_v14 RENAME TO decision_gates;
        CREATE INDEX IF NOT EXISTS idx_decision_gates_project
        ON decision_gates(project_id, status);

        -- The sprint activity query joins events to tasks by task_id.
        CREATE INDEX IF NOT EXISTS idx_events_task
        ON events(task_id, timestamp);

        -- Per-project task-key sequence, bumped inside the task INSERT
        -- transaction so concurrent writers can never mint the same key.
        ALTER TABLE projects ADD COLUMN task_key_seq INTEGER NOT NULL DEFAULT 0;

        -- Blank out duplicate keys minted by the old scan-based allocator
        -- (keep the earliest row); the store backfills blanks from the sequence.
        UPDATE tasks SET task_key = ''
        WHERE task_key <> ''
          AND rowid NOT IN (
              SELECT MIN(rowid) FROM tasks GROUP BY project_id, task_key
          );

        UPDATE projects SET task_key_seq = COALESCE((
            SELECT MAX(CAST(substr(t.task_key, instr(t.task_key, '-') + 1) AS INTEGER))
            FROM tasks t
            WHERE t.project_id = projects.id
              AND t.task_key <> ''
              AND instr(t.task_key, '-') > 0
        ), 0);

        CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_task_key_unique
        ON tasks(project_id, task_key) WHERE task_key <> '';
        """,
    ),
    (
        15,
        "add engine_commands: the durable control channel to a resident engine",
        """
        -- Signals are the only way to talk to a `foreman serve` process, and a
        -- signal cannot say "run this task" or survive the engine being down.
        -- This table is that channel: a caller inserts a row, the resident
        -- engine picks it up on its next poll, and the row records what the
        -- engine did with it.
        CREATE TABLE IF NOT EXISTS engine_commands (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            command         TEXT NOT NULL
                            CHECK (command IN ('pause', 'resume', 'run_task',
                                               'stop_task', 'shutdown')),
            task_id         TEXT REFERENCES tasks(id) ON DELETE CASCADE,
            requested_by    TEXT NOT NULL,
            requested_at    TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'acknowledged',
                                              'completed', 'rejected')),
            acknowledged_at TEXT,
            completed_at    TEXT,
            result_detail   TEXT
        );

        -- The engine's hot query is "oldest pending command for this project";
        -- the CLI and dashboard read the same three columns to show history.
        CREATE INDEX IF NOT EXISTS idx_engine_commands_project_status
        ON engine_commands(project_id, status, requested_at);
        """,
    ),
    (
        16,
        "add tasks.worktree_path: the Foreman-owned checkout a task runs in",
        """
        -- Every task now runs in its own git worktree instead of the
        -- operator's checkout. The path is persisted so the CLI, the
        -- dashboard, and a restarted engine can find the tree a paused task
        -- was working in without recomputing the layout. Nullable: tasks that
        -- never reached a develop step have no worktree, and a project whose
        -- worktree root moves gets a new path on the next visit.
        ALTER TABLE tasks ADD COLUMN worktree_path TEXT;
        """,
    ),
    (
        17,
        "add api_tokens and task source columns: work arriving from other systems",
        """
        -- Intake tokens are the credential another system presents to hand
        -- Foreman work (MANUAL Intake API). Only the SHA-256 of the secret is
        -- stored: the secret itself is shown once at creation and is not
        -- recoverable from this table, so a stolen database yields no usable
        -- credential. `scopes_json` is a JSON array; `intake` is the only
        -- scope today, and the column exists so later scopes do not need a
        -- table rebuild.
        CREATE TABLE IF NOT EXISTS api_tokens (
            id           TEXT PRIMARY KEY,
            project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            name         TEXT NOT NULL,
            token_hash   TEXT NOT NULL,
            scopes_json  TEXT NOT NULL DEFAULT '["intake"]',
            created_by   TEXT NOT NULL DEFAULT 'human',
            created_at   TEXT NOT NULL,
            last_used_at TEXT,
            revoked_at   TEXT
        );

        -- Authentication looks a token up by hash on every intake request, and
        -- two tokens must never share one hash.
        CREATE UNIQUE INDEX IF NOT EXISTS idx_api_tokens_hash
        ON api_tokens(token_hash);

        -- `foreman token list` and the project view read a project's tokens
        -- newest first.
        CREATE INDEX IF NOT EXISTS idx_api_tokens_project
        ON api_tokens(project_id, created_at);

        -- Where a task came from, when it did not come from a person: the
        -- calling system, its own identifier for the work, a link back to it,
        -- and who reported it there. All nullable -- tasks created through the
        -- CLI or the dashboard have no external source.
        ALTER TABLE tasks ADD COLUMN source_system TEXT;
        ALTER TABLE tasks ADD COLUMN source_ref TEXT;
        ALTER TABLE tasks ADD COLUMN source_url TEXT;
        ALTER TABLE tasks ADD COLUMN reporter TEXT;

        -- Intake is idempotent on (project, system, external ref); this index
        -- is the lookup that decides create-vs-return on every call.
        CREATE INDEX IF NOT EXISTS idx_tasks_source
        ON tasks(project_id, source_system, source_ref);
        """,
    ),
    (
        18,
        "add notification destinations and deliveries: telling people what happened",
        """
        -- Where a project wants to be told. `webhook` is the only kind today
        -- because it is the only one that needs no credential beyond a URL;
        -- `kind` exists so a later transport (chat, email) is a row rather
        -- than a table. `config_json` carries the per-kind detail (extra
        -- headers, the environment variable holding a signing secret) so a
        -- new transport's options do not require a migration.
        CREATE TABLE IF NOT EXISTS notification_destinations (
            id          TEXT PRIMARY KEY,
            project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            name        TEXT NOT NULL,
            kind        TEXT NOT NULL DEFAULT 'webhook',
            target      TEXT NOT NULL,
            config_json TEXT NOT NULL DEFAULT '{}',
            enabled     INTEGER NOT NULL DEFAULT 1,
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );

        -- A destination's name is how a person refers to it on the CLI, so it
        -- has to be unique inside the project.
        CREATE UNIQUE INDEX IF NOT EXISTS idx_notification_destinations_name
        ON notification_destinations(project_id, name);

        -- One row per (destination, notifiable event). The row is the record:
        -- it survives the process that tried to send it, so a destination that
        -- was down is retried by whoever runs next rather than forgotten, and
        -- a destination that stayed down leaves `failed` behind with the error
        -- instead of silence.
        CREATE TABLE IF NOT EXISTS notification_deliveries (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            destination_id  TEXT NOT NULL REFERENCES notification_destinations(id)
                            ON DELETE CASCADE,
            task_id         TEXT,
            event_id        TEXT,
            kind            TEXT NOT NULL,
            payload_json    TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'delivered', 'failed')),
            attempts        INTEGER NOT NULL DEFAULT 0,
            max_attempts    INTEGER NOT NULL DEFAULT 5,
            next_attempt_at TEXT NOT NULL,
            last_error      TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            delivered_at    TEXT
        );

        -- The delivery worker's only hot query: what is due for this project.
        CREATE INDEX IF NOT EXISTS idx_notification_deliveries_due
        ON notification_deliveries(project_id, status, next_attempt_at);

        -- The engine may emit the same attention turn to the same destination
        -- twice (a retried pass, two orchestrators racing); the acceptance
        -- criterion is one delivery per turn, so the database enforces it.
        CREATE UNIQUE INDEX IF NOT EXISTS idx_notification_deliveries_event
        ON notification_deliveries(destination_id, event_id)
        WHERE event_id IS NOT NULL;
        """,
    ),
    (
        19,
        "add the token split to runs: input, output, cache read, cache creation",
        """
        -- `token_count` stays what it always was (fresh input plus output).
        -- A long agent session mostly re-reads cached context, which the
        -- single number hid entirely; the four parts are stored as reported.
        ALTER TABLE runs ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE runs ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE runs ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE runs ADD COLUMN cache_creation_tokens INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        20,
        "refuse statuses and types the engine does not know",
        """
        -- The older tables were created without CHECK constraints, and SQLite
        -- cannot add one to an existing table without rebuilding it. Triggers
        -- give the same guarantee without touching the rows: a status, task
        -- type, complexity or autonomy level outside the vocabulary in
        -- foreman/models.py is refused whoever writes it. Rows that already
        -- hold such a value stay readable; they cannot be written back
        -- unchanged in that column.
        CREATE TRIGGER IF NOT EXISTS tasks_status_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.status NOT IN ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_status_update_guard
        BEFORE UPDATE OF status ON tasks
        WHEN NEW.status NOT IN ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_task_type_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.task_type NOT IN ('feature', 'fix', 'refactor', 'docs', 'spike', 'chore')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.task_type');
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_task_type_update_guard
        BEFORE UPDATE OF task_type ON tasks
        WHEN NEW.task_type NOT IN ('feature', 'fix', 'refactor', 'docs', 'spike', 'chore')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.task_type');
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_complexity_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.complexity IS NOT NULL AND NEW.complexity NOT IN ('small', 'medium', 'large')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.complexity');
        END;

        CREATE TRIGGER IF NOT EXISTS tasks_complexity_update_guard
        BEFORE UPDATE OF complexity ON tasks
        WHEN NEW.complexity IS NOT NULL AND NEW.complexity NOT IN ('small', 'medium', 'large')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.complexity');
        END;

        CREATE TRIGGER IF NOT EXISTS sprints_status_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.status NOT IN ('planned', 'active', 'completed', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.status');
        END;

        CREATE TRIGGER IF NOT EXISTS sprints_status_update_guard
        BEFORE UPDATE OF status ON sprints
        WHEN NEW.status NOT IN ('planned', 'active', 'completed', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.status');
        END;

        CREATE TRIGGER IF NOT EXISTS runs_status_insert_guard
        BEFORE INSERT ON runs
        WHEN NEW.status NOT IN ('pending', 'running', 'completed', 'failed', 'killed', 'timeout')
        BEGIN
            SELECT RAISE(ABORT, 'invalid runs.status');
        END;

        CREATE TRIGGER IF NOT EXISTS runs_status_update_guard
        BEFORE UPDATE OF status ON runs
        WHEN NEW.status NOT IN ('pending', 'running', 'completed', 'failed', 'killed', 'timeout')
        BEGIN
            SELECT RAISE(ABORT, 'invalid runs.status');
        END;

        CREATE TRIGGER IF NOT EXISTS projects_autonomy_level_insert_guard
        BEFORE INSERT ON projects
        WHEN NEW.autonomy_level NOT IN ('directed', 'supervised', 'autonomous')
        BEGIN
            SELECT RAISE(ABORT, 'invalid projects.autonomy_level');
        END;

        CREATE TRIGGER IF NOT EXISTS projects_autonomy_level_update_guard
        BEFORE UPDATE OF autonomy_level ON projects
        WHEN NEW.autonomy_level NOT IN ('directed', 'supervised', 'autonomous')
        BEGIN
            SELECT RAISE(ABORT, 'invalid projects.autonomy_level');
        END;
        """,
    ),
    (
        21,
        "the backlog: a sprint row of kind 'backlog', the declined status, intake queues become backlogs",
        """
        -- ADR-0021. Every existing row is a sprint. A backlog is one row per
        -- project that is never listed, counted, activated or run as a sprint.
        ALTER TABLE sprints ADD COLUMN kind TEXT NOT NULL DEFAULT 'sprint';

        CREATE TRIGGER IF NOT EXISTS sprints_kind_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.kind NOT IN ('sprint', 'backlog')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.kind');
        END;

        CREATE TRIGGER IF NOT EXISTS sprints_kind_update_guard
        BEFORE UPDATE OF kind ON sprints
        WHEN NEW.kind NOT IN ('sprint', 'backlog')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.kind');
        END;

        -- A backlog never becomes active, so the engine can never run it,
        -- whoever writes the row. Its stored status is always 'planned'.
        CREATE TRIGGER IF NOT EXISTS sprints_backlog_status_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.kind = 'backlog' AND NEW.status != 'planned'
        BEGIN
            SELECT RAISE(ABORT, 'a backlog cannot be active, completed or cancelled');
        END;

        CREATE TRIGGER IF NOT EXISTS sprints_backlog_status_update_guard
        BEFORE UPDATE OF status, kind ON sprints
        WHEN NEW.kind = 'backlog' AND NEW.status != 'planned'
        BEGIN
            SELECT RAISE(ABORT, 'a backlog cannot be active, completed or cancelled');
        END;

        CREATE UNIQUE INDEX IF NOT EXISTS idx_sprints_backlog_project
        ON sprints(project_id) WHERE kind = 'backlog';

        -- `declined` joins the task status vocabulary (migration 20).
        DROP TRIGGER IF EXISTS tasks_status_insert_guard;
        CREATE TRIGGER tasks_status_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.status NOT IN
            ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled', 'declined')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;

        DROP TRIGGER IF EXISTS tasks_status_update_guard;
        CREATE TRIGGER tasks_status_update_guard
        BEFORE UPDATE OF status ON tasks
        WHEN NEW.status NOT IN
            ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled', 'declined')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;

        -- Each intake queue (ADR-0013, `<project>-intake`) becomes the
        -- project's backlog. Its waiting work, filed (`triage`) or accepted
        -- (`todo`), moves to a new `<project>-backlog` row. Work the queue
        -- already started or finished stays where it is, history intact.
        INSERT INTO sprints (id, project_id, title, goal, status, order_index, created_at, kind)
        SELECT p.id || '-backlog', p.id, 'Backlog',
               'Work that is filed or accepted and not yet planned into a sprint. '
               || 'The engine never runs it.',
               'planned', 0, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'backlog'
        FROM projects p
        WHERE EXISTS (SELECT 1 FROM sprints q WHERE q.id = p.id || '-intake')
          AND NOT EXISTS (SELECT 1 FROM sprints b WHERE b.project_id = p.id AND b.kind = 'backlog')
          AND NOT EXISTS (SELECT 1 FROM sprints c WHERE c.id = p.id || '-backlog');

        UPDATE tasks
        SET sprint_id = (
            SELECT b.id FROM sprints b
            WHERE b.project_id = tasks.project_id AND b.kind = 'backlog'
        )
        WHERE sprint_id = project_id || '-intake'
          AND status IN ('triage', 'todo')
          AND EXISTS (
            SELECT 1 FROM sprints b
            WHERE b.project_id = tasks.project_id AND b.kind = 'backlog'
          );

        DELETE FROM sprints
        WHERE id = project_id || '-intake'
          AND kind = 'sprint'
          AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.sprint_id = sprints.id)
          AND NOT EXISTS (SELECT 1 FROM decision_gates g WHERE g.sprint_id = sprints.id);

        -- A queue left holding only finished work is finished too; one still
        -- running keeps running until the engine completes it.
        UPDATE sprints
        SET status = 'completed',
            completed_at = COALESCE(completed_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        WHERE id = project_id || '-intake'
          AND kind = 'sprint'
          AND status = 'planned'
          AND NOT EXISTS (
            SELECT 1 FROM tasks t
            WHERE t.sprint_id = sprints.id AND t.status NOT IN ('done', 'cancelled')
          );
        """,
    ),
    (
        22,
        "proposals: changes the manager proposes and a person confirms (ADR-0022)",
        """
        CREATE TABLE IF NOT EXISTS proposals (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            proposed_by     TEXT NOT NULL,
            session_id      TEXT,
            turn_id         TEXT,
            reason          TEXT NOT NULL,
            operations_json TEXT NOT NULL,
            leaves_json     TEXT NOT NULL DEFAULT '[]',
            names_json      TEXT NOT NULL DEFAULT '{}',
            state           TEXT NOT NULL DEFAULT 'proposed'
                CHECK (state IN ('proposed', 'confirmed', 'declined', 'failed')),
            created_at      TEXT NOT NULL,
            decided_by      TEXT,
            decided_at      TEXT,
            outcome_json    TEXT NOT NULL DEFAULT '{}'
        );

        CREATE INDEX IF NOT EXISTS idx_proposals_project
        ON proposals(project_id, created_at);

        CREATE INDEX IF NOT EXISTS idx_proposals_turn
        ON proposals(turn_id) WHERE turn_id IS NOT NULL;
        """,
    ),
    (
        23,
        "runs: the commit the task branch pointed at when the run finished",
        """
        ALTER TABLE runs ADD COLUMN commit_sha TEXT;
        """,
    ),
    (
        24,
        "runs: the session's running cost, and each run's cost as its own share",
        """
        -- Claude Code reports a resumed session's running total, and that
        -- total was stored as each run's cost, so a session resumed three
        -- times was counted about three times over. Keep what was reported
        -- as the session's total and make each run's cost the difference
        -- from the run before it in the same session. A total lower than
        -- the one before means the backend's count started over, and is that
        -- run's own cost. Runs that reported no cost are left alone. The
        -- reported figures also remain in each run's events.
        ALTER TABLE runs ADD COLUMN session_cost_usd REAL;

        CREATE TEMP TABLE _run_cost_share AS
        SELECT id,
               cost_usd AS reported,
               CASE WHEN previous IS NULL OR cost_usd < previous
                    THEN cost_usd ELSE cost_usd - previous END AS share
        FROM (
            SELECT id, cost_usd,
                   LAG(cost_usd) OVER (
                       PARTITION BY session_id
                       ORDER BY COALESCE(started_at, created_at), rowid
                   ) AS previous
            FROM runs
            WHERE agent_backend = 'claude_code'
              AND session_id IS NOT NULL AND session_id != ''
              AND cost_usd > 0
        );

        UPDATE runs
        SET session_cost_usd = (SELECT reported FROM _run_cost_share s WHERE s.id = runs.id),
            cost_usd = (SELECT share FROM _run_cost_share s WHERE s.id = runs.id)
        WHERE id IN (SELECT id FROM _run_cost_share);

        DROP TABLE _run_cost_share;
        """,
    ),
    (
        25,
        "definitions: a project's own roles and workflows, every revision kept",
        """
        -- A project's own role or workflow is TOML text here, loaded over
        -- the definition Foreman ships under the same id (ADR-0024). Every
        -- save is a new revision; the highest revision is the current one,
        -- and a revision marked removed means the project went back to the
        -- shipped definition (or has none under that id).
        CREATE TABLE IF NOT EXISTS definitions (
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            kind            TEXT NOT NULL CHECK (kind IN ('role', 'workflow')),
            definition_id   TEXT NOT NULL,
            revision        INTEGER NOT NULL,
            body            TEXT NOT NULL,
            removed         INTEGER NOT NULL DEFAULT 0,
            changed_by      TEXT NOT NULL,
            changed_at      TEXT NOT NULL,
            PRIMARY KEY (project_id, kind, definition_id, revision)
        );
        """,
    ),
    (
        26,
        "projects on the removed architect workflow go to the standard one",
        """
        -- The architect role and development_with_architect are no longer
        -- shipped (ADR-0022, amendment of 2026-11-16: planning is the
        -- manager's). A project that keeps its own copy of that workflow
        -- (ADR-0024) is left alone. Any other project on it is moved to the
        -- standard workflow, and a task of such a project waiting at the
        -- plan step or its gate goes back to the start of the queue.
        UPDATE tasks
        SET workflow_current_step = NULL,
            blocked_reason = NULL,
            status = CASE WHEN status IN ('in_progress', 'blocked') THEN 'todo' ELSE status END
        WHERE workflow_current_step IN ('plan', 'human_approval')
          AND project_id IN (
              SELECT id FROM projects p
              WHERE p.workflow_id = 'development_with_architect'
                AND NOT EXISTS (
                    SELECT 1 FROM definitions d
                    WHERE d.project_id = p.id AND d.kind = 'workflow'
                      AND d.definition_id = 'development_with_architect'
                )
          );

        UPDATE projects
        SET workflow_id = 'development'
        WHERE workflow_id = 'development_with_architect'
          AND NOT EXISTS (
              SELECT 1 FROM definitions d
              WHERE d.project_id = projects.id AND d.kind = 'workflow'
                AND d.definition_id = 'development_with_architect'
          );
        """,
    ),
    (
        27,
        "workspace_definitions: the defaults every project starts from, editable",
        """
        -- The workspace's own text for a role or workflow (ADR-0024,
        -- amendment of 2026-11-16). It is loaded over the definition Foreman
        -- ships under the same id, and under any project's own. Revisions
        -- as in `definitions`.
        CREATE TABLE IF NOT EXISTS workspace_definitions (
            kind            TEXT NOT NULL CHECK (kind IN ('role', 'workflow')),
            definition_id   TEXT NOT NULL,
            revision        INTEGER NOT NULL,
            body            TEXT NOT NULL,
            removed         INTEGER NOT NULL DEFAULT 0,
            changed_by      TEXT NOT NULL,
            changed_at      TEXT NOT NULL,
            PRIMARY KEY (kind, definition_id, revision)
        );
        """,
    ),
    (
        28,
        "engine_commands: steer_task, a running step interrupted to read guidance",
        """
        -- `steer_task` stops the agent step a task is running and lets the
        -- step start again at once, so guidance a person just wrote is read
        -- now and not after the step has ended. The command's name is held
        -- by a CHECK, which SQLite cannot alter: the table is rebuilt.
        CREATE TABLE engine_commands_new (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            command         TEXT NOT NULL
                            CHECK (command IN ('pause', 'resume', 'run_task',
                                               'stop_task', 'steer_task', 'shutdown')),
            task_id         TEXT REFERENCES tasks(id) ON DELETE CASCADE,
            requested_by    TEXT NOT NULL,
            requested_at    TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'acknowledged',
                                              'completed', 'rejected')),
            acknowledged_at TEXT,
            completed_at    TEXT,
            result_detail   TEXT
        );
        INSERT INTO engine_commands_new
            (id, project_id, command, task_id, requested_by, requested_at,
             status, acknowledged_at, completed_at, result_detail)
        SELECT id, project_id, command, task_id, requested_by, requested_at,
               status, acknowledged_at, completed_at, result_detail
        FROM engine_commands;
        DROP TABLE engine_commands;
        ALTER TABLE engine_commands_new RENAME TO engine_commands;
        CREATE INDEX IF NOT EXISTS idx_engine_commands_project_status
        ON engine_commands(project_id, status, requested_at);
        """,
    ),
    (
        29,
        "events: a record belongs to a run, a sprint or the project (ADR-0037)",
        """
        -- An event of a run has run_id and task_id; an event of a sprint has
        -- sprint_id and neither; an event of the project has none of the
        -- three. NOT NULL cannot be dropped in place: the table is rebuilt.
        CREATE TABLE events_v29 (
            id              TEXT PRIMARY KEY,
            run_id          TEXT REFERENCES runs(id),
            task_id         TEXT,
            sprint_id       TEXT REFERENCES sprints(id) ON DELETE CASCADE,
            project_id      TEXT NOT NULL,
            event_type      TEXT NOT NULL,
            role_id         TEXT,
            timestamp       TEXT NOT NULL,
            payload_json    TEXT NOT NULL DEFAULT '{}',
            CHECK ((run_id IS NULL) = (task_id IS NULL)),
            CHECK (run_id IS NULL OR sprint_id IS NULL)
        );
        INSERT INTO events_v29
            (id, run_id, task_id, sprint_id, project_id, event_type, role_id,
             timestamp, payload_json)
        SELECT id, run_id, task_id, NULL, project_id, event_type, role_id,
               timestamp, payload_json
        FROM events ORDER BY rowid;
        DROP TABLE events;
        ALTER TABLE events_v29 RENAME TO events;
        CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_sprint ON events(sprint_id, timestamp);

        -- Records the engine pinned to a task through a made-up run (role
        -- _builtin:orchestrator, backend orchestrator) go to their owner:
        -- a sprint's to the sprint its payload names (a sprint_resolved turn
        -- names none: the sprint of the task it was pinned to; a
        -- checkpoint's push and checkout: its checkpoint's sprint), a
        -- project's (a command naming no task, a pruning) to the project.
        CREATE TEMP TABLE v29_moves AS
        SELECT e.id AS event_id, e.run_id AS run_id,
               CASE
                 WHEN e.event_type IN ('engine.sprint_started', 'engine.sprint_completed',
                                       'engine.sprint_ready', 'engine.checkpoint',
                                       'engine.checkpoint_failed')
                   THEN json_extract(e.payload_json, '$.sprint_id')
                 WHEN e.event_type = 'engine.attention_needed'
                   THEN (SELECT t.sprint_id FROM tasks t WHERE t.id = e.task_id)
                 WHEN e.event_type IN ('engine.push', 'engine.push_failed',
                                       'engine.checkout_updated', 'engine.checkout_behind')
                   THEN (SELECT json_extract(c.payload_json, '$.sprint_id') FROM events c
                          WHERE c.run_id = e.run_id
                            AND c.event_type IN ('engine.checkpoint', 'engine.checkpoint_failed')
                          LIMIT 1)
               END AS sprint_id
        FROM events e JOIN runs r ON r.id = e.run_id
        WHERE r.role_id = '_builtin:orchestrator' AND r.agent_backend = 'orchestrator'
          AND (
            e.event_type IN ('engine.sprint_started', 'engine.sprint_completed',
                             'engine.sprint_ready', 'engine.checkpoint',
                             'engine.checkpoint_failed')
            OR (e.event_type = 'engine.attention_needed'
                AND json_extract(e.payload_json, '$.trigger') = 'sprint_resolved')
            OR (e.event_type IN ('engine.push', 'engine.push_failed',
                                 'engine.checkout_updated', 'engine.checkout_behind')
                AND EXISTS (SELECT 1 FROM events c WHERE c.run_id = e.run_id
                             AND c.event_type IN ('engine.checkpoint',
                                                  'engine.checkpoint_failed')))
          );
        -- A sprint record whose sprint is gone stays where it is.
        DELETE FROM v29_moves WHERE sprint_id IS NULL
            OR sprint_id NOT IN (SELECT id FROM sprints);
        INSERT INTO v29_moves (event_id, run_id, sprint_id)
        SELECT e.id, e.run_id, NULL
        FROM events e JOIN runs r ON r.id = e.run_id
        WHERE r.role_id = '_builtin:orchestrator' AND r.agent_backend = 'orchestrator'
          AND (
            e.event_type IN ('engine.run_pruned', 'engine.event_pruned')
            OR (e.event_type IN ('engine.command_applied', 'engine.command_rejected')
                AND json_extract(e.payload_json, '$.task_id') IS NULL)
          );
        UPDATE events
        SET run_id = NULL, task_id = NULL,
            sprint_id = (SELECT m.sprint_id FROM v29_moves m WHERE m.event_id = events.id)
        WHERE id IN (SELECT event_id FROM v29_moves);
        UPDATE events
        SET payload_json = json_set(payload_json, '$.sprint_id', sprint_id)
        WHERE sprint_id IS NOT NULL AND event_type = 'engine.attention_needed'
          AND json_extract(payload_json, '$.sprint_id') IS NULL;
        -- A made-up run left holding nothing is gone with what it held.
        DELETE FROM runs
        WHERE id IN (SELECT run_id FROM v29_moves)
          AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id = runs.id);
        DROP TABLE v29_moves;
        """,
    ),
    (
        30,
        "runs: the record a step's role declared and the step returned (ADR-0042)",
        """
        -- JSON: {"kind": "developer_report", "fields": {...}}. NULL for a
        -- step whose role declares no record, and for every earlier run.
        ALTER TABLE runs ADD COLUMN record_json TEXT;
        """,
    ),
    (
        31,
        "holds: a user's pause on a task, and blocks on a sprint or the workspace (ADR-0043)",
        """
        -- A pause belongs to the task. The engine never writes these columns;
        -- only a user's Pause, Stop and Resume do (foreman.mutations.holds).
        ALTER TABLE tasks ADD COLUMN paused_at TEXT;
        ALTER TABLE tasks ADD COLUMN paused_by TEXT;
        ALTER TABLE tasks ADD COLUMN pause_mode TEXT
            CHECK (pause_mode IS NULL OR pause_mode IN ('finish_step', 'now'));
        -- A user's Block of a task whose step is running: the step finishes,
        -- then the engine blocks the task with this reason.
        ALTER TABLE tasks ADD COLUMN block_requested TEXT;
        -- A block on a sprint, or on the whole workspace (scope_id
        -- 'workspace', never NULL, so the primary key holds one).
        CREATE TABLE IF NOT EXISTS holds (
            scope       TEXT NOT NULL CHECK (scope IN ('sprint', 'workspace')),
            scope_id    TEXT NOT NULL,
            project_id  TEXT REFERENCES projects(id) ON DELETE CASCADE,
            reason      TEXT NOT NULL,
            set_by      TEXT NOT NULL,
            set_at      TEXT NOT NULL,
            PRIMARY KEY (scope, scope_id)
        );
        -- A project whose engine stood paused, or was last stopped with the
        -- engine's Stop and not started again since, keeps its work held:
        -- each unfinished task of its active sprint is paused, by whoever
        -- paused or stopped the engine. A pause held a restarted engine too;
        -- a shutdown did not, so one followed by a worker's lease is history.
        WITH last_word AS (
            SELECT project_id, command, requested_by,
                   COALESCE(completed_at, requested_at) AS said_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY project_id
                       ORDER BY requested_at DESC, rowid DESC
                   ) AS n
            FROM engine_commands
            WHERE status = 'completed' AND command IN ('pause', 'shutdown', 'resume')
        )
        UPDATE tasks
        SET paused_at = (SELECT said_at FROM last_word w
                         WHERE w.project_id = tasks.project_id AND w.n = 1),
            paused_by = (SELECT requested_by FROM last_word w
                         WHERE w.project_id = tasks.project_id AND w.n = 1),
            pause_mode = 'finish_step'
        WHERE paused_at IS NULL
          AND status IN ('todo', 'in_progress', 'blocked')
          AND sprint_id IN (SELECT id FROM sprints WHERE status = 'active')
          AND project_id IN (
              SELECT w.project_id FROM last_word w
              WHERE w.n = 1
                AND (w.command = 'pause'
                     OR (w.command = 'shutdown' AND NOT EXISTS (
                         SELECT 1 FROM leases l
                         WHERE l.project_id = w.project_id
                           AND l.resource_type = 'engine'
                           AND julianday(l.acquired_at) > julianday(w.said_at)))));
        -- A task a user stopped was blocked "Stopped by <who>". It is now a
        -- paused task, resumable at its step, and not in Needs you.
        UPDATE tasks
        SET status = 'in_progress',
            paused_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            paused_by = substr(blocked_reason, 12),
            pause_mode = 'now',
            blocked_reason = NULL
        WHERE status = 'blocked'
          AND blocked_reason LIKE 'Stopped by %'
          AND workflow_current_step IS NOT NULL;
        """,
    ),
    (
        32,
        "tasks: the failures of a step's own work, per step and model (ADR-0041)",
        """
        -- JSON: {"<step>": {"<model>": <failures>}}. What decides when a
        -- step moves up its role's models; kept on the task so a restart
        -- does not forget it.
        ALTER TABLE tasks ADD COLUMN step_failures TEXT NOT NULL DEFAULT '{}';
        """,
    ),
    (
        33,
        "tasks: the size label goes; complexity is dropped",
        """
        -- Its work is in PYTHON_MIGRATIONS (the table is rebuilt: DROP COLUMN
        -- needs a newer SQLite than the store runs on). The script only has
        -- to be a statement that does nothing.
        SELECT 1;
        """,
    ),
    (
        34,
        "tasks: the documents a task rests on, with the commit each was named at",
        """
        ALTER TABLE tasks ADD COLUMN rests_on_json TEXT NOT NULL DEFAULT '[]';
        """,
    ),
    (
        35,
        "human_gate_decisions: the version a decision was made on",
        """
        -- A merge approval: the task branch's head and the default branch's
        -- head at the decision. A plan approval: a fingerprint of the task's
        -- description and criteria, and the run whose plan it was.
        -- version_named is 1 when the request named the version it saw (and
        -- it was current); decisions from before the columns have NULLs.
        ALTER TABLE human_gate_decisions ADD COLUMN branch_sha TEXT;
        ALTER TABLE human_gate_decisions ADD COLUMN base_sha TEXT;
        ALTER TABLE human_gate_decisions ADD COLUMN plan_fingerprint TEXT;
        ALTER TABLE human_gate_decisions ADD COLUMN plan_run_id TEXT;
        ALTER TABLE human_gate_decisions ADD COLUMN version_named INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        36,
        "repair ledger/table drift: columns an older database lacks (was repaired at every open)",
        """
        -- Its work is in PYTHON_MIGRATIONS: add each column of tasks and
        -- projects that migrations 7, 14, 16 and 18 added, when the table
        -- lacks it although the ledger says the migration ran.
        SELECT 1;
        """,
    ),
    (
        37,
        "tasks: the labels a task carries",
        """
        -- A JSON list of label names; existing tasks carry none.
        ALTER TABLE tasks ADD COLUMN labels_json TEXT NOT NULL DEFAULT '[]';
        """,
    ),
    (
        38,
        "tasks: the branch head a scoped step started from",
        """
        -- Set when a step whose role has a write scope starts, and cleared once
        -- the step's check has run, so a step that is cut off is checked when
        -- it resumes (ADR-0041 section 5).
        ALTER TABLE tasks ADD COLUMN step_start_step TEXT;
        ALTER TABLE tasks ADD COLUMN step_start_head TEXT;
        """,
    ),
    (
        39,
        "tasks: the files a freezing step froze, and what changed of them",
        """
        -- A JSON object: files, the commit and step they were frozen at, and
        -- the frozen files later steps changed. Existing tasks froze nothing.
        ALTER TABLE tasks ADD COLUMN frozen_json TEXT NOT NULL DEFAULT '{}';
        """,
    ),
    (
        40,
        "tasks: the uncommitted files a scoped step found when it started",
        """
        -- A JSON object, path to content hash, written with step_start_head
        -- and cleared with it: the files already loose in the worktree, which
        -- the step's write-scope check does not blame on it.
        ALTER TABLE tasks ADD COLUMN step_start_dirty TEXT;
        """,
    ),
    (
        41,
        "findings: what is found wrong, and a person's decision on it (ADR-0045)",
        """
        -- A finding's key (FOR-F12) comes from a sequence of its own per
        -- project, never reused: it only goes up.
        ALTER TABLE projects ADD COLUMN finding_key_seq INTEGER NOT NULL DEFAULT 0;
        -- Only the decision is stored; the state is worked out
        -- (foreman.domain.findings). A link to a task is its key, which is
        -- never reused (a task id is a slug, free again once the task is
        -- deleted); a run is named by its id. None is a foreign key: the task
        -- or run may be deleted or pruned, and the finding stays (a fix task
        -- that is gone makes it open again).
        CREATE TABLE IF NOT EXISTS findings (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            finding_key     TEXT NOT NULL,
            title           TEXT NOT NULL,
            detail          TEXT,
            severity        TEXT NOT NULL CHECK (severity IN ('S1', 'S2', 'S3', 'S4')),
            evidence        TEXT,
            path            TEXT,
            match_key       TEXT NOT NULL,
            source          TEXT NOT NULL CHECK (source IN ('agent', 'review', 'person')),
            reported_by     TEXT NOT NULL,
            found_task_key  TEXT,
            found_run_id    TEXT,
            found_commit    TEXT,
            recurrence_of   TEXT REFERENCES findings(id),
            decision        TEXT CHECK (decision IS NULL
                                        OR decision IN ('accepted', 'duplicate', 'declined')),
            task_key        TEXT,
            duplicate_of    TEXT REFERENCES findings(id),
            decline_reason  TEXT,
            decided_by      TEXT,
            decided_at      TEXT,
            created_at      TEXT NOT NULL,
            UNIQUE (project_id, finding_key),
            CHECK ((decision IS 'accepted') = (task_key IS NOT NULL)),
            CHECK ((decision IS 'duplicate') = (duplicate_of IS NOT NULL)),
            CHECK (duplicate_of IS NULL OR duplicate_of <> id)
        );
        CREATE INDEX IF NOT EXISTS idx_findings_project ON findings(project_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_findings_match ON findings(project_id, match_key);
        CREATE INDEX IF NOT EXISTS idx_findings_task ON findings(project_id, task_key);
        CREATE INDEX IF NOT EXISTS idx_findings_duplicate ON findings(duplicate_of);
        -- An event of a finding (reported, sighted, decided) names it here
        -- and has no run, task or sprint: it outlives them all.
        ALTER TABLE events ADD COLUMN finding_id TEXT REFERENCES findings(id);
        CREATE INDEX IF NOT EXISTS idx_events_finding ON events(finding_id, timestamp);
        -- Reading the findings found at a task.
        CREATE INDEX IF NOT EXISTS idx_findings_found_task ON findings(project_id, found_task_key);
        -- Every merge of a task, kept for good (ADR-0045 section 3): a
        -- finding is fixed by a merge of its task after its acceptance, and
        -- an escape (FOR-131) needs to know a task merged before a report
        -- even when it merged again after. One row per engine.merge event,
        -- written by the triggers below in the event's own transaction,
        -- whatever writes the event. The task is named by its project and
        -- key, never reused, and by no foreign key: retention and deleting a
        -- task or its sprint leave the rows. `sha` is the merge commit and
        -- `target_before` the default branch's commit before it, from the
        -- event, null where an old event has none. A task with no key yet
        -- gets its rows when the store gives it one (TaskStore's
        -- _backfill_task_keys, which runs after the migrations).
        CREATE TABLE IF NOT EXISTS task_merges (
            event_id        TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            task_key        TEXT NOT NULL,
            merged_at       TEXT NOT NULL,
            sha             TEXT,
            target_before   TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_task_merges_task ON task_merges(project_id, task_key);
        INSERT OR IGNORE INTO task_merges
            (event_id, project_id, task_key, merged_at, sha, target_before)
        SELECT e.id, t.project_id, t.task_key, e.timestamp,
               CASE WHEN json_valid(e.payload_json) THEN json_extract(e.payload_json, '$.sha') END,
               CASE WHEN json_valid(e.payload_json) THEN json_extract(e.payload_json, '$.target_before') END
        FROM events e JOIN tasks t ON t.id = e.task_id
        WHERE e.event_type = 'engine.merge' AND t.task_key <> ''
        ORDER BY e.rowid;
        CREATE TRIGGER IF NOT EXISTS events_merge_records_task_merge
        AFTER INSERT ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO task_merges
                (event_id, project_id, task_key, merged_at, sha, target_before)
            SELECT NEW.id, t.project_id, t.task_key, NEW.timestamp,
                   CASE WHEN json_valid(NEW.payload_json) THEN json_extract(NEW.payload_json, '$.sha') END,
                   CASE WHEN json_valid(NEW.payload_json) THEN json_extract(NEW.payload_json, '$.target_before') END
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM task_merges m WHERE m.event_id = NEW.id);
        END;
        -- An event saved again under its id with another type becomes a
        -- merge the same way; one saved again as a merge keeps its first row.
        -- (NOT EXISTS, not OR IGNORE: inside a trigger, the conflict policy
        -- of the outer statement, such as an upsert's, overrides the
        -- trigger's own.)
        CREATE TRIGGER IF NOT EXISTS events_merge_records_task_merge_on_update
        AFTER UPDATE OF event_type, task_id ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO task_merges
                (event_id, project_id, task_key, merged_at, sha, target_before)
            SELECT NEW.id, t.project_id, t.task_key, NEW.timestamp,
                   CASE WHEN json_valid(NEW.payload_json) THEN json_extract(NEW.payload_json, '$.sha') END,
                   CASE WHEN json_valid(NEW.payload_json) THEN json_extract(NEW.payload_json, '$.target_before') END
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM task_merges m WHERE m.event_id = NEW.id);
        END;
        """,
    ),
    (
        42,
        "review_collections: a review's small findings, collected once per task at its merge (ADR-0045)",
        """
        -- At a task's merge, the S3 and S4 findings of the last approving
        -- verdict of each review step become findings, once per task
        -- (ADR-0045 section 2). The row is written by the triggers below in
        -- the merge event's own transaction, whatever writes it, and only
        -- for the task's first merge recorded after this migration: merges
        -- recorded before are not collected, and a task marked done by hand
        -- has no merge and no row. The findings are made, and
        -- `collected_at` set, in one transaction, so a restart between the
        -- merge and the collecting leaves the row waiting (collected at the
        -- next start), and a merge step run again finds it collected. A
        -- failure is recorded (`failed_at`, `error`) and never retried by
        -- itself: a person retries it (`foreman finding collect`, the API),
        -- which sets `collected_at` and `collected_by` (the failure stays
        -- as history). The engine's own collecting leaves `collected_by`
        -- empty. Until `collected_at` is set, retention keeps the task's
        -- runs, whose verdicts the collecting reads. Named by the task's
        -- key, never reused, by no foreign key: deleting the task leaves
        -- the row.
        CREATE TABLE IF NOT EXISTS review_collections (
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            task_key        TEXT NOT NULL,
            merge_event_id  TEXT NOT NULL,
            merged_at       TEXT NOT NULL,
            collected_at    TEXT,
            collected_by    TEXT,
            reported        INTEGER,
            sighted         INTEGER,
            failed_at       TEXT,
            error           TEXT,
            PRIMARY KEY (project_id, task_key)
        );
        CREATE INDEX IF NOT EXISTS idx_review_collections_waiting
            ON review_collections(project_id) WHERE collected_at IS NULL AND failed_at IS NULL;
        CREATE TRIGGER IF NOT EXISTS events_merge_waits_for_review_collection
        AFTER INSERT ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
            SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM review_collections c
                              WHERE c.project_id = t.project_id AND c.task_key = t.task_key);
        END;
        CREATE TRIGGER IF NOT EXISTS events_merge_waits_for_review_collection_on_update
        AFTER UPDATE OF event_type, task_id ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
            SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM review_collections c
                              WHERE c.project_id = t.project_id AND c.task_key = t.task_key);
        END;
        """,
    ),
    (
        43,
        "runs.verdict_refused, and a review collecting only for a task's first merge ever",
        """
        -- A verdict Foreman refused and asked again about (an approval of a
        -- diff it had not read) keeps the outcome the agent gave; this says
        -- it did not count. It is set in the write that completes the run.
        -- Runs saved before count as accepted.
        ALTER TABLE runs ADD COLUMN verdict_refused INTEGER NOT NULL DEFAULT 0;
        -- A task's review findings are collected at its first merge only
        -- (ADR-0045 section 2): a task with any other merge in task_merges,
        -- also one recorded before migration 42, leaves no row.
        DROP TRIGGER IF EXISTS events_merge_waits_for_review_collection;
        DROP TRIGGER IF EXISTS events_merge_waits_for_review_collection_on_update;
        CREATE TRIGGER events_merge_waits_for_review_collection
        AFTER INSERT ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
            SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM review_collections c
                              WHERE c.project_id = t.project_id AND c.task_key = t.task_key)
              AND NOT EXISTS (SELECT 1 FROM task_merges m
                              WHERE m.project_id = t.project_id AND m.task_key = t.task_key
                                AND m.event_id <> NEW.id);
        END;
        CREATE TRIGGER events_merge_waits_for_review_collection_on_update
        AFTER UPDATE OF event_type, task_id ON events
        WHEN NEW.event_type = 'engine.merge' AND NEW.task_id IS NOT NULL
        BEGIN
            INSERT INTO review_collections (project_id, task_key, merge_event_id, merged_at)
            SELECT t.project_id, t.task_key, NEW.id, NEW.timestamp
            FROM tasks t WHERE t.id = NEW.task_id AND t.task_key <> ''
              AND NOT EXISTS (SELECT 1 FROM review_collections c
                              WHERE c.project_id = t.project_id AND c.task_key = t.task_key)
              AND NOT EXISTS (SELECT 1 FROM task_merges m
                              WHERE m.project_id = t.project_id AND m.task_key = t.task_key
                                AND m.event_id <> NEW.id);
        END;
        """,
    ),
    (
        44,
        "agent_task_filings: the tasks an agent's signals filed, counted towards a task's limit (ADR-0045 section 4)",
        """
        -- One row for each task an agent filed by a `task_created` signal,
        -- written in the filing's own transaction. `task_key` is the task
        -- whose step sent the signal, `digest` names the signal (its task,
        -- step, role and content), so a signal seen again (a resumed stream,
        -- a retried step) lands on nothing new. The limit
        -- `max_filings_per_task` counts these rows, so it holds when events
        -- are pruned or the filed task is deleted. Both are named by their
        -- keys, never reused, by no foreign key: deleting a task leaves its
        -- rows.
        CREATE TABLE IF NOT EXISTS agent_task_filings (
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            digest          TEXT NOT NULL,
            task_key        TEXT NOT NULL,
            filed_task_key  TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (project_id, digest)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_task_filings_task
            ON agent_task_filings(project_id, task_key);
        """,
    ),
    (
        45,
        "findings: the escape log, what let a defect through and the check added (ADR-0045 section 5)",
        """
        -- A person names the task that let the defect in (`introduced_by`, its
        -- key, never reused, by no foreign key: a deleted task's merges are
        -- kept in task_merges), the earliest check that should have caught it
        -- (`missed_by`) and the check to add (`missing_check`, one line).
        -- Whether a finding is an escape is worked out
        -- (foreman.domain.escapes), never stored. The two role columns keep
        -- who built and who reviewed that task when it was named, so a
        -- deleted task's runs are not needed later.
        ALTER TABLE findings ADD COLUMN introduced_by TEXT;
        ALTER TABLE findings ADD COLUMN missed_by TEXT
            CHECK (missed_by IS NULL
                   OR missed_by IN ('criteria', 'tests', 'review', 'person', 'no_check'));
        ALTER TABLE findings ADD COLUMN missing_check TEXT;
        ALTER TABLE findings ADD COLUMN introduced_built_by TEXT;
        ALTER TABLE findings ADD COLUMN introduced_reviewed_by TEXT;
        -- How the check was recorded as added: `verified` (a path and the
        -- task whose merge added or modified it, with that merge's commit) or
        -- `person` (a person's word, with a note).
        ALTER TABLE findings ADD COLUMN check_kind TEXT
            CHECK (check_kind IS NULL OR check_kind IN ('verified', 'person'));
        ALTER TABLE findings ADD COLUMN check_path TEXT;
        ALTER TABLE findings ADD COLUMN check_task_key TEXT;
        ALTER TABLE findings ADD COLUMN check_commit TEXT;
        ALTER TABLE findings ADD COLUMN check_note TEXT;
        ALTER TABLE findings ADD COLUMN check_added_by TEXT;
        ALTER TABLE findings ADD COLUMN check_added_at TEXT;
        CREATE INDEX IF NOT EXISTS idx_findings_introduced
            ON findings(project_id, introduced_by);
        """,
    ),
    (
        46,
        "findings: missed_by may be caught_by_review; tasks.runs_pruned (FOR-159)",
        """
        -- Its work is in PYTHON_MIGRATIONS: rebuilds findings to allow
        -- 'caught_by_review' in missed_by, and adds tasks.runs_pruned
        -- so pruned review runs are distinguished from never-reviewed tasks.
        SELECT 1;
        """,
    ),
    (
        47,
        "events are numbered per project in commit order: projects.event_seq, events.seq (ADR-0047 section 2)",
        """
        -- An event takes the next number of its project from the counter on the
        -- project's row, in the transaction that writes it, so the numbers commit
        -- in order and a reader that has read up to a number never skips one.
        -- Existing events are numbered by time, then by when they were written.
        ALTER TABLE projects ADD COLUMN event_seq INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE events ADD COLUMN seq INTEGER NOT NULL DEFAULT 0;
        CREATE TEMP TABLE event_numbering (id TEXT PRIMARY KEY, n INTEGER NOT NULL);
        INSERT INTO event_numbering (id, n)
            SELECT id, ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY timestamp, rowid)
            FROM events;
        UPDATE events SET seq = (SELECT n FROM event_numbering WHERE event_numbering.id = events.id);
        DROP TABLE event_numbering;
        UPDATE projects SET event_seq = COALESCE(
            (SELECT MAX(seq) FROM events WHERE events.project_id = projects.id), 0);
        CREATE UNIQUE INDEX idx_events_project_seq ON events(project_id, seq);
        """,
    ),
    (
        48,
        "whole numbers are 64-bit on Postgres as they are on SQLite (nothing changes here)",
        # SQLite's INTEGER holds 64 bits already. The Postgres list has the change;
        # the version is the same on both engines (docs/guide/moving-the-store-to-postgres.md).
        "SELECT 1;",
    ),
]


def _drop_tasks_complexity(connection: sqlite3.Connection) -> None:
    """Drop ``tasks.complexity`` and the two triggers that guarded it.

    ``ALTER TABLE ... DROP COLUMN`` needs SQLite 3.35; the store runs on
    older ones, so the table is rebuilt as SQLite documents it: the new table
    is created from the old table's own definition without the column, the
    rows are copied, and the table's indexes and other triggers are made
    again. The runner turns foreign keys off around this step, so dropping
    the old table does not cascade to the tables that refer to tasks.
    """

    objects = connection.execute(
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE tbl_name = 'tasks' AND sql IS NOT NULL"
    ).fetchall()
    table_sql = next((sql for kind, name, sql in objects if kind == "table"), None)
    if table_sql is None:
        return
    columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
    if "complexity" not in columns:
        for kind, name, sql in objects:
            if kind == "trigger" and "complexity" in sql:
                connection.execute(f'DROP TRIGGER IF EXISTS "{name}"')
        return
    kept = [column for column in columns if column != "complexity"]
    new_sql, removed = re.subn(
        r',\s*"?complexity"?\s+TEXT(?=\s*[,)])', "", table_sql, count=1
    )
    if removed != 1:
        raise RuntimeError("tasks.complexity is not a plain TEXT column in the tasks table")
    new_sql = re.sub(r'^CREATE TABLE\s+"?tasks"?', "CREATE TABLE tasks_v33", new_sql, count=1)
    connection.execute(new_sql)
    names = ", ".join(f'"{column}"' for column in kept)
    connection.execute(
        f"INSERT INTO tasks_v33 ({names}) SELECT {names} FROM tasks ORDER BY rowid"
    )
    connection.execute("DROP TABLE tasks")
    connection.execute("ALTER TABLE tasks_v33 RENAME TO tasks")
    for kind, name, sql in objects:
        if kind in ("index", "trigger") and "complexity" not in sql:
            connection.execute(sql)


# Columns that long-lived local databases can lack although their ledger says
# the migration that added them ran (experimental branches reused version
# numbers before landing). Table, column, definition.
_DRIFTED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("tasks", "completion_evidence_json", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "executor_overrides_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("tasks", "task_key", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "worktree_path", "TEXT"),
    ("projects", "task_key_prefix", "TEXT NOT NULL DEFAULT ''"),
)


def _add_drifted_columns(connection: sqlite3.Connection) -> None:
    """Add each column of ``_DRIFTED_COLUMNS`` that its table lacks."""

    for table, column, definition in _DRIFTED_COLUMNS:
        have = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_46_missed_by_and_runs_pruned(connection: sqlite3.Connection) -> None:
    """Allow ``caught_by_review`` in ``findings.missed_by`` and add ``tasks.runs_pruned``."""

    objects = connection.execute(
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE tbl_name = 'findings' AND sql IS NOT NULL"
    ).fetchall()
    table_sql = next((sql for kind, _name, sql in objects if kind == "table"), None)
    if table_sql is not None and "'caught_by_review'" not in table_sql:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(findings)")]
        rebuilt_sql, replaced = re.subn(
            r"CHECK\s*\(\s*missed_by\s+IS\s+NULL\s+OR\s+missed_by\s+IN\s*\([^)]*\)\s*\)",
            "CHECK (missed_by IS NULL OR missed_by IN ('criteria', 'tests', 'review', 'caught_by_review', 'person', 'no_check'))",
            table_sql,
            count=1,
        )
        if replaced != 1:
            raise RuntimeError("Could not rewrite missed_by CHECK constraint on findings table")
        rebuilt_sql = re.sub(
            r'^CREATE TABLE\s+"?findings"?', "CREATE TABLE findings_v46", rebuilt_sql, count=1
        )
        connection.execute(rebuilt_sql)
        names = ", ".join(f'"{column}"' for column in columns)
        connection.execute(
            f"INSERT INTO findings_v46 ({names}) SELECT {names} FROM findings ORDER BY rowid"
        )
        connection.execute("DROP TABLE findings")
        connection.execute("ALTER TABLE findings_v46 RENAME TO findings")
        for kind, _name, sql in objects:
            if kind in ("index", "trigger"):
                connection.execute(sql)

    task_columns = {row[1] for row in connection.execute("PRAGMA table_info(tasks)")}
    if "runs_pruned" not in task_columns:
        connection.execute(
            "ALTER TABLE tasks ADD COLUMN runs_pruned INTEGER NOT NULL DEFAULT 0"
        )


# Migrations that are code, not a script, by version: the runner calls the
# function inside the migration's transaction, with foreign keys off.
PYTHON_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    33: _drop_tasks_complexity,
    36: _add_drifted_columns,
    46: _migrate_46_missed_by_and_runs_pruned,
}
