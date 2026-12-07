"""The systemd user units `foreman service install` writes (ADR-0043, supervisor).

Nothing here installs a unit: every file goes to a temporary directory and
``systemctl`` is never run, only a recorder in its place.
"""

from __future__ import annotations

import argparse
import configparser
import shutil
import subprocess
from pathlib import Path

import pytest

from foreman.cli.common import EXIT_SCHEMA_REFUSED
from foreman.cli.parser import build_parser
from foreman.cli import service
from foreman.cli.service import handle_service_install
from foreman.domain import service_units as su
from foreman.domain.models import Project
from foreman.engine.lock import DEFAULT_LEASE_DURATION_SECONDS
from foreman.store import ForemanStore


def _setup(tmp_path: Path, **overrides) -> su.ServiceSetup:
    values = dict(
        program=Path("/opt/foreman/venv/bin/foreman"),
        working_dir=Path("/srv/foreman"),
        env_file=Path("/home/ana/.config/foreman/server.env"),
    )
    values.update(overrides)
    return su.ServiceSetup(**values)


@pytest.fixture(autouse=True)
def _no_systemd_and_no_shell(monkeypatch, tmp_path):
    """No test asks the real systemd anything, and none finds this machine's agent programs."""

    def refuse():
        raise AssertionError("a test asked the real systemd which units are running")

    monkeypatch.setattr(service, "_running_units", refuse)
    monkeypatch.setattr(service.shutil, "which", lambda name: None)


