"""What a worker needs of the system it runs on, tested on that system.

These tests open no database and run on Linux and on Windows (CI runs them on
both): a real child and what it starts are stopped together, a real stand-in
for the harness is started the way Claude Code is, and a checkout is made and
its commits sent back with the machine's own git.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.repo.git import run_git
from foreman.repo.transport import apply_commits, repository_of, write_bundle
from foreman.runner import process as managed
from foreman.runner.base import AgentRunConfig, PreflightError
from foreman.runner.claude_code import HEADLESS_STEP_ENV, ClaudeCodeRunner, launchable
from foreman.runner.env import agent_environment
from foreman.runner.sandbox import check_machine
from foreman.worker import machine
from foreman.worker.checkouts import Checkouts, StepKey

WINDOWS = os.name == "nt"

def test_the_command_line_starts_on_this_system() -> None:
    for arguments in (["--version"], ["worker", "--help"], ["worker", "setup", "--help"]):
        done = subprocess.run(
            [sys.executable, "-m", "foreman", *arguments], capture_output=True, text=True, timeout=120
        )
        assert done.returncode == 0, done.stderr[-3000:]


# --- A child and what it starts ---------------------------------------------------------

#: Starts a second process that writes a line to a file ten times a second,
#: then waits (or ends at once, with "leave").
_PARENT = """
import subprocess, sys, time
beat = "import sys, time\\nwhile True:\\n    open(sys.argv[1], 'a').write('x\\\\n'); time.sleep(0.1)"
subprocess.Popen([sys.executable, "-c", beat, sys.argv[1]])
if sys.argv[2] == "stay":
    time.sleep(120)
"""


def _started(tmp_path: Path, mode: str) -> tuple[managed.ManagedProcess, Path]:
    beats = tmp_path / "beats.txt"
    proc = subprocess.Popen(
        [sys.executable, "-c", _PARENT, str(beats), mode],
        **managed.popen_kwargs(cwd=tmp_path),
    )
    child = managed.ManagedProcess(proc, name="test")
    deadline = time.monotonic() + 20
    while not beats.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert beats.exists(), "the second process never started"
    return child, beats


def _still_beating(beats: Path) -> bool:
    time.sleep(0.5)
    before = beats.stat().st_size
    time.sleep(0.6)
    return beats.stat().st_size != before


def test_killing_a_child_ends_what_it_started(tmp_path: Path) -> None:
    child, beats = _started(tmp_path, "stay")
    assert _still_beating(beats)

    child.kill()

    assert not child.is_running()
    assert not _still_beating(beats)


def test_terminating_a_child_ends_what_it_started(tmp_path: Path) -> None:
    child, beats = _started(tmp_path, "stay")

    child.terminate(grace_seconds=2.0)

    assert not child.is_running()
    assert not _still_beating(beats)


def test_closing_a_child_that_ended_ends_what_it_left_running(tmp_path: Path) -> None:
    child, beats = _started(tmp_path, "leave")
    child.wait(timeout=20)

    child.close()

    assert not _still_beating(beats)


#: A stand-in for the worker: starts the child above as the worker does, says so, and dies
#: without stopping anything, as a killed or crashed worker does.
_WORKER = """
import os, subprocess, sys, time
from foreman.runner import process as managed
proc = subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2], "stay"], **managed.popen_kwargs(cwd=sys.argv[3]))
child = managed.ManagedProcess(proc, name="test")
while not os.path.exists(sys.argv[2]):
    time.sleep(0.05)
time.sleep(0.5)
sys.stdout.write("job=%r pid=%d child=%d exe=%s\\n" % (child._job is not None, os.getpid(), proc.pid, sys.executable))
sys.stdout.flush()
os._exit(3)
"""


def _processes() -> str:
    """The Python processes of this machine, for a failure's message."""

    if not WINDOWS:
        return ""
    script = (
        "Get-CimInstance Win32_Process -Filter \"name like '%python%'\" | "
        "ForEach-Object { \"$($_.ProcessId) parent=$($_.ParentProcessId) $($_.ExecutablePath)\" }"
    )
    try:
        listed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"\n(no process list: {exc})"
    return "\n".join(line.strip() for line in (listed.stdout + listed.stderr).splitlines() if line.strip())


