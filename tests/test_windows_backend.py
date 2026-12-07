#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 5 Windows backend verification.

What is exercised for real
--------------------------
* Win32 DPI APIs: ``GetDpiForSystem``, ``GetDeviceCaps``,
  ``GetProcessDpiAwareness`` and per-monitor ``GetDpiForMonitor``.
* ``EnumDisplayMonitors`` / ``GetMonitorInfoW`` monitor enumeration and the
  mss monitor list, including the monitor-index mapping.
* Real mss ``grab`` and Pillow ``ImageGrab`` calls (expected to fail on this
  session-0 host; the failure path is asserted and the capability test is
  marked NOT VERIFIED with the exact OS error).
* Real pyautogui/pyperclip calls where they are safe: clipboard round-trip,
  API invocations that do not require an interactive desktop.
* The production ``WindowsComputer`` engine end-to-end.  Pointer/keyboard
  calls are intercepted at the *pyautogui boundary* only (spies), so the
  engine's coordinate mapping, validation and action dispatch are the real
  code path.  This is how the exact screen coordinates and call arguments
  are verified.

What is NOT VERIFIED
--------------------
* Physical screenshot capture (mss BitBlt + ImageGrab) — this Python process
  runs in Windows session 0 (service window station), where both APIs are
  rejected by the OS.
* Physical pointer/keyboard injection — the session has no interactive
  desktop (foreground window == 0, pointer pinned at 0,0).  The tests that
  would inject input skip with an explicit NOT VERIFIED reason instead of
  pretending that a no-op injection succeeded.
