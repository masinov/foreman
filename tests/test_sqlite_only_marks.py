"""Each ``sqlite_only`` mark carries its reason, and the marked tests are the ones listed here.

A test marked ``sqlite_only`` is skipped when the suite runs on Postgres
(``FOREMAN_TEST_ENGINE=postgresql``): nobody runs it there. Sprint 74's review
found marks on tests that should have run on both (a trigger, a vocabulary, a
printed address), and the Postgres defects they hid (FOR-F35). So a mark names
why the test is about the SQLite file or its history (``tests/sqlite_reasons.py``),
and a new one is a line in ``ALLOWED`` below, which a review reads.

The tests are found by reading the source, not by collecting them, so the list
does not depend on the engine the suite runs on.
"""

from __future__ import annotations

import ast
from pathlib import Path

import sqlite_reasons as R

TESTS = Path(__file__).parent

ALLOWED = {
    "test_cli.py::ForemanCLISmokeTests::test_init_command_defaults_to_repo_local_db_when_db_is_omitted": R.REPO_LOCAL,
    "test_cli.py::ForemanCLISmokeTests::test_projects_command_can_discover_repo_local_db_from_nested_cwd": R.REPO_LOCAL,
    "test_cli.py::ForemanCLISmokeTests::test_projects_command_explicit_db_overrides_repo_local_discovery": R.REPO_LOCAL,
    "test_cli.py::ForemanCLISmokeTests::test_board_command_can_discover_repo_local_db_without_flag": R.REPO_LOCAL,
    "test_cli.py::ForemanCLISmokeTests::test_approve_command_can_discover_repo_local_db_without_flag": R.REPO_LOCAL,
    "test_escape_log_tightening.py::CaughtByReviewAndMigration46Tests::test_upgrade_from_45_keeps_findings_indexes_and_allows_caught_by_review": R.OLD_SCHEMA,
    "test_findings.py::MigrationFrom40Tests::test_a_database_at_schema_40_gains_findings_and_keeps_its_rows": R.OLD_SCHEMA,
    "test_findings.py::HoldsTheReporterLink::test_findings_are_read_by_the_task_they_were_found_at_through_an_index": R.CATALOG,
    "test_findings.py::TaskMergesMigrationTests::test_a_backfill_from_schema_40_with_and_without_commits": R.OLD_SCHEMA,
    "test_findings.py::TaskMergesMigrationTests::test_the_triggers_survive_every_later_migration": R.OLD_SCHEMA,
    "test_findings.py::ReviewDatabaseCopyKeepsItsOwnMergesTests::test_the_copy_holds_only_its_own_projects_merges": R.REVIEW_COPY,
    "test_findings.py::HoldsTheSchema::test_a_database_from_schema_40_ends_with_the_schema_of_a_new_one": R.OLD_SCHEMA,
    "test_findings.py::ADatabaseWhoseTasksHaveNoKeyYet::test_its_merges_are_filled_in_too": R.OLD_SCHEMA,
    "test_findings.py::HoldsAMergeRowHasNoLinkToItsTask::test_the_only_foreign_key_is_the_project": R.CATALOG,
    "test_gate_version.py::GateVersionTests::test_the_migration_leaves_older_decisions_open": R.OLD_SCHEMA,
    "test_holds.py::CarriedOverTests::test_a_standing_engine_pause_and_a_stopped_task_become_pauses": R.OLD_SCHEMA,
    "test_intake.py::ApiTokenStoreTests::test_only_the_hash_reaches_the_database_file": R.FILE_BYTES,
    "test_intake.py::IntakeMigrationTests::test_applies_cleanly_to_a_version_16_database": R.OLD_SCHEMA,
    "test_leases.py::MigrationTests::test_fresh_db_creates_leases_table": R.CATALOG,
    "test_leases.py::MigrationTests::test_leases_migration_upgrades_existing_db": R.OLD_SCHEMA,
    "test_migrations.py::FreshInstallTests::test_fresh_db_schema_migrations_table_exists": R.CATALOG,
    "test_migrations.py::FreshInstallTests::test_fresh_db_all_baseline_tables_exist": R.CATALOG,
    "test_migrations.py::FreshInstallTests::test_fresh_db_all_baseline_indexes_exist": R.CATALOG,
    "test_migrations.py::DropTaskComplexityTests::test_an_older_database_opens_without_the_column_and_keeps_its_rows": R.OLD_SCHEMA,
    "test_migrations.py::SchemaRepairTests::test_initialize_repairs_missing_completion_evidence_column": R.OLD_SCHEMA,
    "test_migrations.py::MetaAgentPersistenceMigrationTests::test_fresh_db_has_meta_tables": R.CATALOG,
    "test_migrations.py::MetaAgentPersistenceMigrationTests::test_existing_db_upgraded_adds_meta_tables": R.OLD_SCHEMA,
    "test_migrations.py::VocabularyGuardTests::test_a_row_that_already_holds_an_unknown_value_can_still_be_changed": R.DROPS_A_GUARD,
    "test_migrations.py::BacklogMigrationTests::test_the_schema_version_is_bumped_once": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_waiting_intake_work_is_in_the_backlog": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_started_and_finished_work_keeps_its_sprint": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_an_emptied_queue_is_removed_and_projects_without_one_get_no_backlog": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_the_backlog_is_not_listed_or_run_as_a_sprint": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_replaying_the_migration_changes_nothing": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_the_database_keeps_a_backlog_planned_and_one_per_project": R.OLD_SCHEMA,
    "test_migrations.py::BacklogMigrationTests::test_declined_is_a_task_status_the_database_accepts": R.OLD_SCHEMA,
    "test_migrations.py::SessionCostMigrationTests::test_each_run_keeps_its_own_share_and_the_total_it_reported": R.OLD_SCHEMA,
    "test_migrations.py::SessionCostMigrationTests::test_a_total_that_went_down_is_a_count_that_started_over": R.OLD_SCHEMA,
    "test_migrations.py::SessionCostMigrationTests::test_runs_it_does_not_understand_are_left_alone": R.OLD_SCHEMA,
    "test_migrations.py::SessionCostMigrationTests::test_the_store_reads_the_last_total_a_session_reported": R.OLD_SCHEMA,
    "test_migrations.py::ProposalMigrationTests::test_an_existing_database_gains_the_table_and_keeps_its_rows": R.OLD_SCHEMA,
    "test_migrations.py::ProposalMigrationTests::test_a_proposal_round_trips_and_its_state_is_guarded": R.OLD_SCHEMA,
    "test_notifications.py::NotificationMigrationTests::test_applies_cleanly_to_a_version_17_database": R.OLD_SCHEMA,
    "test_only_deploy_migrates.py::RefusedAtAnotherVersionTests::test_commands_refuse_and_change_nothing_in_both_directions": R.FILE_BYTES,
    "test_only_deploy_migrates.py::RefusedAtAnotherVersionTests::test_an_old_database_with_tables_but_no_ledger_is_refused": R.FILE_BYTES,
    "test_only_deploy_migrates.py::RefusedAtAnotherVersionTests::test_db_migrate_is_the_path_that_migrates": R.FILE_BYTES,
    "test_only_deploy_migrates.py::RefusedAtAnotherVersionTests::test_db_migrate_refuses_a_newer_database": R.FILE_BYTES,
    "test_only_deploy_migrates.py::ReviewDatabaseCopyTests::test_the_copy_keeps_only_the_project_and_drops_credentials_and_chat": R.REVIEW_COPY,
    "test_postgres_schema.py::*": R.SCHEMA_COMPARISON,
    "test_review_collecting_first_merge.py::AMergeBeforeTheUpgrade::test_a_database_at_schema_42_with_an_earlier_merge": R.OLD_SCHEMA,
    "test_review_database_copy.py::test_a_sqlite_review_never_touches_docker": R.SQLITE_STORE,
    "test_run_retention.py::Migration2IndexTests::test_idx_runs_project_completed_exists": R.CATALOG,
    "test_schema_deploy_step.py::DriftMigrationTests::test_each_missing_column_is_added_by_the_migration_only": R.OLD_SCHEMA,
    "test_schema_deploy_step.py::DriftMigrationTests::test_initializing_a_store_at_the_latest_version_repairs_nothing": R.OLD_SCHEMA,
    "test_sprint_and_project_records.py::MovingOldRecordsTests::test_sprint_records_go_to_their_sprint": R.OLD_SCHEMA,
    "test_sprint_and_project_records.py::MovingOldRecordsTests::test_project_records_lose_their_run_and_task": R.OLD_SCHEMA,
    "test_sprint_and_project_records.py::MovingOldRecordsTests::test_made_up_runs_left_empty_are_deleted": R.OLD_SCHEMA,
    "test_store_safety.py::ConnectionSafetyTests::test_file_store_uses_wal_and_a_real_busy_timeout": R.PRAGMA,
    "test_store_safety.py::ConnectionSafetyTests::test_memory_store_skips_wal": R.PRAGMA,
    "test_store_safety.py::ConnectionSafetyTests::test_hot_writes_retry_while_another_process_holds_the_lock": R.PRAGMA,
    "test_store_safety.py::ConnectionSafetyTests::test_writes_that_hold_their_own_transaction_wait_out_a_lock_too": R.PRAGMA,
    "test_store_safety.py::ConnectionSafetyTests::test_hot_write_fails_clearly_when_retries_are_exhausted": R.PRAGMA,
    "test_store_safety.py::MigrationSafetyTests::test_failed_migration_is_rolled_back_atomically": R.MIGRATION_HISTORY,
    "test_store_safety.py::MigrationSafetyTests::test_legacy_v13_database_upgrades_with_decisions_and_unique_keys": R.MIGRATION_HISTORY,
}