def test_a_worker_that_dies_takes_its_child_and_what_that_started_with_it(tmp_path: Path) -> None:
    beats = tmp_path / "beats.txt"

    worker = subprocess.run(
        [sys.executable, "-c", _WORKER, _PARENT, str(beats), str(tmp_path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert worker.returncode == 3, worker.stderr[-3000:]
    assert beats.exists()
    # The guard on Linux looks every two seconds; a job on Windows ends at once.
    time.sleep(4.0)
    assert not _still_beating(beats), worker.stdout + _processes()


#: A worker whose server never answers a poll before a minute has passed, started as
#: `foreman worker run` starts one.
_WAITING_WORKER = """
import sys, time
from foreman.runner.process import EngineShutdown, install_shutdown_handlers
from foreman.worker.program import Worker, run_until_interrupted

def never_answers(*args, **kwargs):
    time.sleep(60)
    return {}

install_shutdown_handlers()
worker = Worker("https://testserver", "fmw_x", runners={}, call=never_answers)
sys.stdout.write("waiting\\n")
sys.stdout.flush()
try:
    run_until_interrupted(worker)
except (EngineShutdown, KeyboardInterrupt):
    sys.stdout.write("stopped\\n")
    sys.stdout.flush()
"""


def test_a_worker_waiting_on_its_server_stops_at_once_when_told_to(tmp_path: Path) -> None:
    import signal

    # Its own group, so that the signal reaches it and not this test run.
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
    worker = subprocess.Popen(
        [sys.executable, "-c", _WAITING_WORKER],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **flags,
    )  # fmt: skip
    try:
        assert worker.stdout.readline().strip() == "waiting"
        time.sleep(1.0)
        started = time.monotonic()
        # Ctrl-Break is the one console signal a process in its own group takes on
        # Windows; Ctrl-C has the same handler.
        worker.send_signal(signal.CTRL_BREAK_EVENT if WINDOWS else signal.SIGINT)
        out, err = worker.communicate(timeout=30)
    finally:
        worker.kill()
    assert "stopped" in out, err[-2000:]
    assert time.monotonic() - started < 10


@pytest.mark.skipif(not WINDOWS, reason="a job object is Windows' own")
def test_on_windows_a_child_is_put_in_a_job(tmp_path: Path) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], **managed.popen_kwargs(cwd=tmp_path)
    )
    try:
        job = managed.process_windows.job_for(proc)
        assert job is not None
        assert job.terminate() is True
        assert proc.wait(timeout=20) is not None
        job.close()
    finally:
        proc.kill()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()


def test_a_child_gets_an_agents_environment_and_starts(tmp_path: Path) -> None:
    """The short list of host variables is enough to start a program on this system."""

    proc = subprocess.Popen(
        [sys.executable, "-c", "import os; print(sorted(os.environ))"],
        **managed.popen_kwargs(cwd=tmp_path, env=agent_environment({}), inherit_env=False),
    )
    child = managed.ManagedProcess(proc, name="test")
    try:
        proc.stdin.close()
        assert child.wait(timeout=30) == 0, child.stderr_text()
        names = child.readline(timeout=5) or ""
    finally:
        child.close()
    assert "PATH" in names
    assert "GITHUB_TOKEN" not in names


def test_windows_own_variables_are_passed_on_windows_only() -> None:
    host = {"PATH": "p", "SYSTEMROOT": "C:\\\\Windows", "USERPROFILE": "u", "AWS_SECRET_ACCESS_KEY": "s"}

    on_windows = agent_environment({}, host=host, windows=True)
    elsewhere = agent_environment({}, host=host, windows=False)

    assert (on_windows["SYSTEMROOT"], on_windows["USERPROFILE"]) == ("C:\\\\Windows", "u")
    assert "SYSTEMROOT" not in elsewhere
    assert "AWS_SECRET_ACCESS_KEY" not in on_windows


def test_on_windows_a_child_is_stopped_through_its_job(tmp_path: Path, monkeypatch) -> None:
    """The Windows path, on any system: stand-ins for the job and the Ctrl-Break."""

    calls: list[str] = []
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], **managed.popen_kwargs(cwd=tmp_path)
    )

    class Job:
        def terminate(self) -> bool:
            calls.append("terminate")
            proc.kill()
            return True

        def close(self) -> None:
            calls.append("close")

    monkeypatch.setattr(managed, "_WINDOWS", True)
    monkeypatch.setattr(managed.process_windows, "job_for", lambda _proc: Job())
    monkeypatch.setattr(
        managed.process_windows, "resume", lambda _proc: calls.append("resume") or True
    )
    monkeypatch.setattr(
        managed.process_windows, "interrupt", lambda _proc: calls.append("interrupt") or True
    )
    child = managed.ManagedProcess(proc, name="test")

    child.terminate(grace_seconds=0.2)

    assert calls == ["resume", "interrupt", "terminate", "close"]
    assert not child.is_running()


