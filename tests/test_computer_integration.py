#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 2 integration tests for the Computer Engine.

What is *real* here
-------------------
* pyautogui.size() / pyautogui.position() are read from the live desktop.
* mss monitor enumeration is executed against the live display server.
* pyperclip copy/paste uses the real OS clipboard.
* Every test drives the production Computer Engine (`computer.desktop`,
  `computer.base`, platform backend) end to end.  Coordinate mapping,
  action dispatch, validation, timeout/cancellation and clipboard handling
  are not mocked.

What is *intercepted* (and why)
-------------------------------
The terminal pyautogui input calls (moveTo, click, mouseDown, mouseUp, write,
hotkey, press, scroll, hscroll) are replaced with spies in the click/drag/
keyboard/scroll tests.  This is deliberate:

* the brief forbids real clicks without user approval;
* this host's pointer is parked at (0, 0), so pyautogui's fail-safe refuses
  any synthetic movement/click anyway.

The spies let us assert the exact screen coordinates and arguments the
production engine passes to pyautogui.  They do not replace any engine logic.

What is NOT VERIFIED here
-------------------------
* Real screenshot capture: the session rejects both mss BitBlt and Pillow
  ImageGrab ("screen grab failed").  The dedicated test skips with a NOT
  VERIFIED reason and the failure path is asserted to be a structured
  ``ComputerError``.
* Real physical input injection (clicks/keys typed into applications): no
  interactive desktop session was available.

Run from the repository root:

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pyautogui  # noqa: E402
import pyperclip  # noqa: E402

from vision_computer.computer import get_computer  # noqa: E402
from vision_computer.computer import desktop as desktop_module  # noqa: E402
from vision_computer.computer.desktop import new_mss_session  # noqa: E402
from vision_computer.core.errors import ComputerError  # noqa: E402


class RealEnvironmentProbeTests(unittest.TestCase):
    """Facts read from the live environment; no input injection."""

    def test_real_pyautogui_size_and_position(self):
        size = pyautogui.size()
        position = pyautogui.position()
        self.assertGreater(int(size[0]), 0)
        self.assertGreater(int(size[1]), 0)
        self.assertIsInstance(int(position.x), int)
        self.assertIsInstance(int(position.y), int)
        print(f"\n[REAL] pyautogui.size={size} position={position} "
              f"failsafe={pyautogui.FAILSAFE}")

    def test_real_mss_monitor_enumeration(self):
        try:
            with new_mss_session() as sct:
                monitors = [dict(m) for m in sct.monitors]
        except Exception as exc:  # noqa: BLE001 - environment dependent
            self.skipTest(f"NOT VERIFIED: mss monitor enumeration failed: "
                          f"{type(exc).__name__}: {exc}")
        self.assertGreaterEqual(len(monitors), 1)
        print(f"\n[REAL] mss monitors={monitors}")

    def test_real_clipboard_roundtrip(self):
        try:
            previous = pyperclip.paste()
        except Exception:  # noqa: BLE001 - clipboard may hold non-text
            previous = None
        probe = "VisionComputer-Phase2-clipboard-你好"
        try:
            pyperclip.copy(probe)
            self.assertEqual(pyperclip.paste(), probe)
        finally:
            if previous is not None:
                pyperclip.copy(previous)
        print("\n[REAL] pyperclip copy/paste round-trip succeeded")


class ScreenshotIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.computer = get_computer(dry_run=False)
        self.computer.connect()

    def tearDown(self):
        self.computer.disconnect()

    def test_real_screenshot_capture(self):
        try:
            shot = self.computer.get_screenshot()
        except Exception as exc:  # noqa: BLE001 - environment dependent
            self.skipTest(
                "NOT VERIFIED: real screenshot capture unavailable in this "
                f"desktop session: {type(exc).__name__}: {exc}"
            )
        self.assertGreater(shot.width, 0)
        self.assertGreater(shot.height, 0)
        self.assertEqual(shot.device_id, self.computer.device.id)
        self.assertIsNotNone(self.computer.coordinate_mapper)
        transform = self.computer.coordinate_mapper.transform
        self.assertEqual(transform.screenshot_size, (shot.width, shot.height))
        print(f"\n[REAL] screenshot {shot.width}x{shot.height} "
              f"backend={shot.metadata.get('capture_backend')} "
              f"dpi={shot.metadata.get('dpi_scale')}")

    def test_screenshot_capture_failure_is_structured(self):
        try:
            self.computer.get_screenshot()
        except ComputerError as exc:
            details = exc.details or {}
            self.assertEqual(details.get("backend"), "rust")
            self.assertIn("Rust screenshot", str(exc))
            print(f"\n[NOT VERIFIED -> structured Rust failure PASS] {exc}")
            return
        self.skipTest("capture succeeded; structured failure path not exercised")


