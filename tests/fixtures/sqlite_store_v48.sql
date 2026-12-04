-- A SQLite store at schema version 48, the last one SQLite had (FOR-191), with the rows
-- Foreman itself made for a project, its sprint and task, a merge and a manager's turn.
-- `foreman db migrate-to-postgres` reads such a file; tests/test_move_to_postgres.py loads this.
-- Written once by the last Foreman that ran on SQLite. Never edited.
BEGIN TRANSACTION;
CREATE TABLE agent_task_filings (
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            digest          TEXT NOT NULL,
            task_key        TEXT NOT NULL,
            filed_task_key  TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (project_id, digest)
        );
CREATE TABLE api_tokens (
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
CREATE TABLE "decision_gates" (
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
CREATE TABLE definitions (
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
CREATE TABLE "engine_commands" (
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
CREATE TABLE "events" (
            id              TEXT PRIMARY KEY,
            run_id          TEXT REFERENCES runs(id),
            task_id         TEXT,
            sprint_id       TEXT REFERENCES sprints(id) ON DELETE CASCADE,
            project_id      TEXT NOT NULL,
            event_type      TEXT NOT NULL,
            role_id         TEXT,
            timestamp       TEXT NOT NULL,
            payload_json    TEXT NOT NULL DEFAULT '{}', finding_id TEXT REFERENCES findings(id), seq INTEGER NOT NULL DEFAULT 0,
            CHECK ((run_id IS NULL) = (task_id IS NULL)),
            CHECK (run_id IS NULL OR sprint_id IS NULL)
        );
INSERT INTO "events" VALUES('e-merge','r1','t1',NULL,'p1','engine.merge',NULL,'2026-03-30T10:00:00Z','{"sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "target_before": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}',NULL,1);
CREATE TABLE "findings" (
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
            created_at      TEXT NOT NULL, introduced_by TEXT, missed_by TEXT
            CHECK (missed_by IS NULL OR missed_by IN ('criteria', 'tests', 'review', 'caught_by_review', 'person', 'no_check')), missing_check TEXT, introduced_built_by TEXT, introduced_reviewed_by TEXT, check_kind TEXT
            CHECK (check_kind IS NULL OR check_kind IN ('verified', 'person')), check_path TEXT, check_task_key TEXT, check_commit TEXT, check_note TEXT, check_added_by TEXT, check_added_at TEXT,
            UNIQUE (project_id, finding_key),
            CHECK ((decision IS 'accepted') = (task_key IS NOT NULL)),
            CHECK ((decision IS 'duplicate') = (duplicate_of IS NOT NULL)),
            CHECK (duplicate_of IS NULL OR duplicate_of <> id)
        );
CREATE TABLE holds (
            scope       TEXT NOT NULL CHECK (scope IN ('sprint', 'workspace')),
            scope_id    TEXT NOT NULL,
            project_id  TEXT REFERENCES projects(id) ON DELETE CASCADE,
            reason      TEXT NOT NULL,
            set_by      TEXT NOT NULL,
            set_at      TEXT NOT NULL,
            PRIMARY KEY (scope, scope_id)
        );
CREATE TABLE "human_gate_decisions" (
            id              TEXT PRIMARY KEY,
            task_id         TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            workflow_step   TEXT NOT NULL,
            decision        TEXT NOT NULL CHECK (decision IN ('approve', 'deny', 'steer')),
            note            TEXT,
            decided_by      TEXT NOT NULL DEFAULT 'human',
            decided_at      TEXT NOT NULL,
            run_id          TEXT REFERENCES runs(id) ON DELETE SET NULL
        , branch_sha TEXT, base_sha TEXT, plan_fingerprint TEXT, plan_run_id TEXT, version_named INTEGER NOT NULL DEFAULT 0);
CREATE TABLE leases (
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
CREATE TABLE merge_waivers (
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
CREATE TABLE meta_sessions (
            project_id   TEXT PRIMARY KEY REFERENCES projects(id),
            session_id   TEXT,
            updated_at   TEXT NOT NULL
        );
CREATE TABLE meta_turns (
            id             TEXT PRIMARY KEY,
            project_id     TEXT NOT NULL REFERENCES projects(id),
            role           TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
            text           TEXT NOT NULL,
            tool_uses_json TEXT NOT NULL DEFAULT '[]',
            origin         TEXT NOT NULL DEFAULT 'chat',
            created_at     TEXT NOT NULL
        );
INSERT INTO "meta_turns" VALUES('39a5ebb1f2fd45208c0ef337d4706e00','p1','user','hello','[]','chat','2026-12-04T14:49:16.193928Z');
CREATE TABLE notification_deliveries (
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
CREATE TABLE notification_destinations (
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
CREATE TABLE projects (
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
        , autonomy_level TEXT NOT NULL DEFAULT 'supervised', task_key_prefix TEXT NOT NULL DEFAULT '', task_key_seq INTEGER NOT NULL DEFAULT 0, finding_key_seq INTEGER NOT NULL DEFAULT 0, event_seq INTEGER NOT NULL DEFAULT 0);
INSERT INTO "projects" VALUES('p1','P','/p',NULL,'development','development','main','{}','2026-03-30T09:00:00Z','2026-03-30T09:00:00Z','supervised','',0,0,1);
CREATE TABLE proposals (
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
CREATE TABLE review_collections (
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
INSERT INTO "review_collections" VALUES('p1','P-1','e-merge','2026-03-30T10:00:00Z',NULL,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE runs (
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
        , failure_type TEXT, input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_creation_tokens INTEGER NOT NULL DEFAULT 0, commit_sha TEXT, session_cost_usd REAL, record_json TEXT, verdict_refused INTEGER NOT NULL DEFAULT 0);
INSERT INTO "runs" VALUES('r1','t1','p1','_builtin:merge','merge','completed','success',NULL,'builtin',NULL,NULL,NULL,NULL,0.0,0,NULL,0,NULL,NULL,'2026-12-04T14:49:16.193236Z',NULL,0,0,0,0,NULL,NULL,'{"kind": "merge", "fields": {}}',0);
CREATE TABLE schema_migrations (
    version     INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);
INSERT INTO "schema_migrations" VALUES(1,'baseline schema — projects, sprints, tasks, runs, events','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(2,'add idx_runs_project_completed for efficient run retention queries','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(3,'add autonomy_level to projects','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(4,'add decision_gates table for supervised-mode conflict notifications','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(5,'add completion_evidence_json to tasks for structured completion verdicts','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(6,'add leases table for first-class resource locking','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(7,'add human_gate_decisions table for durable human approval records','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(8,'add failure_type to runs for classified failure diagnosis','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(9,'add unique partial index enforcing one active lease per resource','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(10,'add merge_waivers table for human override of proof gate','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(11,'add meta_sessions and meta_turns for durable meta-agent chat','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(12,'add per-task executor overrides and architect complexity','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(13,'add Jira-style task keys (per-project prefix + task key)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(14,'store safety: cascading gate tables, events(task_id) index, task-key sequence','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(15,'add engine_commands: the durable control channel to a resident engine','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(16,'add tasks.worktree_path: the Foreman-owned checkout a task runs in','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(17,'add api_tokens and task source columns: work arriving from other systems','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(18,'add notification destinations and deliveries: telling people what happened','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(19,'add the token split to runs: input, output, cache read, cache creation','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(20,'refuse statuses and types the engine does not know','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(21,'the backlog: a sprint row of kind ''backlog'', the declined status, intake queues become backlogs','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(22,'proposals: changes the manager proposes and a person confirms (ADR-0022)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(23,'runs: the commit the task branch pointed at when the run finished','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(24,'runs: the session''s running cost, and each run''s cost as its own share','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(25,'definitions: a project''s own roles and workflows, every revision kept','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(26,'projects on the removed architect workflow go to the standard one','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(27,'workspace_definitions: the defaults every project starts from, editable','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(28,'engine_commands: steer_task, a running step interrupted to read guidance','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(29,'events: a record belongs to a run, a sprint or the project (ADR-0037)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(30,'runs: the record a step''s role declared and the step returned (ADR-0042)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(31,'holds: a user''s pause on a task, and blocks on a sprint or the workspace (ADR-0043)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(32,'tasks: the failures of a step''s own work, per step and model (ADR-0041)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(33,'tasks: the size label goes; complexity is dropped','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(34,'tasks: the documents a task rests on, with the commit each was named at','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(35,'human_gate_decisions: the version a decision was made on','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(36,'repair ledger/table drift: columns an older database lacks (was repaired at every open)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(37,'tasks: the labels a task carries','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(38,'tasks: the branch head a scoped step started from','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(39,'tasks: the files a freezing step froze, and what changed of them','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(40,'tasks: the uncommitted files a scoped step found when it started','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(41,'findings: what is found wrong, and a person''s decision on it (ADR-0045)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(42,'review_collections: a review''s small findings, collected once per task at its merge (ADR-0045)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(43,'runs.verdict_refused, and a review collecting only for a task''s first merge ever','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(44,'agent_task_filings: the tasks an agent''s signals filed, counted towards a task''s limit (ADR-0045 section 4)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(45,'findings: the escape log, what let a defect through and the check added (ADR-0045 section 5)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(46,'findings: missed_by may be caught_by_review; tasks.runs_pruned (FOR-159)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(47,'events are numbered per project in commit order: projects.event_seq, events.seq (ADR-0047 section 2)','2026-12-04T14:49:16.120837+00:00');
INSERT INTO "schema_migrations" VALUES(48,'whole numbers are 64-bit on Postgres as they are on SQLite (nothing changes here)','2026-12-04T14:49:16.120837+00:00');
CREATE TABLE sprints (
            id              TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id),
            title           TEXT NOT NULL,
            goal            TEXT,
            status          TEXT NOT NULL DEFAULT 'planned',
            order_index     INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT NOT NULL,
            started_at      TEXT,
            completed_at    TEXT
        , kind TEXT NOT NULL DEFAULT 'sprint');
INSERT INTO "sprints" VALUES('s1','p1','S',NULL,'active',0,'2026-12-04T14:49:16.192652Z',NULL,NULL,'sprint');
CREATE TABLE task_merges (
            event_id        TEXT PRIMARY KEY,
            project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            task_key        TEXT NOT NULL,
            merged_at       TEXT NOT NULL,
            sha             TEXT,
            target_before   TEXT
        );
INSERT INTO "task_merges" VALUES('e-merge','p1','P-1','2026-03-30T10:00:00Z','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb');
CREATE TABLE "tasks" (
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
        , completion_evidence_json TEXT NOT NULL DEFAULT '', executor_overrides_json TEXT NOT NULL DEFAULT '{}', task_key TEXT NOT NULL DEFAULT '', worktree_path TEXT, source_system TEXT, source_ref TEXT, source_url TEXT, reporter TEXT, paused_at TEXT, paused_by TEXT, pause_mode TEXT
            CHECK (pause_mode IS NULL OR pause_mode IN ('finish_step', 'now')), block_requested TEXT, step_failures TEXT NOT NULL DEFAULT '{}', rests_on_json TEXT NOT NULL DEFAULT '[]', labels_json TEXT NOT NULL DEFAULT '[]', step_start_step TEXT, step_start_head TEXT, frozen_json TEXT NOT NULL DEFAULT '{}', step_start_dirty TEXT, runs_pruned INTEGER NOT NULL DEFAULT 0);
INSERT INTO "tasks" VALUES('t1','s1','p1','T',NULL,'todo','feature',0,0,NULL,NULL,NULL,NULL,'human','[]',NULL,NULL,'{}','2026-12-04T14:49:16.192841Z',NULL,NULL,'','{}','P-1',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'{}','[]','[]',NULL,NULL,'{"commit": "", "files": [], "pins": {}, "step": "", "touched": []}',NULL,0);
CREATE TABLE workspace_definitions (
            kind            TEXT NOT NULL CHECK (kind IN ('role', 'workflow')),
            definition_id   TEXT NOT NULL,
            revision        INTEGER NOT NULL,
            body            TEXT NOT NULL,
            removed         INTEGER NOT NULL DEFAULT 0,
            changed_by      TEXT NOT NULL,
            changed_at      TEXT NOT NULL,
            PRIMARY KEY (kind, definition_id, revision)
        );
CREATE UNIQUE INDEX idx_sprints_active_project
        ON sprints(project_id) WHERE status = 'active';
CREATE INDEX idx_runs_task ON runs(task_id, created_at);
CREATE INDEX idx_runs_project ON runs(project_id, created_at);
CREATE INDEX idx_runs_project_completed
        ON runs(project_id, completed_at);
CREATE INDEX idx_leases_project_resource
        ON leases(project_id, resource_type, resource_id)
        WHERE status = 'active';
CREATE INDEX idx_leases_holder
        ON leases(holder_id)
        WHERE status = 'active';
CREATE INDEX idx_leases_expires
        ON leases(expires_at)
        WHERE status = 'active';
CREATE UNIQUE INDEX idx_leases_active_resource_unique
        ON leases(project_id, resource_type, resource_id)
        WHERE status = 'active';
CREATE INDEX idx_merge_waivers_task
        ON merge_waivers(task_id);
CREATE INDEX idx_meta_turns_project
        ON meta_turns(project_id, created_at);
CREATE INDEX idx_human_gate_decisions_task
        ON human_gate_decisions(task_id, workflow_step);
CREATE INDEX idx_decision_gates_project
        ON decision_gates(project_id, status);
CREATE UNIQUE INDEX idx_api_tokens_hash
        ON api_tokens(token_hash);
CREATE INDEX idx_api_tokens_project
        ON api_tokens(project_id, created_at);
CREATE UNIQUE INDEX idx_notification_destinations_name
        ON notification_destinations(project_id, name);
CREATE INDEX idx_notification_deliveries_due
        ON notification_deliveries(project_id, status, next_attempt_at);
CREATE UNIQUE INDEX idx_notification_deliveries_event
        ON notification_deliveries(destination_id, event_id)
        WHERE event_id IS NOT NULL;
CREATE TRIGGER sprints_status_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.status NOT IN ('planned', 'active', 'completed', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.status');
        END;
CREATE TRIGGER sprints_status_update_guard
        BEFORE UPDATE OF status ON sprints
        WHEN NEW.status NOT IN ('planned', 'active', 'completed', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.status');
        END;
CREATE TRIGGER runs_status_insert_guard
        BEFORE INSERT ON runs
        WHEN NEW.status NOT IN ('pending', 'running', 'completed', 'failed', 'killed', 'timeout')
        BEGIN
            SELECT RAISE(ABORT, 'invalid runs.status');
        END;
CREATE TRIGGER runs_status_update_guard
        BEFORE UPDATE OF status ON runs
        WHEN NEW.status NOT IN ('pending', 'running', 'completed', 'failed', 'killed', 'timeout')
        BEGIN
            SELECT RAISE(ABORT, 'invalid runs.status');
        END;
CREATE TRIGGER projects_autonomy_level_insert_guard
        BEFORE INSERT ON projects
        WHEN NEW.autonomy_level NOT IN ('directed', 'supervised', 'autonomous')
        BEGIN
            SELECT RAISE(ABORT, 'invalid projects.autonomy_level');
        END;
CREATE TRIGGER projects_autonomy_level_update_guard
        BEFORE UPDATE OF autonomy_level ON projects
        WHEN NEW.autonomy_level NOT IN ('directed', 'supervised', 'autonomous')
        BEGIN
            SELECT RAISE(ABORT, 'invalid projects.autonomy_level');
        END;
CREATE TRIGGER sprints_kind_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.kind NOT IN ('sprint', 'backlog')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.kind');
        END;
CREATE TRIGGER sprints_kind_update_guard
        BEFORE UPDATE OF kind ON sprints
        WHEN NEW.kind NOT IN ('sprint', 'backlog')
        BEGIN
            SELECT RAISE(ABORT, 'invalid sprints.kind');
        END;
CREATE TRIGGER sprints_backlog_status_insert_guard
        BEFORE INSERT ON sprints
        WHEN NEW.kind = 'backlog' AND NEW.status != 'planned'
        BEGIN
            SELECT RAISE(ABORT, 'a backlog cannot be active, completed or cancelled');
        END;
CREATE TRIGGER sprints_backlog_status_update_guard
        BEFORE UPDATE OF status, kind ON sprints
        WHEN NEW.kind = 'backlog' AND NEW.status != 'planned'
        BEGIN
            SELECT RAISE(ABORT, 'a backlog cannot be active, completed or cancelled');
        END;
CREATE UNIQUE INDEX idx_sprints_backlog_project
        ON sprints(project_id) WHERE kind = 'backlog';
CREATE INDEX idx_proposals_project
        ON proposals(project_id, created_at);
CREATE INDEX idx_proposals_turn
        ON proposals(turn_id) WHERE turn_id IS NOT NULL;
CREATE INDEX idx_engine_commands_project_status
        ON engine_commands(project_id, status, requested_at);
CREATE INDEX idx_events_run ON events(run_id, timestamp);
CREATE INDEX idx_events_project ON events(project_id, timestamp);
CREATE INDEX idx_events_type ON events(event_type, timestamp);
CREATE INDEX idx_events_task ON events(task_id, timestamp);
CREATE INDEX idx_events_sprint ON events(sprint_id, timestamp);
CREATE INDEX idx_tasks_project ON tasks(project_id);
CREATE INDEX idx_tasks_sprint ON tasks(sprint_id);
CREATE INDEX idx_tasks_task_key
        ON tasks(project_id, task_key);
CREATE UNIQUE INDEX idx_tasks_task_key_unique
        ON tasks(project_id, task_key) WHERE task_key <> '';
CREATE INDEX idx_tasks_source
        ON tasks(project_id, source_system, source_ref);
CREATE TRIGGER tasks_task_type_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.task_type NOT IN ('feature', 'fix', 'refactor', 'docs', 'spike', 'chore')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.task_type');
        END;
CREATE TRIGGER tasks_task_type_update_guard
        BEFORE UPDATE OF task_type ON tasks
        WHEN NEW.task_type NOT IN ('feature', 'fix', 'refactor', 'docs', 'spike', 'chore')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.task_type');
        END;
CREATE TRIGGER tasks_status_insert_guard
        BEFORE INSERT ON tasks
        WHEN NEW.status NOT IN
            ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled', 'declined')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;
CREATE TRIGGER tasks_status_update_guard
        BEFORE UPDATE OF status ON tasks
        WHEN NEW.status NOT IN
            ('triage', 'todo', 'in_progress', 'blocked', 'done', 'cancelled', 'declined')
        BEGIN
            SELECT RAISE(ABORT, 'invalid tasks.status');
        END;
CREATE INDEX idx_events_finding ON events(finding_id, timestamp);
CREATE INDEX idx_task_merges_task ON task_merges(project_id, task_key);
CREATE TRIGGER events_merge_records_task_merge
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
CREATE TRIGGER events_merge_records_task_merge_on_update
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
CREATE INDEX idx_review_collections_waiting
            ON review_collections(project_id) WHERE collected_at IS NULL AND failed_at IS NULL;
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
CREATE INDEX idx_agent_task_filings_task
            ON agent_task_filings(project_id, task_key);
CREATE INDEX idx_findings_project ON findings(project_id, created_at);
CREATE INDEX idx_findings_match ON findings(project_id, match_key);
CREATE INDEX idx_findings_task ON findings(project_id, task_key);
CREATE INDEX idx_findings_duplicate ON findings(duplicate_of);
CREATE INDEX idx_findings_found_task ON findings(project_id, found_task_key);
CREATE INDEX idx_findings_introduced
            ON findings(project_id, introduced_by);
CREATE UNIQUE INDEX idx_events_project_seq ON events(project_id, seq);
COMMIT;
