"""Which task or person made a resource and how to remove it (ADR-0051 decision 9, FOR-366)."""

from __future__ import annotations

import json

import pytest

from foreman.cli import main
from foreman.domain.written_secrets import is_secret_reference, written_secret
from foreman.mutations import MutationError, Mutations, NotAllowed, resources, workers
from foreman.services import Services
from foreman.services import resources as resource_reads
from foreman.store import ForemanStore
from foreman.store.postgres_migrations import POSTGRES_MIGRATIONS
from tests.test_resources import BASE, _client, _person, _project, _task

REMOVE = "terraform destroy -target staging"


def _shown(capsys, *arguments: str) -> dict:
    capsys.readouterr()
    assert main([*arguments, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_a_resource_says_which_task_made_it_and_how_to_remove_it(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store)
        _task(store, alpha, "ALP-1", "develop")
    at = ["--project", alpha.id, "--db", database]
    assert main([
        "resource", "add", "bucket", "--made-by-task", "alp-1", "--remove-how", REMOVE, *at,
    ]) == 0  # fmt: skip
    out = capsys.readouterr().out
    assert f"Made by: task ALP-1\nHow to remove it: {REMOVE}\n" in out

    assert main(["resource", "list", *at]) == 0
    assert f"| recorded only | made by: task ALP-1 | to remove it: {REMOVE}" in capsys.readouterr().out
    assert main(["resource", "show", "bucket", *at]) == 0
    assert f"Made by: task ALP-1\nHow to remove it: {REMOVE}\n" in capsys.readouterr().out
    shown = _shown(capsys, "resource", "show", "bucket", *at)["resource"]
    assert shown["made_by"] == {
        "kind": "task", "task_id": "t-ALP-1", "task_key": "ALP-1", "task_title": "Secret title of ALP-1",
        "project_id": alpha.id, "task_exists": True, "another_project": False, "words": "task ALP-1",
    }  # fmt: skip
    assert (shown["remove_how"], shown["remove_how_words"]) == (REMOVE, REMOVE)
    assert (shown["changed_by"], shown["changed_at"]) == (None, None)


def test_without_a_task_whoever_records_it_made_it(database: str, capsys, monkeypatch) -> None:
    monkeypatch.setattr("foreman.cli.resources.acting_name", lambda store: "ana")
    with ForemanStore(database) as store:
        store.initialize()
    assert main(["resource", "add", "staging", "--db", database]) == 0
    assert "Made by: ana\nHow to remove it: not recorded\n" in capsys.readouterr().out
    made_by = _shown(capsys, "resource", "show", "staging", "--db", database)["resource"]["made_by"]
    assert (made_by["kind"], made_by["words"], made_by["task_key"]) == ("person", "ana", None)


def test_both_are_corrected_later_and_the_change_is_recorded(database: str, capsys, monkeypatch) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _task(store, _project(store), "ALP-1", "develop")
        resources.add_resource(store, "staging", host_level=True, actor="ana")
        workers.add_worker(store, name="box", resources=[("gpu", 1)])
    monkeypatch.setattr("foreman.cli.resources.acting_name", lambda store: "bob")
    db = ["--db", database]
    assert main(["resource", "change", "staging", "--made-by-task", "ALP-1", *db]) == 0
    assert "Resource changed" in capsys.readouterr().out
    assert main(["resource", "change", "staging", "--remove-how", "Ask Ana", *db]) == 0
    shown = _shown(capsys, "resource", "show", "staging", *db)["resource"]
    # Each change leaves the other as it was, and who added it.
    assert (shown["made_by"]["task_key"], shown["remove_how"]) == ("ALP-1", "Ask Ana")
    assert (shown["created_by"], shown["changed_by"]) == ("ana", "bob") and shown["changed_at"]
    assert main(["resource", "show", "staging", *db]) == 0
    assert "Last changed by bob at " in capsys.readouterr().out

    assert main(["resource", "change", "staging", "--made-by-me", "--remove-how", "", *db]) == 0
    shown = _shown(capsys, "resource", "show", "staging", *db)["resource"]
    assert (shown["made_by"]["kind"], shown["made_by"]["words"]) == ("person", "bob")
    assert (shown["remove_how"], shown["remove_how_words"]) == (None, "not recorded")

    # A worker's too; and its other change is recorded the same way.
    assert main(["resource", "change", "gpu", "--worker", "box", "--remove-how", "Unplug it", *db]) == 0
    with ForemanStore(database) as store:
        resources.set_worker_resources(store, "box", holders=[("gpu", 2)], host_level=True, actor="eve")
        gpu = store.resources_named("gpu")[0]
        assert (gpu.remove_how, gpu.holders, gpu.changed_by) == ("Unplug it", 2, "eve")


def test_what_cannot_be_changed_is_refused(database: str, capsys) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada, bob = _person(store, "ada"), _person(store, "bob")
        alpha, beta = _project(store, by=ada), _project(store, "Beta")
        Mutations(store, via="tests", person=ada).add_member(alpha, "bob")
        _task(store, beta, "BET-1", "develop")
        resources.add_resource(store, "staging", host_level=True)
        resources.add_resource(store, "bucket", project_id=alpha.id)

        def change(name: str, **given):
            return resources.change_resource(store, name, **{"remove_how": "x", **given})

        with pytest.raises(NotAllowed, match="owner"):
            change("bucket", project_id=alpha.id, person=bob)
        with pytest.raises(NotAllowed, match="host-level"):
            change("staging", person=ada)
        with pytest.raises(NotAllowed, match="administrator"):
            change("staging", person=ada, host_level=True)
        with pytest.raises(NotAllowed, match="a project cannot change it"):
            change("staging", project_id=alpha.id, person=ada)
        with pytest.raises(MutationError, match="Foreman's own"):
            change("merge", project_id=alpha.id)
        with pytest.raises(MutationError, match="has no resource named nothing"):
            change("nothing", project_id=alpha.id)
        with pytest.raises(MutationError, match="Nothing to change"):
            change("bucket", project_id=alpha.id, remove_how=None)
        # By key or id, a task of a project the person is not in is not said to exist.
        for ref in ("BET-1", "t-BET-1", "BET-9"):
            with pytest.raises(MutationError, match=f"There is no task '{ref}'"):
                change("bucket", project_id=alpha.id, person=ada, made_by_task=ref)
        bucket = store.find_resource("bucket", project_id=alpha.id)
        assert (bucket.remove_how, bucket.made_by_task, bucket.changed_at) == ("", None, None)
    assert main(["resource", "add", "x", "--made-by-task", "NO-1", "--db", database]) == 1
    assert "There is no task 'NO-1'" in capsys.readouterr().err
    with ForemanStore(database) as store:
        assert store.resources_named("x") == []


def test_a_key_of_two_projects_is_the_resource_s_own_project_s(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        alpha, beta = _project(store), _project(store, "Beta")
        for project, task_id in ((alpha, "a"), (beta, "b")):
            task = _task(store, project, f"K-{task_id}", "develop")
            store._connection.execute("UPDATE tasks SET task_key = 'SAME-1' WHERE id = %s", (task.id,))
        store._connection.commit()
        made = resources.add_resource(store, "bucket", project_id=beta.id, made_by_task="SAME-1")
        assert made.made_by_task.task_id == "t-K-b"
        with pytest.raises(MutationError, match="in several projects"):
            resources.add_resource(store, "staging", made_by_task="SAME-1", host_level=True)


@pytest.mark.parametrize(
    "text",
    [
        "PGPASSWORD=hunter2 dropdb staging",
        "log in with password: hunter2 and delete it",
        "dropdb --password hunter2 staging",
        "curl -X DELETE -H 'Authorization: Bearer abc123' https://x.example",
        'curl -H "X-Api-Key: abc" https://x.example',
        "curl -X DELETE 'https://x.example/bucket?token=abc&id=3'",
        "curl -u ana:hunter2 -X DELETE https://x.example",
        "psql postgresql://ana:hunter2@db/x -c 'DROP DATABASE staging'",
        '{"secret": "two words"}',
        "use sk-live-a-real-secret",
        "DB_PASS=hunter2 ./drop.sh",
        "sshpass -p hunter2 ssh box rm -r /data",
        "mysql -u root -phunter2 -e 'DROP DATABASE staging'",
        "curl -X DELETE https://x.example -H 'Bearer hunter2'",
    ],
)
def test_a_secret_written_out_is_refused(database: str, capsys, text: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        resources.add_resource(store, "staging", host_level=True)
    for command in (["add", "other"], ["change", "staging"]):
        assert main(["resource", *command, "--remove-how", text, "--db", database]) == 1
        err = capsys.readouterr().err
        # The refusal does not repeat the secret.
        assert "by reference only" in err and "hunter2" not in err
    with ForemanStore(database) as store:
        assert [(r.name, r.remove_how) for r in store.list_resources()] == [("staging", "")]


@pytest.mark.parametrize(
    "text",
    [
        "aws s3 rb s3://alpha --force",
        "Ask Ana; the token is in the vault",
        "PGPASSWORD=$PGPASSWORD dropdb staging",
        "dropdb --password env:STAGING_PASSWORD staging",
        "log in with secret: vault:kv/staging, then delete it",
        'curl -H "Authorization: Bearer $TOKEN" -X DELETE https://x.example',
        "tool rm --token $(cat /run/token) staging",
        "tool rm --token-file /run/token staging",
        "kubectl delete secret staging-token",
        "aws secretsmanager delete-secret --secret-id staging",
        "psql postgresql://ana@db:5432/x -c 'DROP DATABASE staging'",
        "docker exec -u 1000:1000 box rm /data",
        # Ordinary words after a secret's name.
        "delete the secret: it is unused",
        "ask for the password: Ana has it",
        "the token: GitHub made it, revoke it there",
        "the credentials: they’re in the vault",
        "Bearer tokens are revoked in the console",
        # Its form is a reference's, so it is taken as one (docs/guide/resources.md).
        "password=http:abc",
        # Not a password's options, or no value given.
        "BYPASS=1 make clean",
        "sshpass -e ssh -p 22 box rm -r /data",
        "sshpass -p $BOX_PASSWORD ssh box rm -r /data",
        "mysql -u root -p staging -e 'DROP DATABASE staging'",
        "mysql -p$DB_PASS -e 'DROP DATABASE staging'",
        "curl -H 'Bearer $TOKEN' -X DELETE https://x.example",
        # What the check cannot tell.
        "log in as ana with hunter2",
        "password: swordfish then delete it",
    ],
)
def test_a_reference_a_variable_and_plain_words_are_taken(text: str) -> None:
    assert written_secret(text) is None


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("DB_PASS=x", "what follows `DB_PASS`"),
        ("pass: x", "what follows `pass`"),
        ("sshpass -p x", "what follows `-p`"),
        ("sshpass -v -px ssh box", "what follows `-p`"),
        ("mysql -px", "what follows `-p`"),
        ("mysqldump -u root \\\n  -p'x' staging", "what follows `-p`"),
        ("Bearer x", "what follows `Bearer`"),
        ("Authorization: Bearer x", "what follows `Bearer`"),
        ("Authorization: Basic x", "what follows `authorization`"),
        ("curl -u ana:x https://x.example", "what follows `-u`"),
        ("postgresql://ana:x@db/y", "the login in an address"),
        ("use sk-live-a-real-secret", "a token of a well known shape"),
        # One word alone, one with a digit, letters of mixed case, and a line that ends after it.
        ("password: swordfish", "what follows `password`"),
        ("password: hunter2 and delete it", "what follows `password`"),
        ("the token: aBcDeFgH and delete it", "what follows `token`"),
        ("password: swordfish\nthen delete it", "what follows `password`"),
        ("PGPASSWORD=swordfish dropdb staging", "what follows `PGPASSWORD`"),
        # Plain words first do not hide a value after them.
        ("the secret: it is unused; password: x", "what follows `password`"),
        # What reads as a name here is a part of the value.
        ("tool --password hunter2-token=x", "what follows `--password`"),
    ],
)
def test_a_refusal_names_the_word_before_the_value(text: str, where: str) -> None:
    assert (written_secret(text) or "").lower() == where.lower()


@pytest.mark.parametrize("name", ["password", "secret", "credential", "credentials", "token", "api-key"])
def test_a_secret_s_name_is_not_a_place_it_is_kept(name: str) -> None:
    assert not is_secret_reference(f"{name}:hunter2")
    assert is_secret_reference("vault:kv/staging") and is_secret_reference("pass:staging/db")


def test_how_to_remove_it_keeps_its_lines(database: str, capsys) -> None:
    text = "dropdb staging\n\n  dropuser staging\nAsk Ana"
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store)
        _task(store, alpha, "ALP-1", "develop")
        resources.add_resource(store, "bucket", project_id=alpha.id, made_by_task="ALP-1", remove_how=text)
    at = ["--db", database]
    assert main(["resource", "list", "--project", alpha.id, *at]) == 0
    assert "| to remove it: dropdb staging\n    \n      dropuser staging\n    Ask Ana\n" in capsys.readouterr().out
    for command in (["resource", "show", "bucket", "--project", alpha.id], ["task", "show", "ALP-1"]):
        assert main([*command, *at]) == 0
        assert "emove it: dropdb staging\n  \n    dropuser staging\n  Ask Ana\n" in capsys.readouterr().out


def test_a_task_of_another_project_is_not_named(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        ada = _person(store, "ada")
        _person(store, "root", administrator=True)
        alpha, beta = _project(store, by=ada), _project(store, "Beta")
        task = _task(store, beta, "BET-1", "develop")
        resources.add_resource(store, "staging", made_by_task="BET-1", remove_how=REMOVE, host_level=True)
        resources.use_server_resource(store, "staging", alpha.id)
        resources.add_resource(store, "bucket", project_id=alpha.id, made_by_task="BET-1", remove_how="secret way")

        # And the task's own project is not told of a resource of another.
        made = Services(store).tasks.get_task(task.id)["resources_made"]
        assert [(m["name"], m["another_project"], m["in_project"]) for m in made] == [
            ("staging", False, False), (None, True, False),
        ]  # fmt: skip
        assert "bucket" not in json.dumps(made) and "secret way" not in json.dumps(made)

    owner = _client(database, "ada")
    listing = owner.get(f"{BASE}/projects/{alpha.id}/resources").json()
    one = owner.get(f"{BASE}/projects/{alpha.id}/resources/staging").json()["resource"]
    for read in (listing["uses"][0], next(r for r in listing["resources"] if r["name"] == "bucket"), one):
        assert read["made_by"]["words"] == "a task of another project"
        assert read["made_by"]["another_project"] is True
        assert "BET" not in json.dumps(read) and beta.id not in json.dumps(read["made_by"])
    assert one["remove_how"] == REMOVE
    everything = _client(database, "root").get(f"{BASE}/resources/staging").json()["resource"]
    assert everything["made_by"]["task_key"] == "BET-1"


@pytest.mark.parametrize("status", ["in_progress", "done", "cancelled"])
def test_a_task_lists_what_it_made_that_is_still_recorded(database: str, capsys, status: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store)
        task = _task(store, alpha, "ALP-1", "develop")
        for name in ("bucket", "gone"):
            resources.add_resource(store, name, project_id=alpha.id, made_by_task="ALP-1", remove_how=REMOVE)
        resources.add_resource(store, "other", project_id=alpha.id, actor="ana")
        resources.remove_resource(store, "gone", project_id=alpha.id)
        store._connection.execute("UPDATE tasks SET status = %s WHERE id = %s", (status, task.id))
        store._connection.commit()
        _person(store, "root", administrator=True)

    assert main(["task", "show", "ALP-1", "--db", database]) == 0
    out = capsys.readouterr().out
    assert f"Resource it made: bucket at the project | to remove it: {REMOVE}\n" in out
    assert out.count("Resource it made") == 1
    from_cli = _shown(capsys, "task", "show", "ALP-1", "--db", database)["task"]["resources_made"]
    from_api = _client(database, "root").get(f"{BASE}/tasks/{task.id}").json()["resources_made"]
    assert from_api == from_cli
    assert [(made["name"], made["remove_how"], made["in_project"]) for made in from_api] == [("bucket", REMOVE, True)]


def test_a_deleted_task_leaves_the_record_whole(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        alpha = _project(store)
        task = _task(store, alpha, "ALP-1", "develop")
        resources.add_resource(store, "bucket", project_id=alpha.id, made_by_task="ALP-1", remove_how=REMOVE)
        store.delete_task(task.id)

        def made_by() -> dict:
            return resource_reads.show_resource(store, "bucket", project_id=alpha.id)["resource"]["made_by"]

        assert (made_by()["words"], made_by()["task_exists"]) == ("task ALP-1, no longer there", False)
        # A new task with the id of the deleted one did not make it.
        task.task_key, task.title = "ALP-2", "Another"
        store.save_task(task)
        assert (made_by()["task_key"], made_by()["task_title"], made_by()["task_exists"]) == ("ALP-1", None, False)
        assert Services(store).tasks.get_task(task.id)["resources_made"] == []


def test_a_resource_of_before_the_migration_is_not_known(database: str, capsys) -> None:
    [(_, _, sql)] = [migration for migration in POSTGRES_MIGRATIONS if migration[0] == 82]
    statements = [line for line in sql.splitlines() if line and not line.startswith("--")]
    assert statements and all(line.startswith("ALTER TABLE resources ADD COLUMN ") for line in statements)
    with ForemanStore(database) as store:
        store.migrate([migration for migration in POSTGRES_MIGRATIONS if migration[0] < 82])
        store._connection.execute(
            "INSERT INTO resources (id, name, place, decided_by, created_by, created_at) "
            "VALUES ('r-old', 'old', 'server', 'nobody', 'ana', now())"
        )
        store._connection.commit()
        store.migrate()
    shown = _shown(capsys, "resource", "show", "old", "--db", database)["resource"]
    assert (shown["made_by"]["kind"], shown["made_by"]["words"]) == ("unknown", "not known")
    assert (shown["remove_how"], shown["remove_how_words"]) == (None, "not recorded")
    assert main(["resource", "show", "old", "--db", database]) == 0
    assert "Made by: not known\nHow to remove it: not recorded\n" in capsys.readouterr().out
    assert main(["resource", "list", "--db", database]) == 0
    assert "made by: not known | to remove it: not recorded" in capsys.readouterr().out