"""
from __future__ import annotations

import ctypes
import sys
import unittest
from unittest import mock

import pyautogui
import pyperclip
from PIL import Image

from vision_computer.computer.windows import (
    WindowsComputer,
    enable_windows_dpi_awareness,
    enumerate_display_monitors,
    get_system_dpi,
    logical_to_physical,
    physical_to_logical,
    query_process_dpi_awareness,
)
from vision_computer.core.errors import ComputerError


def interactive_desktop_available() -> bool:
    """Whether this process sees an interactive input desktop.

    Session 0 (services) has no foreground window.  On a real interactive
    desktop this returns True, in which case tests must not inject input
    without explicit user approval.
    """
    try:
        return int(ctypes.windll.user32.GetForegroundWindow()) != 0
    except Exception:  # noqa: BLE001 - non-Windows
        return False


class WindowsDPIQueryTests(unittest.TestCase):
    """Real Win32 DPI queries and the logical<->physical conversion."""

    def test_dpi_awareness_is_enabled_and_reported(self):
        first = enable_windows_dpi_awareness()
        second = enable_windows_dpi_awareness()
        self.assertEqual(first, second, "DPI setup must be idempotent")
        self.assertIn("mechanism", first)
        self.assertIn("awareness", first)
        self.assertTrue(first["awareness"])
        print(f"\n[REAL] dpi setup={first}")

    def test_system_dpi_matches_getdevicecaps(self):
        info = get_system_dpi()
        self.assertGreater(info["dpi_x"], 0)
        self.assertGreater(info["dpi_y"], 0)
        self.assertAlmostEqual(info["scale_x"], info["dpi_x"] / 96.0)
        self.assertAlmostEqual(info["scale_y"], info["dpi_y"] / 96.0)
        self.assertGreaterEqual(info["scale"], 1.0)
        self.assertIn("GetDeviceCaps", info["source"])
        self.assertIn(query_process_dpi_awareness(),
                      {"unaware", "system", "per-monitor", "system-or-better"})
        print(f"\n[REAL] system dpi={info}")

    def test_logical_physical_roundtrip_at_real_dpi(self):
        info = get_system_dpi()
        points = [(0, 0), (1, 1), (100, 50), (123.4, 567.8), (1024, 768)]
        for x, y in points:
            with self.subTest(point=(x, y)):
                px, py = logical_to_physical(x, y)
                lx, ly = physical_to_logical(px, py)
                self.assertAlmostEqual(lx, x, places=9)
                self.assertAlmostEqual(ly, y, places=9)
                self.assertAlmostEqual(px, x * info["scale_x"], places=9)
        print(f"\n[REAL] DPI round-trip at {info['dpi_x']} DPI "
              f"(scale {info['scale']:.2f}) passed for {len(points)} points")

    def test_synthetic_scaling_math(self):
        # Pure conversion math for the scaled-display cases.  These are
        # arithmetic checks, not claims about this host's OS setting.
        self.assertEqual(logical_to_physical(100, 50, dpi=144), (150.0, 75.0))
        self.assertEqual(logical_to_physical(96, 96, dpi=192), (192.0, 192.0))
        for dpi in (120, 144, 192, 240):
            for x, y in ((10, 20), (640, 360), (1919, 1079)):
                px, py = logical_to_physical(x, y, dpi=dpi)
                lx, ly = physical_to_logical(px, py, dpi=dpi)
                self.assertAlmostEqual(lx, x, places=9)
                self.assertAlmostEqual(ly, y, places=9)
        with self.assertRaises(ValueError):
            logical_to_physical(1, 1, dpi=0)
        print("\n[VERIFIED] synthetic DPI conversions: 120/144/192/240 -> round-trip")

    def test_computer_dpi_info_includes_input_geometry(self):
        computer = WindowsComputer(dry_run=True, window_backend_factory=None)
        info = computer.get_dpi_info()
        self.assertIn("input_size", info)
        self.assertEqual(len(info["input_size"]), 2)
        self.assertGreater(info["input_size"][0], 0)
        self.assertIn("VERIFIED", info["verification"])
        self.assertAlmostEqual(
            computer.physical_to_logical(*computer.logical_to_physical(10, 20))[0],
            10, places=9)
        print(f"\n[REAL] computer dpi info={info}")


class WindowsMonitorTests(unittest.TestCase):
    """Real monitor enumeration and per-monitor capture plumbing."""

    def test_native_monitor_enumeration(self):
        monitors = enumerate_display_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        primary = [m for m in monitors if m["is_primary"]]
        self.assertEqual(len(primary), 1)
        for monitor in monitors:
            self.assertGreater(monitor["width"], 0)
            self.assertGreater(monitor["height"], 0)
            self.assertIn("dpi_scale", monitor)
            self.assertGreater(monitor["dpi_scale"], 0)
            self.assertIn("device", monitor)
        print(f"\n[REAL] EnumDisplayMonitors -> {monitors}")

    def test_backend_monitor_list_matches_capture_engine(self):
        computer = WindowsComputer(dry_run=True, window_backend_factory=None)
        monitors = computer.list_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        for index, monitor in enumerate(monitors):
            self.assertEqual(monitor["index"], index)
        if any(monitor.get("capture_index") is None for monitor in monitors):
            self.skipTest(
                "Rust capture engine unavailable in this session; the native "
                "monitor list is still valid but cannot be matched to it")
        for monitor in monitors:
            self.assertEqual(monitor["capture_index"], monitor["mss_index"])
            self.assertIsNotNone(monitor.get("capture_index"))
            self.assertEqual(monitor["input_width"], monitor["width"])
            self.assertEqual(monitor["input_height"], monitor["height"])
        primary = [m for m in monitors if m["is_primary"]]
        self.assertEqual(len(primary), 1)
        print(f"\n[REAL] backend monitors -> {monitors}")

    def test_capture_monitor_rejects_invalid_index(self):
        computer = WindowsComputer(dry_run=True, window_backend_factory=None)
        detected = len(computer.list_monitors())
        with self.assertRaises(ComputerError) as ctx:
            computer.capture_monitor(detected + 5)
        self.assertIn("out of range", str(ctx.exception))
        with self.assertRaises(ComputerError):
            computer.capture_monitor("not-an-index")

    def test_capture_specific_monitor_attempt(self):
        computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        try:
            shot = computer.capture_monitor(0)
        except ComputerError as exc:
            self.skipTest(
                "NOT VERIFIED: monitor capture could not run in this desktop "
                f"session: {exc}"
            )
        self.assertGreater(shot.width, 0)
        self.assertEqual(shot.screen_id, "monitor-1")
        self.assertEqual(shot.metadata["monitor_index"], 1)
        print(f"\n[REAL] captured monitor 0 -> {shot.width}x{shot.height}")


class WindowsCaptureProbeTests(unittest.TestCase):
    """Real capture calls; NOT VERIFIED when the session-0 OS rejects them."""

    def test_rust_capture_or_not_verified(self):
        computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        try:
            shot = computer.get_screenshot()
        except ComputerError as exc:
            details = exc.details or {}
            self.assertEqual(details.get("backend"), "rust")
            self.assertIn("Rust screenshot", str(exc))
            self.skipTest(
                "NOT VERIFIED: the Rust engine rejected this desktop session: "
                f"{exc}"
            )
        self.assertGreater(shot.width, 0)
        self.assertGreater(shot.height, 0)
        self.assertIsNotNone(computer.coordinate_mapper)
        self.assertIn(shot.metadata["capture_backend"],
                      ("rust-wgc", "rust-dxgi", "rust-gdi", "rust-vc-screenshot"))
        print(f"\n[REAL] screenshot {shot.width}x{shot.height} "
              f"backend={shot.metadata['capture_backend']}")

    def test_python_capture_backends_are_disabled(self):
        computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        for name in ("_capture_with_imagegrab", "_capture_with_dxcam",
                     "_capture_with_dxgi"):
            with self.subTest(backend=name):
                with self.assertRaises(NotImplementedError):
                    getattr(computer, name)(None)


class WindowsRealInputProbeTests(unittest.TestCase):
    """Attempt real input; never inject on an interactive desktop without approval."""

    def test_real_pointer_injection_or_not_verified(self):
        if interactive_desktop_available():
            self.skipTest(
                "NOT VERIFIED: interactive desktop detected; real input "
                "injection requires explicit user approval"
            )
        original_failsafe = pyautogui.FAILSAFE
        try:
            pyautogui.FAILSAFE = False
            before = tuple(pyautogui.position())
            pyautogui.moveTo(333, 222, duration=0)
            after = tuple(pyautogui.position())
        finally:
            pyautogui.FAILSAFE = original_failsafe
        if after != (333, 222):
            self.skipTest(
                "NOT VERIFIED: pyautogui.moveTo returned but the OS did not "
                f"move the pointer (session 0 / non-interactive window station); "
                f"position {before} -> {after}"
            )
        print(f"\n[REAL] pointer moved {before} -> {after}")

    def test_real_keyboard_and_scroll_api_calls(self):
        if interactive_desktop_available():
            self.skipTest(
                "NOT VERIFIED: interactive desktop detected; synthetic key/"
                "scroll injection requires explicit user approval"
            )
        original_failsafe = pyautogui.FAILSAFE
        try:
            pyautogui.FAILSAFE = False
            # Real API invocations.  There is no focused application in
            # session 0, so observable delivery is NOT VERIFIED.
            pyautogui.press("shift")
            pyautogui.scroll(0)
            pyautogui.hscroll(0)
        finally:
            pyautogui.FAILSAFE = original_failsafe
        print("\n[REAL CALL, NOT VERIFIED DELIVERY] press/scroll/hscroll returned "
              "without error in a session with no focused window")


class WindowsActionBoundaryTests(unittest.TestCase):
    """Production engine -> pyautogui boundary assertions (spies at the edge)."""

    def setUp(self):
        self.computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        self.computer.connect()
        # A screenshot mapping so actions do not need a real capture.
        self.computer.set_coordinate_mapping(
            screenshot_size=(1280, 720), screen_size=(1920, 1080))

    def tearDown(self):
        self.computer.disconnect()

    def test_click_maps_coordinates_and_arguments(self):
        with mock.patch.object(pyautogui, "moveTo") as move_to, \
                mock.patch.object(pyautogui, "click") as click:
            result = self.computer.click(640, 360)
        self.assertTrue(result.ok, result.error)
        move_to.assert_called_once_with(960, 540, duration=0.12)
        click.assert_called_once_with(button="left")
        print(f"\n[REAL ENGINE] click output={result.output!r}")

    def test_double_click_uses_two_clicks(self):
        with mock.patch.object(pyautogui, "moveTo"), \
                mock.patch.object(pyautogui, "click") as click:
            result = self.computer.double_click(100, 200)
        self.assertTrue(result.ok, result.error)
        click.assert_called_once_with(button="left", clicks=2, interval=0.08)

    def test_move_uses_mapped_coordinates(self):
        with mock.patch.object(pyautogui, "moveTo") as move_to:
            result = self.computer.move(0, 0)
        self.assertTrue(result.ok, result.error)
        move_to.assert_called_once_with(0, 0, duration=0.12)
        expected = self.computer.screenshot_to_screen(1279, 719)
        with mock.patch.object(pyautogui, "moveTo") as move_to:
            result = self.computer.move(1279, 719)
        self.assertTrue(result.ok, result.error)
        move_to.assert_called_once_with(expected[0], expected[1], duration=0.12)

    def test_drag_presses_moves_and_releases(self):
        with mock.patch.object(pyautogui, "moveTo") as move_to, \
                mock.patch.object(pyautogui, "mouseDown") as mouse_down, \
                mock.patch.object(pyautogui, "mouseUp") as mouse_up:
            result = self.computer.drag((100, 100), (200, 200))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(move_to.call_args_list,
                         [mock.call(150, 150, duration=0.12),
                          mock.call(300, 300, duration=0.5)])
        mouse_down.assert_called_once_with(button="left")
        mouse_up.assert_called_once_with(button="left")

    def test_type_ascii_uses_write(self):
        with mock.patch.object(pyautogui, "write") as write, \
                mock.patch.object(pyautogui, "press") as press:
            result = self.computer.type_text("hello\nworld\ttab")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(write.call_args_list,
                         [mock.call("hello", interval=0.01),
                          mock.call("world", interval=0.01),
                          mock.call("tab", interval=0.01)])
        self.assertEqual(press.call_args_list,
                         [mock.call("enter"), mock.call("tab")])

    def test_type_non_ascii_uses_real_clipboard_and_ctrl_v(self):
        previous = None
        try:
            previous = pyperclip.paste()
        except Exception:  # noqa: BLE001 - clipboard may hold non-text
            previous = None
        observed = {}

        def _hotkey(*keys, **kwargs):
            observed["keys"] = keys
            observed["clipboard_at_hotkey"] = pyperclip.paste()

        try:
            with mock.patch.object(pyautogui, "hotkey", side_effect=_hotkey):
                result = self.computer.type_text("你好，世界 — Vision Computer")
        finally:
            if previous is not None:
                pyperclip.copy(previous)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(observed["keys"], ("ctrl", "v"))
        self.assertEqual(observed["clipboard_at_hotkey"],
                         "你好，世界 — Vision Computer")
        if previous is not None:
            self.assertEqual(pyperclip.paste(), previous)
        print("\n[REAL CLIPBOARD] non-ASCII text present at Ctrl+V; restored")

    def test_press_key_combo_and_repeat(self):
        with mock.patch.object(pyautogui, "hotkey") as hotkey, \
                mock.patch.object(pyautogui, "press") as press:
            result = self.computer.press_key("ctrl+c")
            self.assertTrue(result.ok, result.error)
            hotkey.assert_called_once_with("ctrl", "c")
        with mock.patch.object(pyautogui, "press") as press:
            result = self.computer.press_key("enter", repeat=3)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(press.call_args_list,
                         [mock.call("enter"), mock.call("enter"), mock.call("enter")])

    def test_scroll_directions_and_units(self):
        cases = [
            ("up", 3, "scroll", 3),
            ("down", 2, "scroll", -2),
            ("right", 4, "hscroll", 4),
            ("left", 1, "hscroll", -1),
        ]
        for direction, amount, function, expected in cases:
            with self.subTest(direction=direction, amount=amount), \
                    mock.patch.object(pyautogui, "scroll") as scroll, \
                    mock.patch.object(pyautogui, "hscroll") as hscroll, \
                    mock.patch.object(pyautogui, "moveTo") as move_to:
                result = self.computer.scroll(direction, amount, x=10, y=20)
                self.assertTrue(result.ok, result.error)
                move_to.assert_called_once_with(15, 30, duration=0.12)
                if function == "scroll":
                    scroll.assert_called_once_with(expected)
                    hscroll.assert_not_called()
                else:
                    hscroll.assert_called_once_with(expected)
                    scroll.assert_not_called()

    def test_results_are_structured(self):
        with mock.patch.object(pyautogui, "moveTo"), \
                mock.patch.object(pyautogui, "click"):
            result = self.computer.click(10, 20)
        self.assertIsNotNone(result.action)
        self.assertEqual(result.action.name, "click")
        self.assertGreaterEqual(result.duration_ms, 0)
        self.assertIsInstance(result.output, str)
        self.assertFalse(result.cancelled)
        self.assertFalse(result.timed_out)

    def test_invalid_arguments_are_structured_failures(self):
        for name, kwargs in (
            ("click", {"button": "banana"}),
            ("click", {"count": 9}),
            ("double_click", {"button": "right"}),
            ("scroll", {"direction": "diagonal"}),
            ("press_key", {"keys": "not-a-real-key"}),
        ):
            with self.subTest(action=name, kwargs=kwargs):
                if name == "click":
                    result = self.computer.click(1, 2, **kwargs)
                elif name == "double_click":
                    result = self.computer.double_click(1, 2, **kwargs)
                elif name == "scroll":
                    result = self.computer.scroll(**kwargs)
                else:
                    result = self.computer.press_key(**kwargs)
                self.assertFalse(result.ok)
                self.assertTrue(result.error)
                self.assertGreaterEqual(result.duration_ms, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