def _is_mark(node: ast.expr) -> bool:
    return "sqlite_only" in ast.unparse(node)


def marked_tests() -> dict[str, ast.expr | None]:
    """``file::Class::test`` (or ``file::*`` for a module's ``pytestmark``) and the mark's reason expression."""

    found: dict[str, ast.expr | None] = {}
    for path in sorted(TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))

        def walk(node: ast.AST, prefix: str) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    for decorator in child.decorator_list:
                        if _is_mark(decorator):
                            call = decorator if isinstance(decorator, ast.Call) else None
                            found[f"{path.name}::{prefix}{child.name}"] = (
                                call.args[0] if call is not None and call.args else None
                            )
                    if isinstance(child, ast.ClassDef):
                        walk(child, f"{prefix}{child.name}::")

        walk(tree, "")
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                getattr(target, "id", "") == "pytestmark" for target in node.targets
            ) and _is_mark(node.value):
                call = node.value if isinstance(node.value, ast.Call) else None
                found[f"{path.name}::*"] = call.args[0] if call is not None and call.args else None
    return found


def test_the_marked_tests_are_the_listed_ones() -> None:
    marked = set(marked_tests())
    assert marked - set(ALLOWED) == set(), (
        "marked sqlite_only and not listed: a test that is not about the SQLite file or its "
        "history runs on both engines; add it to ALLOWED only with its reason"
    )
    assert set(ALLOWED) - marked == set(), "listed, but no longer marked: take it off the list"


def test_each_mark_names_its_reason_and_it_is_the_listed_one() -> None:
    names = {text: name for name, text in R.REASONS.items()}
    for test, reason in marked_tests().items():
        assert isinstance(reason, ast.Name) and reason.id in R.REASONS, (
            f"{test}: give the mark one of the reasons of tests/sqlite_reasons.py"
        )
        assert R.REASONS[reason.id] == ALLOWED[test], f"{test}: its listed reason is another one"
    assert len(names) == len(R.REASONS), "two reasons with the same words"


def test_a_reason_says_something() -> None:
    for name, text in R.REASONS.items():
        assert len(text) >= 30, name