def _parse(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string("\n".join(line for line in text.splitlines() if not line.startswith("#")))
    return parser


# ── unit content ──────────────────────────────────────────────────────────


def test_the_engine_template_serves_its_instance_and_restarts_after_any_exit(tmp_path):
    unit = _parse(su.engine_unit_text(_setup(tmp_path)))
    service = unit["Service"]
    assert service["ExecStart"] == "/opt/foreman/venv/bin/foreman serve %i"
    assert service["Restart"] == "always"
    assert service["WorkingDirectory"] == "/srv/foreman"
    assert unit["Install"]["WantedBy"] == "default.target"
    assert "%i" in unit["Unit"]["Description"]


def test_the_dashboard_unit_runs_the_dashboard_with_its_bind(tmp_path):
    plain = _parse(su.dashboard_unit_text(_setup(tmp_path)))["Service"]
    assert plain["ExecStart"] == "/opt/foreman/venv/bin/foreman dashboard"
    assert plain["Restart"] in {"always", "on-failure"}
    bound = _parse(su.dashboard_unit_text(_setup(tmp_path, host="0.0.0.0", port=8080)))["Service"]
    assert bound["ExecStart"] == "/opt/foreman/venv/bin/foreman dashboard --host 0.0.0.0 --port 8080"


def test_both_units_log_to_the_journal_and_read_the_server_environment_file(tmp_path):
    for name, text in su.unit_texts(_setup(tmp_path)).items():
        service = _parse(text)["Service"]
        assert service["StandardOutput"] == "journal", name
        assert service["StandardError"] == "journal", name
        # '-': a missing file is not an error.
        assert service["EnvironmentFile"] == "-/home/ana/.config/foreman/server.env", name
        assert service["Environment"] == (
            '"PATH=/opt/foreman/venv/bin:%h/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"'
        ), name
        assert text.startswith(su.MARKER + "\n"), name


def test_stopping_an_engine_signals_the_engine_alone_so_it_settles_its_step(tmp_path):
    # `foreman serve` on SIGTERM ends its agents, settles the run as killed and
    # exits 0, as `foreman engine shutdown` does. systemd must not signal the
    # agents at the same moment (control-group) nor kill the engine first.
    service = _parse(su.engine_unit_text(_setup(tmp_path)))["Service"]
    assert service["KillMode"] == "mixed"
    assert service["KillSignal"] == "SIGTERM"
    assert float(service["TimeoutStopSec"]) >= 30


def test_no_outage_is_long_enough_for_systemd_to_give_up(tmp_path):
    # A database down at boot, or another engine holding the project's lock
    # (a dead one's lease alone lasts DEFAULT_LEASE_DURATION_SECONDS), fails
    # every start until it passes: no count of failed starts ends the unit.
    assert DEFAULT_LEASE_DURATION_SECONDS > 0
    for name, text in su.unit_texts(_setup(tmp_path)).items():
        unit = _parse(text)
        assert unit["Unit"]["StartLimitIntervalSec"] == "0", name
        assert "StartLimitBurst" not in unit["Unit"], name
        assert unit["Service"]["Restart"] == "always", name
        # A fault that never passes starts the program once a minute at most,
        # and nothing here needs a newer systemd than the oldest that reads units.
        assert float(unit["Service"]["RestartSec"]) >= 60, name
        assert "RestartSteps" not in unit["Service"], name


def test_a_refused_schema_is_not_restarted(tmp_path):
    assert su.SCHEMA_REFUSED_STATUS == EXIT_SCHEMA_REFUSED
    for name, text in su.unit_texts(_setup(tmp_path)).items():
        codes = _parse(text)["Service"]["RestartPreventExitStatus"].split()
        assert str(EXIT_SCHEMA_REFUSED) in codes, name


def test_what_systemd_would_expand_is_escaped(tmp_path):
    setup = _setup(
        tmp_path,
        program=Path("/home/ana/my tools/100%/foreman"),
        working_dir=Path("/srv/50%"),
        env_file=Path("/home/ana/%h.env"),
    )
    service = _parse(su.engine_unit_text(setup))["Service"]
    assert service["ExecStart"] == '"/home/ana/my tools/100%%/foreman" serve %i'
    assert service["WorkingDirectory"] == "/srv/50%%"
    assert service["Environment"].startswith('"PATH=/home/ana/my tools/100%%:%h/.local/bin:')
    quote = _parse(su.engine_unit_text(_setup(tmp_path, program=Path('/a"b/$c/foreman'))))["Service"]
    assert quote["Environment"].startswith('"PATH=/a\\"b/$c:%h/.local/bin:')
    assert service["EnvironmentFile"] == "-/home/ana/%%h.env"
    dollar = _parse(su.dashboard_unit_text(_setup(tmp_path, program=Path("/x/$HOME/foreman"))))
    assert dollar["Service"]["ExecStart"] == '"/x/$$HOME/foreman" dashboard'


def test_a_line_break_cannot_reach_a_unit(tmp_path):
    with pytest.raises(su.ServiceUnitError):
        su.engine_unit_text(_setup(tmp_path, working_dir=Path("/srv/a\nExecStartPre=/bin/evil")))


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not here")
def test_systemd_reads_the_units_without_a_complaint(tmp_path):
    program = tmp_path / "bin" / "foreman"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    setup = _setup(tmp_path, program=program, working_dir=tmp_path, env_file=tmp_path / "server.env")
    units = tmp_path / "units"
    units.mkdir()
    (units / su.DASHBOARD_UNIT).write_text(su.dashboard_unit_text(setup))
    (units / "foreman-engine@demo.service").write_text(su.engine_unit_text(setup))
    done = subprocess.run(
        ["systemd-analyze", "--user", "verify", "./foreman-dashboard.service", "./foreman-engine@demo.service"],
        cwd=units,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 and any(
        reason in done.stderr for reason in ("Failed to connect", "Read-only file system", "Permission denied")
    ):
        pytest.skip("no user manager to verify against here: " + done.stderr.strip().splitlines()[-1])
    assert done.returncode == 0, done.stderr
    assert "foreman-" not in done.stderr, done.stderr


# ── paths and project names ─────────────────────────────────────────────


def test_units_go_to_the_user_unit_directory_and_the_environment_beside_the_database_config():
    environ = {"XDG_CONFIG_HOME": "/home/ana/conf"}
    assert su.unit_directory(environ) == Path("/home/ana/conf/systemd/user")
    assert su.env_file_path(environ) == Path("/home/ana/conf/foreman/server.env")
    home = Path.home()
    assert su.unit_directory({}) == home / ".config" / "systemd" / "user"
    assert su.env_file_path({}) == home / ".config" / "foreman" / "server.env"


@pytest.mark.parametrize("project", ["foreman", "assay-project", "proj_2", "a.b", "x:y"])
def test_a_project_names_its_engine_instance_as_written(project):
    assert su.engine_unit(project) == f"foreman-engine@{project}.service"


@pytest.mark.parametrize("project", ["", "-x", ".x", "a b", "a/b", "a\\b", "über", "a@b", "a\nb"])
def test_a_project_id_systemd_would_read_differently_is_refused(project):
    with pytest.raises(su.ServiceUnitError):
        su.engine_unit(project)


def test_the_steps_enable_start_and_linger():
    steps = su.systemctl_steps(["foreman", "assay"], user="ana")
    assert steps == [
        ["systemctl", "--user", "daemon-reload"],
        [
            "systemctl", "--user", "enable", "--now",
            "foreman-dashboard.service", "foreman-engine@foreman.service", "foreman-engine@assay.service",
        ],
        ["loginctl", "enable-linger", "ana"],
    ]
    # A restart is of the units named for it and no other.
    again = su.systemctl_steps(["foreman"], user="ana", restart=["foreman-engine@assay.service"])
    assert [step for step in again if "try-restart" in step] == [
        ["systemctl", "--user", "try-restart", "foreman-engine@assay.service"]
    ]
    assert again.index(["systemctl", "--user", "daemon-reload"]) < again.index(
        ["systemctl", "--user", "try-restart", "foreman-engine@assay.service"]
    )


def test_the_running_units_of_a_file_are_every_instance_of_the_template():
    running = ["foreman-dashboard.service", "foreman-engine@foreman.service", "foreman-engine@assay.service"]
    assert su.units_of(su.DASHBOARD_UNIT, running) == ["foreman-dashboard.service"]
    assert su.units_of(su.ENGINE_TEMPLATE, running) == running[1:]
    query = su.running_units_query()
    assert query[:3] == ["systemctl", "--user", "list-units"]
    assert "--state=active" in query and "foreman-engine@*.service" in query


# ── the command ────────────────────────────────────────────────────────


class _Recorder:
    def __init__(self, code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.code = code

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.code


def _args(tmp_path: Path, *extra: str) -> argparse.Namespace:
    program = tmp_path / "venv" / "bin" / "foreman"
    if not program.exists():
        program.parent.mkdir(parents=True)
        program.write_text("#!/bin/sh\n")
    return build_parser().parse_args(
        [
            "service", "install",
            "--unit-dir", str(tmp_path / "units"),
            "--env-file", str(tmp_path / "conf" / "server.env"),
            "--program", str(program),
            "--working-dir", str(tmp_path),
            *extra,
        ]
    )


def test_install_writes_the_units_and_the_environment_file_and_prints_the_steps(tmp_path, capsys):
    run = _Recorder()
    assert handle_service_install(_args(tmp_path), platform="linux", run=run) == 0
    units = tmp_path / "units"
    assert sorted(p.name for p in units.iterdir()) == [su.DASHBOARD_UNIT, su.ENGINE_TEMPLATE]
    engine = (units / su.ENGINE_TEMPLATE).read_text()
    assert f"ExecStart={tmp_path}/venv/bin/foreman serve %i" in engine
    env = tmp_path / "conf" / "server.env"
    assert env.stat().st_mode & 0o777 == 0o600
    assert run.calls == []  # printed, not run
    out = capsys.readouterr().out
    assert "systemctl --user daemon-reload" in out
    assert "systemctl --user enable --now foreman-dashboard.service" in out
    assert "loginctl enable-linger" in out


def test_install_keeps_an_environment_file_that_is_there(tmp_path):
    env = tmp_path / "conf" / "server.env"
    env.parent.mkdir()
    env.write_text("FOREMAN_DATABASE_URL=postgresql://x\n")
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    assert env.read_text() == "FOREMAN_DATABASE_URL=postgresql://x\n"


def test_start_runs_the_steps_in_order_and_stops_at_a_failure(tmp_path, capsys):
    run = _Recorder()
    assert handle_service_install(_args(tmp_path, "--start"), platform="linux", run=run) == 0
    assert [call[:3] for call in run.calls] == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable"],
        ["loginctl", "enable-linger", run.calls[-1][2]],
    ]
    failing = _Recorder(code=1)
    assert handle_service_install(_args(tmp_path, "--start"), platform="linux", run=failing) == 1
    assert len(failing.calls) == 1


def test_print_writes_nothing(tmp_path, capsys):
    run = _Recorder()
    assert handle_service_install(_args(tmp_path, "--print"), platform="linux", run=run) == 0
    assert not (tmp_path / "units").exists()
    assert not (tmp_path / "conf").exists()
    assert run.calls == []
    out = capsys.readouterr().out
    assert "serve %i" in out and "Nothing was written" in out


def test_elsewhere_than_linux_it_says_so_and_writes_nothing(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path), platform="win32", run=_Recorder()) == 1
    assert "only Linux" in capsys.readouterr().err
    assert not (tmp_path / "units").exists()


def test_a_unit_file_foreman_did_not_write_is_left_unless_forced(tmp_path, capsys):
    units = tmp_path / "units"
    units.mkdir()
    (units / su.DASHBOARD_UNIT).write_text("[Service]\nExecStart=/bin/true\n")
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 1
    assert (units / su.DASHBOARD_UNIT).read_text() == "[Service]\nExecStart=/bin/true\n"
    assert "--force" in capsys.readouterr().err
    forced = _args(tmp_path, "--force")
    assert handle_service_install(forced, platform="linux", run=_Recorder(), running_units=lambda: []) == 0
    assert (units / su.DASHBOARD_UNIT).read_text().startswith(su.MARKER)


_RUNNING = ["foreman-dashboard.service", "foreman-engine@foreman.service", "foreman-engine@assay.service"]


def test_installing_again_never_restarts_a_running_unit_by_itself(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    capsys.readouterr()
    # Unchanged: systemd is not even asked (the fixture's refusal would raise).
    assert handle_service_install(_args(tmp_path, "--start"), platform="linux", run=_Recorder()) == 0
    assert "restart" not in capsys.readouterr().out
    # Both files change; the dashboard and two engines run, one of them not named.
    run = _Recorder()
    args = _args(tmp_path, "--port", "9000", "--working-dir", str(tmp_path / "units"), "--start")
    assert handle_service_install(args, platform="linux", run=run, running_units=lambda: list(_RUNNING)) == 0
    assert [call[:3] for call in run.calls] == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable"],
        ["loginctl", "enable-linger", run.calls[-1][2]],
    ]
    assert not any("restart" in word for call in run.calls for word in call)
    out = capsys.readouterr().out
    for unit in _RUNNING:
        assert f"  systemctl --user restart {unit}\n" in out
    assert "not restarted" in out


def test_without_start_a_changed_unit_names_the_running_units_and_runs_nothing(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    capsys.readouterr()
    run = _Recorder()
    # The dashboard's file alone changes: the engines run the text on disk.
    args = _args(tmp_path, "--port", "9000")
    assert handle_service_install(args, platform="linux", run=run, running_units=lambda: list(_RUNNING)) == 0
    assert run.calls == []
    out = capsys.readouterr().out
    assert "  systemctl --user restart foreman-dashboard.service\n" in out
    assert "restart foreman-engine@" not in out
    assert "try-restart" not in out


def test_restart_restarts_the_running_units_whose_file_changed_and_no_other(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    run = _Recorder()
    args = _args(tmp_path, "--working-dir", str(tmp_path / "units"), "--restart")
    # The dashboard stopped meanwhile: it is started by the steps, not restarted.
    assert handle_service_install(args, platform="linux", run=run, running_units=lambda: _RUNNING[1:]) == 0
    assert run.calls[0] == ["systemctl", "--user", "daemon-reload"]
    assert run.calls[1][:4] == ["systemctl", "--user", "enable", "--now"]
    assert run.calls[2] == ["systemctl", "--user", "try-restart", *_RUNNING[1:]]
    # Nothing changed since: nothing is restarted.
    again = _Recorder()
    assert handle_service_install(args, platform="linux", run=again) == 0
    assert not any("try-restart" in call for call in again.calls)


def test_when_systemd_cannot_be_asked_the_restart_commands_are_still_given(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    capsys.readouterr()
    run = _Recorder()
    args = _args(tmp_path, "--port", "9000", "--restart")
    assert handle_service_install(args, platform="linux", run=run, running_units=lambda: None) == 0
    assert not any("try-restart" in call for call in run.calls)
    out = capsys.readouterr().out
    assert "could not be asked" in out
    assert "  systemctl --user restart foreman-dashboard.service\n" in out


def test_the_unit_text_does_not_depend_on_the_shell_it_is_written_from(tmp_path, capsys, monkeypatch):
    program = tmp_path / "checkout" / "venv" / "bin" / "foreman"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\n")
    (tmp_path / "checkout" / "AGENTS.md").write_text("")
    argv = [
        "service", "install",
        "--unit-dir", str(tmp_path / "units"),
        "--env-file", str(tmp_path / "conf" / "server.env"),
        "--program", str(program),
    ]  # fmt: skip
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    monkeypatch.chdir(first)
    monkeypatch.setenv("PATH", "/one/bin:/usr/bin")
    assert handle_service_install(build_parser().parse_args(argv), platform="linux", run=_Recorder()) == 0
    before = {p.name: p.read_text() for p in (tmp_path / "units").iterdir()}
    monkeypatch.chdir(second)
    monkeypatch.setenv("PATH", "/two/bin:/usr/bin:/somewhere/else")
    capsys.readouterr()
    # The fixture's refusal would raise if a file had changed.
    assert handle_service_install(build_parser().parse_args(argv), platform="linux", run=_Recorder()) == 0
    assert {p.name: p.read_text() for p in (tmp_path / "units").iterdir()} == before
    assert capsys.readouterr().out.count("Unchanged: ") == 2
    engine = _parse(before[su.ENGINE_TEMPLATE])["Service"]
    # The checkout the program is in, and the program's own directory first.
    assert engine["WorkingDirectory"] == str(tmp_path / "checkout")
    assert engine["Environment"].startswith(f'"PATH={program.parent}:%h/.local/bin:/usr/local/sbin:')
    assert "/one" not in before[su.ENGINE_TEMPLATE] and "/two" not in before[su.ENGINE_TEMPLATE]


def test_an_agent_program_the_units_would_not_find_is_said(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(
        service.shutil, "which", lambda name: "/opt/node/bin/codex" if name == "codex" else None
    )
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    out = capsys.readouterr().out
    assert "`codex` is at /opt/node/bin/codex" in out and "PATH=" in out
    # A PATH in the environment file replaces the units': nothing to say.
    (tmp_path / "conf" / "server.env").write_text("PATH=/opt/node/bin:/usr/bin\n")
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    assert "codex" not in capsys.readouterr().out


def test_the_older_engine_unit_is_named_for_removal(tmp_path, capsys):
    units = tmp_path / "units"
    units.mkdir()
    (units / su.OLD_ENGINE_TEMPLATE).write_text("[Service]\nExecStart=foreman serve %i\n")
    assert handle_service_install(_args(tmp_path), platform="linux", run=_Recorder()) == 0
    assert "foreman-worker@<project>.service" in capsys.readouterr().out


def test_a_project_id_systemd_would_misread_is_refused_before_anything_is_written(tmp_path, capsys):
    assert handle_service_install(_args(tmp_path, "a b"), platform="linux", run=_Recorder()) == 1
    assert "cannot name a systemd unit" in capsys.readouterr().err
    assert not (tmp_path / "units").exists()


def _project(store: ForemanStore, project_id: str, repo: Path) -> None:
    store.save_project(
        Project(
            id=project_id,
            name=project_id,
            repo_path=str(repo),
            workflow_id="development",
            default_branch="main",
            settings={},
            created_at="2026-12-07T00:00:00Z",
            updated_at="2026-12-07T00:00:00Z",
        )
    )


def test_install_enables_one_engine_per_named_project(tmp_path, capsys):
    db = tmp_path / "test.db"
    with ForemanStore(db) as store:
        store.initialize()
        _project(store, "foreman", tmp_path)
        _project(store, "assay-project", tmp_path)
    args = _args(tmp_path, "foreman", "assay-project", "--db", str(db))
    run = _Recorder()
    assert handle_service_install(args, platform="linux", run=run) == 0
    out = capsys.readouterr().out
    assert (
        "systemctl --user enable --now foreman-dashboard.service "
        "foreman-engine@foreman.service foreman-engine@assay-project.service"
    ) in out
    # One template for every project.
    assert sorted(p.name for p in (tmp_path / "units").iterdir()) == [su.DASHBOARD_UNIT, su.ENGINE_TEMPLATE]


def test_an_unknown_project_is_refused(tmp_path, capsys):
    db = tmp_path / "test.db"
    with ForemanStore(db) as store:
        store.initialize()
        _project(store, "foreman", tmp_path)
    args = _args(tmp_path, "foreman", "nope", "--db", str(db))
    assert handle_service_install(args, platform="linux", run=_Recorder()) == 1
    assert "no such project: nope" in capsys.readouterr().err
    assert not (tmp_path / "units").exists()
