#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the ``run_command`` tool.

The shell is replaced with ``sys.executable -c <command>`` so exit codes,
streams, timeouts and truncation are deterministic on every platform; shell
selection itself is tested separately against an explicit platform name.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


class FakeScreen:
    """Minimal screen stand-in: run_command never touches it."""

    def __init__(self, width: int = 1280, height: int = 720):
        self.geo = (1920, 1080, 1920, 1080, width, height)
        self.region = None
        self.fresh = True

    def to_logical(self, coord):
        return round(float(coord[0])), round(float(coord[1]))


class RunCommandToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import computer_tools as ct

        cls.ct = ct
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.tools = ct.ComputerTools(
            screen=FakeScreen(), window_manager=None,
            template_dir=cls.temp_dir.name, delay=0.0)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def _run_python(self, code, **args):
        """Call run_command with a deterministic Python "shell"."""
        with mock.patch.object(self.ct, "_shell_argv",
                               side_effect=lambda command: [sys.executable, "-c", command]):
            return self.tools.call("run_command", {"command": code, **args})

    def test_run_command_is_registered(self):
        specs = self.tools.specs()
        names = [spec.name for spec in specs]
        self.assertIn("run_command", names)
        self.assertEqual(len(specs), 19)  # 16 frozen base + path + run_command + click_text, no window manager
        spec = next(spec for spec in specs if spec.name == "run_command")
        self.assertFalse(spec.read_only)
        self.assertEqual(spec.parameters["required"], ["command"])
        timeout = spec.parameters["properties"]["timeout_ms"]
        self.assertEqual(timeout["default"], 30000)
        self.assertEqual(timeout["minimum"], 1)
        self.assertNotIn("cwd", spec.parameters["required"])
        # A command can change the screen, so it triggers the post-action frame.
        self.assertIn("run_command", self.ct.POST_ACTION_TOOLS)
        # It does not use screenshot coordinates, so it must not require a tracked window.
        self.assertIn("run_command", self.ct.NO_TRACK)

    def test_zero_exit_code_and_stdout_are_passed_through(self):
        result = self._run_python("print('hello-run-command')")
        self.assertFalse(result.is_error)
        self.assertEqual(result.data["exit_code"], 0)
        self.assertFalse(result.data["timed_out"])
        self.assertIn("hello-run-command", result.data["stdout"])
        self.assertIn("hello-run-command", result.text)
        self.assertEqual(result.data["stderr"], "")

    def test_nonzero_exit_code_is_passed_through_not_a_tool_error(self):
        result = self._run_python("import sys; sys.exit(7)")
        self.assertFalse(result.is_error)
        self.assertEqual(result.data["exit_code"], 7)
        self.assertIn("exit_code=7", result.text)

    def test_stderr_is_captured(self):
        result = self._run_python("import sys; print('oops-stderr', file=sys.stderr)")
        self.assertFalse(result.is_error)
        self.assertIn("oops-stderr", result.data["stderr"])
        self.assertIn("oops-stderr", result.text)

    def test_timeout_kills_the_process_and_reports_timed_out(self):
        marker = Path(self.temp_dir.name) / "run_command_timeout_marker.txt"
        code = (
            "import pathlib, time\n"
            "time.sleep(1.0)\n"
            f"pathlib.Path({str(marker)!r}).write_text('finished')\n")
        started = time.monotonic()
        result = self._run_python(code, timeout_ms=150)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertFalse(result.is_error)
        self.assertTrue(result.data["timed_out"])
        self.assertNotEqual(result.data["exit_code"], 0)  # never a fake success
        self.assertIn("timed out", result.text)
        # The process was killed before reaching the write after its sleep.
        time.sleep(1.2)
        self.assertFalse(marker.exists())

    def test_stdout_is_truncated_at_8000_characters(self):
        result = self._run_python("print('x' * 12000)")
        self.assertTrue(result.data["stdout_truncated"])
        self.assertEqual(len(result.data["stdout"]), 8000)
        self.assertIn("stdout truncated", result.text)
        self.assertIn("stdout truncated: showing first 8000 of ", result.text)
        self.assertIn(" characters]", result.text)

    def test_stderr_is_truncated_at_8000_characters(self):
        result = self._run_python("import sys; print('e' * 12000, file=sys.stderr)")
        self.assertTrue(result.data["stderr_truncated"])
        self.assertEqual(len(result.data["stderr"]), 8000)
        self.assertIn("stderr truncated", result.text)

    def test_invalid_cwd_is_a_clean_tool_error(self):
        missing = Path(self.temp_dir.name) / "does-not-exist"
        result = self._run_python("print('never runs')", cwd=str(missing))
        self.assertTrue(result.is_error)
        self.assertIn("Working directory does not exist", result.text)
        self.assertIsNone(result.data)  # no fake empty result

    def test_unstartable_shell_is_a_clean_tool_error(self):
        with mock.patch.object(self.ct, "_shell_argv",
                               return_value=[str(Path(self.temp_dir.name) / "no-such-shell")]):
            result = self.tools.call("run_command", {"command": "echo hi"})
        self.assertTrue(result.is_error)
        self.assertIn("Could not start shell", result.text)

    def test_cwd_is_honored(self):
        result = self._run_python("import os; print(os.getcwd())",
                                  cwd=self.temp_dir.name)
        self.assertFalse(result.is_error)
        self.assertEqual(os.path.normcase(result.data["stdout"].strip()),
                         os.path.normcase(self.temp_dir.name))

    def test_stdin_is_closed(self):
        result = self._run_python("import sys; print(repr(sys.stdin.read()))")
        self.assertFalse(result.is_error)
        self.assertEqual(result.data["stdout"].strip(), "''")


class ShellSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import computer_tools as ct

        cls.ct = ct

    def test_windows_prefers_pwsh(self):
        def which(name):
            return {"pwsh": r"C:\Program Files\PowerShell\7\pwsh.exe",
                    "powershell": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"}.get(name)

        with mock.patch.object(self.ct.shutil, "which", side_effect=which):
            argv = self.ct._shell_argv("Get-Date", "win32")
        self.assertEqual(argv[0], r"C:\Program Files\PowerShell\7\pwsh.exe")
        self.assertEqual(argv[1:4], ["-NoProfile", "-NonInteractive", "-Command"])
        self.assertTrue(argv[4].endswith("Get-Date"))

    def test_windows_falls_back_to_windows_powershell(self):
        def which(name):
            return r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" if name == "powershell" else None

        with mock.patch.object(self.ct.shutil, "which", side_effect=which):
            argv = self.ct._shell_argv("Get-Date", "win32")
        self.assertEqual(argv[0], r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")

    def test_windows_without_any_powershell_is_a_clean_error(self):
        with mock.patch.object(self.ct.shutil, "which", return_value=None):
            with self.assertRaises(self.ct.ToolError):
                self.ct._shell_argv("Get-Date", "win32")

    def test_macos_and_linux_use_bash_login_shell(self):
        self.assertEqual(self.ct._shell_argv("ls", "darwin"), ["/bin/bash", "-lc", "ls"])
        self.assertEqual(self.ct._shell_argv("ls", "linux"), ["/bin/bash", "-lc", "ls"])

    def test_android_uses_sh(self):
        self.assertEqual(self.ct._shell_argv("ls", "android"), ["sh", "-c", "ls"])


if __name__ == "__main__":
    unittest.main()
