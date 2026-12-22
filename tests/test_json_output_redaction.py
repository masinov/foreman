"""A command's ``--json`` is one valid document with no password in it, whatever its texts hold (FOR-330).

An address is redacted inside the string that holds it, as that string reads:
not in the encoded document, where the match took the backslash of an escaped
quote after the address (so the quote ended the string), and where the ``\\n``
before an address hid it from the redaction.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from foreman.cli import main
from foreman.cli.common import print_json
from foreman.domain.models import Event, Run, Task, utc_now_text
from resume_support import make_store_project

PW = "Zq9Vx7Lm"
ADDRESS = f"postgresql://u:{PW}@h:5432/db"
SHOWN = "postgresql://u:***@h:5432/db"
REPORTED = f'{{"env": "FOREMAN_TEST_POSTGRES_URL=postgresql://u:{PW}%zz@h/db", "x": 1}}'


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        # The report's: a preview that holds JSON, with an address libpq cannot read in it.
        (REPORTED, '{"env": "FOREMAN_TEST_POSTGRES_URL=postgresql://***", "x": 1}'),
        ("FOREMAN_TEST_POSTGRES_URL=postgresql://***", None),
        (f"URL={ADDRESS}", f"URL={SHOWN}"),
        (f'export URL="{ADDRESS}"', f'export URL="{SHOWN}"'),
        (f"first\n{ADDRESS}\nlast \\ line", f"first\n{SHOWN}\nlast \\ line"),
        (f'postgresql://u:{PW}"{PW}\\{PW}@h/db', None),
        (f"postgresql://u:{PW}%zz@h/db", "postgresql://***"),
        ("postgresql://\ud800 \x00 é", None),
    ],
)
def test_a_document_stays_valid_and_only_the_address_in_a_string_changes(text, shown, capsys) -> None:
    print_json({"preview": text, ADDRESS: [text, 1, None], "path": Path("a/b"), "next": 'say "hi"'})
    out = capsys.readouterr().out
    assert PW not in out
    document = json.loads(out)
    assert list(document) == ["preview", SHOWN, "path", "next"]
    assert document[SHOWN] == [document["preview"], 1, None]
    assert (document["path"], document["next"]) == ("a/b", 'say "hi"')
    if shown is not None:
        assert document["preview"] == shown


def test_a_document_with_no_address_is_printed_as_it_is_encoded(capsys) -> None:
    payload = {"a": 'x "y" \\ é\n', "b": [1.5, True, None, {}], "url": "https://h/a?b=c"}
    print_json(payload)
    assert capsys.readouterr().out == json.dumps(payload, indent=2) + "\n"


def test_task_show_json_is_valid_when_an_events_preview_holds_an_address(
    tmp_path: Path, database: str, capsys
) -> None:
    store, project, sprint, _ = make_store_project(tmp_path, database)
    address, now = str(store.location), utc_now_text()
    task = Task(
        id="task-1", sprint_id=sprint.id, project_id=project.id, title="A task", task_type="fix", created_at=now
    )
    store.save_task(task)
    store.save_run(
        Run(
            id="run-1", task_id=task.id, project_id=project.id, role_id="developer", workflow_step="develop",
            agent_backend="claude_code", status="completed", started_at=now, created_at=now, completed_at=now,
        )
    )
    previews = [REPORTED, f"env:\n{ADDRESS}"]
    for number, preview in enumerate(previews):
        store.save_event(
            Event(
                id=f"ev-{number}", run_id="run-1", task_id=task.id, project_id=project.id,
                event_type="agent.tool_result", timestamp=now, payload={"preview": preview, "tool": "Bash"},
            )
        )
    store.close()

    capsys.readouterr()
    assert main(["task", "show", task.id, "--json", "--db", address]) == 0
    out = capsys.readouterr().out
    assert PW not in out
    shown = {event["id"]: event["payload"] for event in json.loads(out)["events"]}
    assert shown["ev-0"]["tool"] == shown["ev-1"]["tool"] == "Bash"
    assert shown["ev-0"]["preview"] == REPORTED.replace(f"u:{PW}%zz@h/db", "***")
    assert shown["ev-1"]["preview"] == f"env:\n{SHOWN}"