class PointerMappingIntegrationTests(unittest.TestCase):
    """Real engine + mapping; pyautogui terminal calls are spies."""

    def setUp(self):
        self.computer = get_computer(dry_run=False)
        self.computer.connect()
        # 1280x720 model image over a 1920x1080 desktop -> 1.5x scale.
        self.computer.set_coordinate_mapping(
            screenshot_size=(1280, 720), screen_size=(1920, 1080),
            origin=(0.0, 0.0), dpi_scale=2.0,
        )

    def tearDown(self):
        self.computer.disconnect()

    def test_click_coordinate_mapping_reaches_pyautogui(self):
        with mock.patch.object(desktop_module.pyautogui, "moveTo") as move_to, \
                mock.patch.object(desktop_module.pyautogui, "click") as click:
            result = self.computer.click(640, 360)
        self.assertTrue(result.ok, result.error)
        move_to.assert_called_once()
        args, kwargs = move_to.call_args
        self.assertEqual(args, (960, 540))
        self.assertEqual(kwargs.get("duration"), 0.12)
        click.assert_called_once()
        self.assertEqual(click.call_args.kwargs.get("button"), "left")
        print("\n[REAL->INTERCEPTED] click(640,360) -> pyautogui (960,540)")

    def test_right_click_and_double_click_mapping(self):
        with mock.patch.object(desktop_module.pyautogui, "moveTo"), \
                mock.patch.object(desktop_module.pyautogui, "click") as click:
            right = self.computer.click(320, 180, button="right")
            self.assertTrue(right.ok, right.error)
            self.assertEqual(click.call_args.kwargs.get("button"), "right")

            double = self.computer.double_click(320, 180)
            self.assertTrue(double.ok, double.error)
            self.assertEqual(click.call_args.kwargs.get("button"), "left")
            self.assertEqual(click.call_args.kwargs.get("clicks"), 2)

    def test_move_coordinate_mapping_reaches_pyautogui(self):
        with mock.patch.object(desktop_module.pyautogui, "moveTo") as move_to:
            result = self.computer.move(100, 50)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(move_to.call_args.args, (150, 75))

    def test_drag_coordinate_mapping_reaches_pyautogui(self):
        with mock.patch.object(desktop_module.pyautogui, "moveTo") as move_to, \
                mock.patch.object(desktop_module.pyautogui, "mouseDown") as down, \
                mock.patch.object(desktop_module.pyautogui, "mouseUp") as up:
            result = self.computer.drag((100, 100), (200, 200))
        self.assertTrue(result.ok, result.error)
        self.assertEqual([c.args for c in move_to.call_args_list],
                         [(150, 150), (300, 300)])
        down.assert_called_once_with(button="left")
        up.assert_called_once_with(button="left")
        print("\n[REAL->INTERCEPTED] drag mapped to (150,150)->(300,300)")

    def test_real_pointer_move_not_verified(self):
        position = pyautogui.position()
        if pyautogui.FAILSAFE and int(position.x) == 0 and int(position.y) == 0:
            self.skipTest(
                "NOT VERIFIED: pointer is parked at the (0,0) fail-safe corner; "
                "this non-interactive session cannot accept synthetic movement"
            )
        try:
            result = self.computer.move(100, 100)
            self.assertTrue(result.ok, result.error)
        finally:
            try:
                pyautogui.moveTo(position.x, position.y, duration=0)
            except Exception:  # noqa: BLE001
                pass


class KeyboardAndWheelIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.computer = get_computer(dry_run=False)
        self.computer.connect()

    def tearDown(self):
        self.computer.disconnect()

    def test_type_text_ascii_uses_pyautogui_write(self):
        with mock.patch.object(desktop_module.pyautogui, "write") as write:
            result = self.computer.type_text("Hello 123")
        self.assertTrue(result.ok, result.error)
        write.assert_called_once_with("Hello 123", interval=0.01)

    def test_type_text_newline_and_tab_use_key_presses(self):
        with mock.patch.object(desktop_module.pyautogui, "write") as write, \
                mock.patch.object(desktop_module.pyautogui, "press") as press:
            result = self.computer.type_text("a\nb\tc")
        self.assertTrue(result.ok, result.error)
        self.assertEqual([c.args[0] for c in write.call_args_list], ["a", "b", "c"])
        self.assertEqual([c.args[0] for c in press.call_args_list], ["enter", "tab"])

    def test_type_text_non_ascii_uses_real_clipboard(self):
        try:
            previous = pyperclip.paste()
        except Exception:  # noqa: BLE001 - clipboard may hold non-text data
            previous = None
        seen: dict = {}

        def fake_hotkey(*keys, **kwargs):
            seen["keys"] = keys
            seen["clipboard_at_paste"] = pyperclip.paste()
            return None

        text = "你好，世界 — Vision Computer"
        try:
            with mock.patch.object(desktop_module.pyautogui, "hotkey",
                                   side_effect=fake_hotkey):
                result = self.computer.type_text(text)
        finally:
            if previous is not None:
                pyperclip.copy(previous)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(seen["clipboard_at_paste"], text)
        self.assertEqual(seen["keys"], (self.computer._paste_hotkey, "v"))
        if previous is not None:
            self.assertEqual(pyperclip.paste(), previous)
        print("\n[REAL clipboard] non-ASCII text reached the paste hotkey intact")

    def test_press_key_reaches_pyautogui(self):
        with mock.patch.object(desktop_module.pyautogui, "press") as press, \
                mock.patch.object(desktop_module.pyautogui, "hotkey") as hotkey:
            single = self.computer.press_key("enter")
            combo = self.computer.press_key("ctrl+c", repeat=2)
        self.assertTrue(single.ok, single.error)
        self.assertTrue(combo.ok, combo.error)
        press.assert_called_once_with("enter")
        self.assertEqual([c.args for c in hotkey.call_args_list],
                         [("ctrl", "c"), ("ctrl", "c")])

    def test_scroll_reaches_pyautogui(self):
        unit = int(self.computer.executor.scroll_unit)
        with mock.patch.object(desktop_module.pyautogui, "scroll") as scroll, \
                mock.patch.object(desktop_module.pyautogui, "hscroll") as hscroll:
            for direction in ("up", "down", "left", "right"):
                result = self.computer.scroll(direction, 2)
                self.assertTrue(result.ok, result.error)
        self.assertEqual([c.args[0] for c in scroll.call_args_list],
                         [2 * unit, -2 * unit])
        self.assertEqual([c.args[0] for c in hscroll.call_args_list],
                         [-2 * unit, 2 * unit])


if __name__ == "__main__":
    unittest.main(verbosity=2)