# --- The harness ------------------------------------------------------------------------

#: Stands in for Claude Code: writes down what it was started with and reports a result.
_HARNESS = """
import json, os, sys
with open(os.environ["FOREMAN_TEST_SEEN"], "w", encoding="utf-8") as seen:
    json.dump({"args": sys.argv[1:], "prompt": sys.stdin.read(), "env": dict(os.environ)}, seen)
print(json.dumps({"type": "result", "is_error": False, "session_id": "s-1", "result": "TASK_COMPLETE"}))
"""


def _harness_on_path(directory: Path) -> str:
    """A `claude` this system can start, as an install from npm leaves one. Returns its name for the runner."""

    stub = directory / "stub.py"
    stub.write_text(_HARNESS, encoding="utf-8")
    if WINDOWS:
        (directory / "claude.cmd").write_text(
            f'@echo off\r\n"{sys.executable}" "{stub}" %*\r\n', encoding="utf-8"
        )
        return "claude"
    shim = directory / "claude"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stub}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    return str(shim)


def test_the_harness_is_started_with_its_prompt_its_flags_and_its_environment(
    tmp_path: Path, monkeypatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    seen = tmp_path / "seen.json"
    runner = ClaudeCodeRunner(
        executable=_harness_on_path(bin_dir),
        which=lambda name: shutil.which(name, path=str(bin_dir)),
    )
    config = AgentRunConfig(
        backend="claude_code",
        model="claude-sonnet-5-5",
        prompt="Add farewell().\nIt says \"Goodbye\" & 100% of it.\n",
        working_dir=work,
        session_id=None,
        permission_mode="bypassPermissions",
        disallowed_tools=("Bash(git push:*)", "Write"),
        no_tools=True,
        env={"FOREMAN_TEST_SEEN": str(seen)},
        timeout_seconds=60,
    )

    events = list(runner.run(config))

    assert any(event.event_type == "agent.completed" for event in events), events
    started = json.loads(seen.read_text(encoding="utf-8"))
    assert started["prompt"] == config.prompt
    args = started["args"]
    assert args[args.index("--model") + 1] == "claude-sonnet-5-5"
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--disallowed-tools") + 1] == "Bash(git push:*),Write"
    assert started["env"]["CLAUDE_CODE_SHELL_PREFIX"] == HEADLESS_STEP_ENV["CLAUDE_CODE_SHELL_PREFIX"]
    assert started["env"]["GIT_TERMINAL_PROMPT"] == "0"


def test_on_windows_the_harness_is_started_by_its_file() -> None:
    where = {"claude": "C:\\\\npm\\\\claude.CMD"}.get

    assert launchable(["claude", "--print"], where, windows=True) == ["C:\\\\npm\\\\claude.CMD", "--print"]
    assert launchable(["claude", "--print"], where, windows=False) == ["claude", "--print"]
    assert launchable(["absent", "--print"], where, windows=True) == ["absent", "--print"]


def _bash() -> str | None:
    """The bash Claude Code uses: Git's own on Windows."""

    if not WINDOWS:
        return shutil.which("bash")
    git = shutil.which("git")
    if git is None:
        return None
    for root in Path(git).resolve().parents:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def test_the_shell_prefix_runs_a_command_under_the_systems_bash(tmp_path: Path) -> None:
    """Claude Code runs `<prefix> <the command, quoted>` in its shell; on Windows that is Git Bash."""

    bash = _bash()
    if bash is None:
        pytest.skip("no bash on this machine")
    prefix = HEADLESS_STEP_ENV["CLAUDE_CODE_SHELL_PREFIX"]
    assert "\\" not in prefix or not WINDOWS

    done = subprocess.run(
        [bash, "-c", f"'{prefix}' 'echo it ran; cat'"],
        cwd=tmp_path,
        input="never read\n",
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.stdout.strip() == "it ran", done.stderr


def test_a_sandboxed_step_is_refused_where_there_is_no_sandbox() -> None:
    with pytest.raises(PreflightError, match="sandboxed_steps_run_on=engine"):
        check_machine(lambda name: f"/usr/bin/{name}", platform="win32")
    check_machine(lambda name: f"/usr/bin/{name}", platform="linux")


def test_a_project_can_keep_its_sandboxed_steps_on_the_server() -> None:
    assert ProjectSettings.from_raw({}).sandboxed_steps_run_on == "worker"
    kept = ProjectSettings.from_raw({"steps_run_on": "worker", "sandboxed_steps_run_on": "engine"})
    assert (kept.steps_run_on, kept.sandboxed_steps_run_on) == ("worker", "engine")
    with pytest.raises(SettingsError, match="sandboxed_steps_run_on"):
        ProjectSettings.from_raw({"sandboxed_steps_run_on": "elsewhere"})

    from foreman.engine.agent_step import goes_to_a_worker

    assert goes_to_a_worker(kept, sandboxed=False) is True
    assert goes_to_a_worker(kept, sandboxed=True) is False
    everything = ProjectSettings.from_raw({"steps_run_on": "worker"})
    assert goes_to_a_worker(everything, sandboxed=True) is True
    assert goes_to_a_worker(ProjectSettings.from_raw({}), sandboxed=False) is False


# --- A command ---------------------------------------------------------------------------

#: Stands in for a project's tests: says where it runs, writes a JUnit report, ends as told.
_TESTS = """
import os, pathlib, sys, time
print("in " + os.getcwd())
print("passed to it: " + os.environ.get("CAD_DIR", "nothing"))
report = pathlib.Path(os.environ["FOREMAN_TEST_REPORT_DIR"]) / "unit" / "report.xml"
report.parent.mkdir(parents=True, exist_ok=True)
report.write_text('<testsuite tests="3" failures="1"><testcase name="a"/><testcase name="b"/>'
                  '<testcase name="c"><failure message="no"/></testcase></testsuite>')
sys.stderr.write("a warning\\n")
if sys.argv[1] == "hang":
    time.sleep(120)
sys.exit(int(sys.argv[1]))
"""


def _run_command(tmp_path: Path, argument: str, *, timeout_seconds: int = 60, env=None):
    from foreman.runner.command import CommandRunner

    script = tmp_path / "tests.py"
    script.write_text(_TESTS, encoding="utf-8")
    config = AgentRunConfig(
        backend="command",
        model=None,
        prompt=f'"{sys.executable}" "{script}" {argument}',
        working_dir=tmp_path,
        session_id=None,
        permission_mode="",
        env=dict(env or {}),
        timeout_seconds=timeout_seconds,
    )
    return [event for event in CommandRunner(tick_seconds=0.2).run(config) if event.event_type != "agent.tick"]


def test_a_command_runs_with_this_systems_shell_and_its_output_and_reports_come_back(tmp_path: Path) -> None:
    events = _run_command(tmp_path, "3", env={"CAD_DIR": "C:/cad"})

    assert events[0].event_type == "command.started"
    said = [event.payload["text"] for event in events if event.event_type == "command.output"]
    where = next(line for line in said if line.startswith("in "))
    assert Path(where[3:]).resolve() == tmp_path.resolve()
    assert "passed to it: C:/cad" in said
    assert "a warning" in said
    finished = events[-1]
    assert finished.event_type == "command.finished"
    assert (finished.payload["exit_code"], finished.payload["timed_out"]) == (3, False)
    assert list(finished.payload["reports"]) == ["unit/report.xml"]
    assert 'tests="3"' in finished.payload["reports"]["unit/report.xml"]


def test_a_command_that_passes_its_time_is_killed_and_said_to_have_timed_out(tmp_path: Path) -> None:
    started = time.monotonic()

    events = _run_command(tmp_path, "hang", timeout_seconds=2)

    assert time.monotonic() - started < 60
    finished = events[-1].payload
    assert (finished["exit_code"], finished["timed_out"]) == (None, True)
    # What it wrote before it was killed still counts.
    assert list(finished["reports"]) == ["unit/report.xml"]


def test_reports_a_worker_sent_are_written_inside_their_directory_only(tmp_path: Path) -> None:
    from foreman.runner.command import restore_reports

    inside = tmp_path / "reports"
    inside.mkdir()

    restore_reports({"unit/a.xml": "<a/>", "../escaped.xml": "<b/>", "run.sh": "x"}, inside)

    assert (inside / "unit" / "a.xml").read_text() == "<a/>"
    assert not (tmp_path / "escaped.xml").exists()
    assert not (inside / "run.sh").exists()


def test_a_worker_gives_its_steps_the_machines_variables_its_owner_named(tmp_path: Path, monkeypatch) -> None:
    from foreman.worker import Worker
    from foreman.worker.state import WorkerState, read_worker_state, write_worker_state

    worker = Worker("https://server", "fmw_x", pass_env=("CAD_DIR", "ABSENT", "SET_BY_SERVER"))
    config = AgentRunConfig(
        backend="claude_code", model=None, prompt="p", working_dir=tmp_path, session_id=None,
        permission_mode="default", env={"SET_BY_SERVER": "server"},
    )  # fmt: skip

    given = worker.with_machine_env(
        config, {"CAD_DIR": "C:/cad", "SET_BY_SERVER": "machine", "SECRET": "s"}
    )

    assert given.env == {"CAD_DIR": "C:/cad", "SET_BY_SERVER": "server"}
    path = tmp_path / "worker.toml"
    write_worker_state(WorkerState(server="s", credential="c", pass_env=("CAD_DIR",)), path=path)
    assert read_worker_state(path).pass_env == ("CAD_DIR",)


# --- Stopping a worker at its machine, and starting it at login ----------------------------


def test_a_stop_at_the_machine_is_a_file_that_stays_until_it_is_lifted(tmp_path: Path) -> None:
    from foreman.worker import control

    flag = tmp_path / "config" / "worker.stopped"
    assert control.is_stopped(flag) is False

    control.stop(flag)

    assert control.is_stopped(flag) is True
    assert control.resume(flag) is True
    assert (control.is_stopped(flag), control.resume(flag)) == (False, False)


def test_starting_at_login_is_a_file_that_is_written_only_when_asked_for(tmp_path: Path) -> None:
    from foreman.worker import autostart

    environ = {"APPDATA": str(tmp_path / "roaming"), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    program = Path("C:/Users/someone/foreman/venv/Scripts/foreman.exe")

    on_windows = autostart.install(program, windows=True, environ=environ)
    served = Path("/opt/foreman/venv/bin/foreman")
    on_linux = autostart.install(served, windows=False, environ=environ)

    assert on_windows.parent.name == "Startup" and on_windows.suffix == ".cmd"
    assert f'"{program}" worker run' in on_windows.read_text()
    assert on_linux == tmp_path / "xdg" / "systemd" / "user" / "foreman-worker.service"
    assert f"ExecStart={served} worker run" in on_linux.read_text()
    assert autostart.uninstall(windows=True, environ=environ) is True
    assert autostart.uninstall(windows=True, environ=environ) is False
    assert not on_windows.exists()


@pytest.mark.skipif(not WINDOWS, reason="a shortcut with a key is Windows' own")
def test_on_windows_the_stop_key_is_a_start_menu_shortcut(tmp_path: Path, monkeypatch) -> None:
    from foreman.worker import autostart

    monkeypatch.setenv("APPDATA", str(tmp_path))

    made = autostart.install_stop_key(Path(sys.executable))

    assert made is not None and made.is_file() and made.suffix == ".lnk"
    read_back = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{made}'); $s.Hotkey + '|' + $s.Arguments"],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    key, _, arguments = read_back.stdout.strip().lower().partition("|")
    # Windows names the keys in its own order.
    assert (sorted(key.split("+")), arguments) == (["alt", "ctrl", "f12"], "worker stop"), read_back.stderr
    assert autostart.remove_stop_key() is True


def test_a_checkout_is_removed_with_its_read_only_files(tmp_path: Path) -> None:
    # Git writes its objects read-only, and Windows refuses to delete such a
    # file: a project's second test run on a worker could not replace its copy.
    import stat

    from foreman.worker.checkouts import remove_tree

    copy = tmp_path / "copy"
    subprocess.run(["git", "init", "--quiet", str(copy)], check=True)
    (copy / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(copy), "add", "a.txt"], check=True)
    objects = [path for path in (copy / ".git" / "objects").rglob("*") if path.is_file()]
    assert objects
    for path in objects:
        path.chmod(stat.S_IREAD)

    remove_tree(copy)

    assert not copy.exists()
    remove_tree(copy, missing_ok=True)


# --- A sandboxed step on a machine with no sandbox -------------------------------------------


def _sandboxed_config(tmp_path: Path, *, optional: bool):
    from foreman.domain.sandbox import SandboxPolicy
    from foreman.runner import AgentRunConfig

    return AgentRunConfig(
        backend="claude_code",
        model="",
        prompt="review",
        working_dir=tmp_path,
        session_id=None,
        permission_mode="",
        sandbox=SandboxPolicy(read_paths=(tmp_path,)),
        sandbox_optional=optional,
    )


def _worker(*, allow: bool, has_sandbox: bool):
    from foreman.worker.program import Worker

    return Worker(
        "https://testserver", "fmw_x", runners={}, allow_unsandboxed=allow,
        sandbox_available=lambda: has_sandbox,
    )  # fmt: skip


def test_a_sandboxed_step_runs_without_its_sandbox_only_when_project_owner_and_machine_all_say_so(
    tmp_path: Path,
) -> None:
    asked = _sandboxed_config(tmp_path, optional=True)
    not_asked = _sandboxed_config(tmp_path, optional=False)

    taken_off = _worker(allow=True, has_sandbox=False).without_sandbox(asked)

    assert taken_off is not None and taken_off.sandbox is None
    # The project did not say so; the machine's owner did not; the machine has a sandbox.
    assert _worker(allow=True, has_sandbox=False).without_sandbox(not_asked) is None
    assert _worker(allow=False, has_sandbox=False).without_sandbox(asked) is None
    assert _worker(allow=True, has_sandbox=True).without_sandbox(asked) is None


def test_the_projects_leave_travels_to_the_worker_and_the_owners_is_kept_in_its_file(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from foreman.domain.settings import ProjectSettings, SettingsError
    from foreman.engine.agent_step import goes_to_a_worker
    from foreman.runner import wire
    from foreman.runner.sandbox import available
    from foreman.worker.state import WorkerState, read_worker_state, write_worker_state

    sent = wire.config_from_wire(wire.config_to_wire(_sandboxed_config(tmp_path, optional=True)))
    assert sent.sandbox_optional is True and sent.sandbox is not None
    assert wire.config_from_wire({"backend": "claude_code", "working_dir": "."}).sandbox_optional is False

    settings = ProjectSettings.from_raw(
        {"steps_run_on": "worker", "sandboxed_steps_run_on": "worker_unsandboxed"}
    )
    assert goes_to_a_worker(settings, sandboxed=True) is True
    with pytest.raises(SettingsError, match="worker_unsandboxed"):
        ProjectSettings.from_raw({"sandboxed_steps_run_on": "anywhere"})

    assert available(lambda name: "/usr/bin/" + name, "win32") is False
    assert available(lambda name: "/usr/bin/" + name, "linux") is True

    path = tmp_path / "worker.toml"
    state = WorkerState(server="https://testserver", credential="fmw_x")
    assert state.allow_unsandboxed is False
    write_worker_state(replace(state, allow_unsandboxed=True), path=path)
    assert read_worker_state(path).allow_unsandboxed is True


# --- What the machine needs -------------------------------------------------------------


def test_on_windows_git_is_installed_with_winget_and_no_sandbox_is_asked_for() -> None:
    def having(*programs: str):
        return lambda name: name if name in programs else None

    missing = machine.missing_prerequisites(having("claude"), "win32")
    assert [item.program for item in missing] == ["git"]
    assert machine.install_command(missing, having("winget"), windows=True) == (
        "winget", "install", "--exact", "--id", "Git.Git",
    )  # fmt: skip
    assert machine.install_command(missing, having(), windows=True) is None
    lacking_harness = machine.missing_prerequisites(having("git"), "win32")
    assert machine.by_hand(lacking_harness, windows=True) == lacking_harness


# --- The repository ---------------------------------------------------------------------


def _git(path: Path, *args: str) -> str:
    return run_git(path, *args).stdout


class _ServerBesideIt:
    """The server's side of the transport, without the network: the same git on the same machine."""

    def __init__(self, checkout: Path, branch: str) -> None:
        self.checkout = checkout
        self.branch = branch

    def fetch(self, step: StepKey, have: list[str], dest: Path) -> bool:
        head = _git(self.checkout, "rev-parse", "HEAD").strip()
        return write_bundle(self.checkout, head, dest, name=step.step_id, have=have)

    def send(self, step: StepKey, source: Path) -> dict:
        applied = apply_commits(self.checkout, self.branch, source, name=step.step_id)
        return {"applied": applied.moved}


def test_a_checkout_is_made_and_its_commits_go_back_with_this_machines_git(tmp_path: Path) -> None:
    repo = tmp_path / "server" / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.name", "The Server")
    _git(repo, "config", "user.email", "server@example.invalid")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "README.md").write_bytes(b"One.\nTwo.\n")
    (repo / "run.sh").write_bytes(b"#!/bin/sh\necho hi\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "Start")
    task = tmp_path / "server" / "task"
    _git(repo, "worktree", "add", "--quiet", "-b", "feat/the-task", str(task), "main")
    described = repository_of(task, accepts_commits=True)
    assert described is not None
    checkouts = Checkouts(tmp_path / "worker", _ServerBesideIt(task, "feat/the-task"))
    step = SimpleNamespace(step_id="step-1", token="t", fencing=1)

    checkout = checkouts.open(
        step=StepKey(step.step_id, step.token, step.fencing),
        project_id="demo",
        task_id="task-1",
        repository=described,
    )
    try:
        # The files are the server's, byte for byte, whatever this machine's git would do.
        assert (checkout.path / "README.md").read_bytes() == b"One.\nTwo.\n"
        assert (checkout.path / "run.sh").read_bytes() == b"#!/bin/sh\necho hi\n"
        (checkout.path / "made.txt").write_bytes(b"Made on the worker.\n")
        _git(checkout.path, "add", "-A")
        _git(checkout.path, "commit", "--quiet", "-m", "Made on the worker")
        assert checkout.send_commits() is True
    finally:
        checkout.close()

    assert (task / "made.txt").read_bytes() == b"Made on the worker.\n"
    assert _git(task, "log", "-1", "--format=%s").strip() == "Made on the worker"
