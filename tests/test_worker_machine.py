"""What a worker's machine needs installed, and installing it."""

from __future__ import annotations

import argparse
import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest import mock

from foreman.cli import workers as worker_cli
from foreman.worker import machine


REAL_MISSING = machine.missing_prerequisites
REAL_COMMAND = machine.install_command
REAL_BY_HAND = machine.by_hand


def having(*programs: str):
    return lambda name: f"/usr/bin/{name}" if name in programs else None


class MissingPrerequisitesTests(unittest.TestCase):
    def test_a_machine_with_everything_lacks_nothing(self) -> None:
        self.assertEqual(
            machine.missing_prerequisites(having("git", "claude", "bwrap", "socat"), "linux"), ()
        )

    def test_the_sandbox_is_asked_of_linux_only(self) -> None:
        on_linux = machine.missing_prerequisites(having("git", "claude"), "linux")
        self.assertEqual([item.program for item in on_linux], ["bwrap", "socat"])
        self.assertEqual(machine.missing_prerequisites(having("git", "claude"), "win32"), ())


class InstallCommandTests(unittest.TestCase):
    def test_it_names_the_packages_for_the_machine_s_package_manager(self) -> None:
        missing = machine.missing_prerequisites(having("claude"), "linux")
        self.assertEqual(
            machine.install_command(missing, having("apt-get", "sudo"), is_root=False, windows=False),
            ("sudo", "apt-get", "install", "-y", "git", "bubblewrap", "socat"),
        )
        self.assertEqual(
            machine.install_command(missing, having("dnf"), is_root=True, windows=False),
            ("dnf", "install", "-y", "git", "bubblewrap", "socat"),
        )

    def test_there_is_none_without_a_package_manager_or_without_sudo(self) -> None:
        missing = machine.missing_prerequisites(having("claude"), "linux")
        self.assertIsNone(machine.install_command(missing, having(), is_root=False, windows=False))
        self.assertIsNone(machine.install_command(missing, having("apt-get"), is_root=False, windows=False))

    def test_the_harness_is_no_package(self) -> None:
        missing = machine.missing_prerequisites(having("git", "bwrap", "socat"), "linux")
        self.assertEqual([item.program for item in missing], ["claude"])
        self.assertIsNone(machine.install_command(missing, having("apt-get", "sudo"), windows=False))
        self.assertEqual(machine.by_hand(missing, windows=False), missing)

    def test_install_says_whether_the_command_succeeded(self) -> None:
        ran = []

        def run(command, check):
            ran.append(command)
            return SimpleNamespace(returncode=0)

        self.assertTrue(machine.install(("sudo", "apt-get", "install", "-y", "socat"), run))
        self.assertEqual(ran, [["sudo", "apt-get", "install", "-y", "socat"]])
        self.assertFalse(machine.install(("x",), lambda *a, **k: SimpleNamespace(returncode=1)))

        def absent(*a, **k):
            raise FileNotFoundError

        self.assertFalse(machine.install(("x",), absent))


class WorkerSetupCommandTests(unittest.TestCase):
    def run_setup(self, *, check=False, yes=False, installed=()):
        """Run `foreman worker setup` on a machine with apt that lacks the sandbox."""

        present = {"git", "claude", "apt-get", "sudo", *installed}
        commands: list[tuple[str, ...]] = []

        def install(command):
            commands.append(tuple(command))
            present.update({"bwrap", "socat"})
            return True

        def which(name):
            return name if name in present else None

        out = io.StringIO()
        with (
            mock.patch.object(
                machine,
                "missing_prerequisites",
                lambda: REAL_MISSING(which, "linux"),
            ),
            mock.patch.object(
                machine,
                "install_command",
                lambda missing: REAL_COMMAND(missing, which, is_root=False, windows=False),
            ),
            mock.patch.object(machine, "install", install),
            mock.patch.object(machine, "by_hand", lambda missing: REAL_BY_HAND(missing, windows=False)),
            contextlib.redirect_stdout(out),
        ):
            code = worker_cli.handle_worker_setup(argparse.Namespace(check=check, yes=yes))
        return code, out.getvalue(), commands

    def test_yes_installs_what_is_missing(self) -> None:
        code, said, commands = self.run_setup(yes=True)
        self.assertEqual(code, 0)
        self.assertEqual(commands, [("sudo", "apt-get", "install", "-y", "bubblewrap", "socat")])
        self.assertIn("bwrap", said)

    def test_check_installs_nothing_and_fails(self) -> None:
        code, said, commands = self.run_setup(check=True)
        self.assertEqual(code, 1)
        self.assertEqual(commands, [])
        self.assertIn("sudo apt-get install -y bubblewrap socat", said)

    def test_with_nobody_at_the_terminal_it_asks_nothing_and_installs_nothing(self) -> None:
        with mock.patch.object(worker_cli.sys, "stdin", io.StringIO("")):
            code, said, commands = self.run_setup()
        self.assertEqual(code, 1)
        self.assertEqual(commands, [])
        self.assertIn("Install with: sudo apt-get install -y bubblewrap socat", said)

    def test_a_machine_with_everything_says_so(self) -> None:
        code, said, commands = self.run_setup(installed=("bwrap", "socat"))
        self.assertEqual((code, commands), (0, []))
        self.assertIn("has what running an agent's step needs", said)


if __name__ == "__main__":
    unittest.main()
