#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 2 unit tests for the Computer Engine.

Covers, with real production code paths (no mocked engine logic):

* screenshot <-> screen coordinate conversion (scale, origin, rotation, DPI)
* Device / Screen / Capability / Screenshot / Action / ActionResult models
* capability inspection on real backend objects
* action dispatch and argument validation (dry-run mode)
* timeout enforcement (short timeout) and overlap protection
* cancellation tokens (before and during execution)
* structured action logging, including error stack traces

Run from the repository root:

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_computer.computer.base import BaseComputer, CancellationToken, CoordinateMapper  # noqa: E402
from vision_computer.computer.linux import LinuxComputer  # noqa: E402
from vision_computer.computer.macos import MacOSComputer  # noqa: E402
from vision_computer.computer.windows import WindowsComputer  # noqa: E402
from vision_computer.core.errors import CoordinateError  # noqa: E402
from vision_computer.core.models import (  # noqa: E402
    Action,
    ActionResult,
    BBox,
    Capability,
    CapabilityName,
    CoordinateSpace,
    CoordinateTransform,
    Device,
    Screen,
    Screenshot,
)


# ---------------------------------------------------------------------------
# Helper computer used to exercise BaseComputer without touching the desktop
# ---------------------------------------------------------------------------

class _EngineTestComputer(BaseComputer):
    """A real BaseComputer subclass with deterministic `_perform` primitives.

    This is *not* a fake of the engine: coordinate mapping, timeout,
    cancellation, result construction, metrics, events and logging are all the
    production implementations from ``computer.base``.
    """

    def __init__(self, **kwargs):
        capabilities = [
            Capability("screenshot", True),
            Capability("pointer", True),
            Capability("keyboard", True),
            Capability("multi_monitor", False),
        ]
        device = Device(id="test:primary", name="test desktop", platform="test",
                        capabilities=capabilities)
        super().__init__(device, capabilities, **kwargs)

    def get_screenshot(self, *, region=None, save_path=None) -> Screenshot:
        return Screenshot(image=None, width=100, height=100, version=1,
                          screen_id="test-screen")

    def _perform(self, action: Action):
        if action.name == "fast":
            return "fast-ok"
        if action.name == "echo":
            return dict(action.arguments)
        if action.name == "sleep":
            time.sleep(float(action.arguments.get("seconds", 0.1)))
            return "slept"
        if action.name == "loop":
            for _ in range(400):
                self._check_cancelled("loop")
                time.sleep(0.005)
            return "looped"
        if action.name == "fail":
            raise RuntimeError("boom")
        raise ValueError(f"unsupported action: {action.name}")


class _FakeImage:
    """Minimal image object with the two attributes Screenshot inspects."""

    size = (640, 480)

    def __repr__(self) -> str:  # pragma: no cover - repr not relevant
        return "<fake-image>"


# ---------------------------------------------------------------------------
# Coordinate conversion
# ---------------------------------------------------------------------------

class CoordinateMapperTests(unittest.TestCase):
    def test_identity_mapping(self):
        mapper = CoordinateMapper(screenshot_size=(1280, 720), screen_size=(1280, 720))
        self.assertEqual(mapper.screenshot_to_screen(0, 0), (0.0, 0.0))
        self.assertEqual(mapper.screenshot_to_screen(640, 360), (640.0, 360.0))
        self.assertEqual(mapper.screen_to_screenshot(640, 360), (640.0, 360.0))
        self.assertEqual(mapper.screenshot_to_screen_int(1279, 719), (1279, 719))
        self.assertEqual(mapper.screen_to_screenshot_int(1279, 719), (1279, 719))

    def test_model_downscale_to_screen(self):
        # A 1920x1080 desktop resized to a 1280x720 model image: 1.5x factor.
        mapper = CoordinateMapper(screenshot_size=(1280, 720), screen_size=(1920, 1080))
        self.assertAlmostEqual(mapper.scale[0], 1.5)
        self.assertAlmostEqual(mapper.scale[1], 1.5)
        self.assertEqual(mapper.screenshot_to_screen(640, 360), (960.0, 540.0))
        self.assertEqual(mapper.screen_to_screenshot(960, 540), (640.0, 360.0))

    def test_dpi_scaling_and_negative_origin(self):
        # Secondary monitor left of the primary: screen x is negative.
        mapper = CoordinateMapper(
            screenshot_size=(960, 540),
            screen_size=(1920, 1080),
            origin=(-1920.0, 0.0),
            dpi_scale=2.0,
        )
        self.assertEqual(mapper.screenshot_to_screen(0, 0), (-1920.0, 0.0))
        self.assertEqual(mapper.screenshot_to_screen(480, 270), (-960.0, 540.0))
        self.assertEqual(mapper.screen_to_screenshot(-1920, 0), (0.0, 0.0))
        self.assertEqual(mapper.screen_to_screenshot(-960, 540), (480.0, 270.0))
        self.assertEqual(mapper.transform.dpi_scale, 2.0)

    def test_integer_clamping_at_edges(self):
        mapper = CoordinateMapper(
            screenshot_size=(100, 100), screen_size=(200, 200), origin=(10, 20))
        # Right/bottom edge clamps to the last addressable screen pixel.
        self.assertEqual(mapper.screenshot_to_screen_int(100, 100), (209, 219))
        self.assertEqual(mapper.screen_to_screenshot_int(10, 20), (0, 0))
        self.assertEqual(mapper.screen_to_screenshot_int(209, 219), (99, 99))

    def test_rotation_90_roundtrip(self):
        # Portrait screen (1080x1920) rotated clockwise into a 1920x1080 shot.
        mapper = CoordinateMapper(
            screenshot_size=(1920, 1080), screen_size=(1080, 1920), rotation=90)
        self.assertEqual(mapper.screenshot_to_screen(0, 0), (0.0, 1920.0))
        self.assertEqual(mapper.screenshot_to_screen(1920, 0), (0.0, 0.0))
        self.assertEqual(mapper.screenshot_to_screen(0, 1080), (1080.0, 1920.0))
        self.assertEqual(mapper.screenshot_to_screen(1920, 1080), (1080.0, 0.0))
        self.assertEqual(mapper.screenshot_to_screen(960, 540), (540.0, 960.0))
        for point in [(0, 0), (1920, 0), (0, 1080), (1920, 1080), (960, 540), (123, 456)]:
            back = mapper.screen_to_screenshot(*mapper.screenshot_to_screen(*point))
            self.assertAlmostEqual(back[0], point[0])
            self.assertAlmostEqual(back[1], point[1])

    def test_rotation_180_and_270_roundtrip(self):
        mapper180 = CoordinateMapper(
            screenshot_size=(200, 100), screen_size=(200, 100), rotation=180)
        self.assertEqual(mapper180.screenshot_to_screen(0, 0), (200.0, 100.0))
        self.assertEqual(mapper180.screenshot_to_screen(200, 100), (0.0, 0.0))
        self.assertEqual(mapper180.screenshot_to_screen(100, 50), (100.0, 50.0))

        mapper270 = CoordinateMapper(
            screenshot_size=(1920, 1080), screen_size=(1080, 1920), rotation=270)
        self.assertEqual(mapper270.screenshot_to_screen(0, 0), (1080.0, 0.0))
        self.assertEqual(mapper270.screenshot_to_screen(1920, 0), (1080.0, 1920.0))
        for point in [(0, 0), (1920, 0), (0, 1080), (1920, 1080), (960, 540)]:
            back = mapper270.screen_to_screenshot(*mapper270.screenshot_to_screen(*point))
            self.assertAlmostEqual(back[0], point[0])
            self.assertAlmostEqual(back[1], point[1])

    def test_invalid_configuration_and_bounds(self):
        with self.assertRaises(CoordinateError):
            CoordinateMapper(screenshot_size=(0, 100), screen_size=(100, 100))
        with self.assertRaises(CoordinateError):
            CoordinateMapper(screenshot_size=(100, 100), screen_size=(100, 0))
        with self.assertRaises(CoordinateError):
            CoordinateMapper(screenshot_size=(100, 100), screen_size=(100, 100), rotation=45)
        with self.assertRaises(CoordinateError):
            CoordinateMapper(screenshot_size=(100, 100), screen_size=(100, 100), dpi_scale=0)

        mapper = CoordinateMapper(screenshot_size=(100, 100), screen_size=(200, 200))
        with self.assertRaises(CoordinateError):
            mapper.screenshot_to_screen(101, 10)
        with self.assertRaises(CoordinateError):
            mapper.screen_to_screenshot(201, 10)
        # Explicitly disabling validation is allowed (used for diagnostics).
        self.assertEqual(mapper.screenshot_to_screen(101, 10, validate=False), (202.0, 20.0))

    def test_transform_model(self):
        mapper = CoordinateMapper(
            screenshot_size=(960, 540), screen_size=(1920, 1080),
            origin=(100.0, 50.0), rotation=90, dpi_scale=2.0)
        transform = mapper.transform
        self.assertIsInstance(transform, CoordinateTransform)
        self.assertEqual(transform.origin, (100.0, 50.0))
        self.assertEqual(transform.scale, (2.0, 2.0))
        self.assertEqual(transform.rotation, 90)
        self.assertEqual(transform.screenshot_size, (960, 540))
        json.dumps(transform.to_dict())

    def test_base_computer_coordinate_helpers(self):
        computer = _EngineTestComputer()
        mapper = computer.set_coordinate_mapping(
            screenshot_size=(100, 100), screen_size=(200, 200), origin=(10, 20))
        self.assertIs(computer.coordinate_mapper, mapper)
        self.assertEqual(computer.screenshot_to_screen(50, 50), (110, 120))
        self.assertEqual(computer.screen_to_screenshot(110, 120), (50, 50))
        self.assertEqual(computer.to_screen_coordinates(50, 50), (110, 120))
        self.assertEqual(computer.to_screenshot_coordinates(110, 120), (50, 50))

    def test_coordinate_space_aliases(self):
        self.assertIs(CoordinateSpace.from_value("pixel"), CoordinateSpace.SCREENSHOT_PIXEL)
        self.assertIs(CoordinateSpace.from_value("screen"), CoordinateSpace.SCREEN_PIXEL)
        self.assertIs(CoordinateSpace.from_value("norm1000"), CoordinateSpace.NORMALIZED_1000)
        with self.assertRaises(ValueError):
            CoordinateSpace.from_value("banana")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class ModelValidationTests(unittest.TestCase):
    def test_screen_validation_and_dpi(self):
        screen = Screen("main", width=1920, height=1080, scale=1.5)
        self.assertEqual(screen.size, (1920, 1080))
        self.assertEqual(screen.dpi, 144.0)
        self.assertEqual(screen.dpi_scale, 1.5)
        self.assertEqual(Screen("retina", dpi=192).dpi_scale, 2.0)
        self.assertTrue(screen.primary)

        with self.assertRaises(ValueError):
            Screen("")
        with self.assertRaises(ValueError):
            Screen("s", width=-1)
        with self.assertRaises(ValueError):
            Screen("s", height=-1)
        with self.assertRaises(ValueError):
            Screen("s", scale=0)
        with self.assertRaises(ValueError):
            Screen("s", rotation=45)

    def test_device_validation(self):
        device = Device(
            "desk:1", "desk", "windows",
            screens=[Screen("a", primary=True), Screen("b", primary=False)],
            capabilities=[Capability(CapabilityName.SCREENSHOT), Capability("pointer")],
        )
        self.assertEqual(device.primary_screen.id, "a")
        self.assertIs(device.get_screen("b"), device.screens[1])
        self.assertIsNone(device.get_screen("missing"))
        self.assertTrue(device.has_capability("screenshot"))
        self.assertFalse(device.has_capability("nonsense"))
        json.dumps(device.to_dict())

        with self.assertRaises(ValueError):
            Device("")
        with self.assertRaises(ValueError):
            Device("d", screens=[Screen("a"), Screen("a")])
        with self.assertRaises(ValueError):
            Device("d", screens=[Screen("a", primary=True), Screen("b", primary=True)])
        with self.assertRaises(TypeError):
            Device("d", screens=["not-a-screen"])
        with self.assertRaises(TypeError):
            Device("d", capabilities=["not-a-capability"])

    def test_capability_model_and_checking(self):
        cap = Capability(CapabilityName.WINDOW, supported=True, details={"backend": "win32"})
        self.assertEqual(cap.name, "window")
        self.assertEqual(cap.version, "1.0")
        self.assertEqual(cap.to_dict(), {"name": "window", "supported": True,
                                         "version": "1.0",
                                         "details": {"backend": "win32"}})
        with self.assertRaises(ValueError):
            Capability("")

        device = Device("d", capabilities=[cap])
        self.assertTrue(device.has_capability("window"))
        self.assertFalse(device.has_capability("screenshot"))

    def test_screenshot_model(self):
        image = _FakeImage()
        shot = Screenshot(image=image, version=3, screen_id=7)
        self.assertEqual((shot.width, shot.height), (640, 480))
        self.assertEqual(shot.size, (640, 480))
        self.assertEqual(shot.screen_id, "7")
        self.assertEqual(shot.timestamp, shot.captured_at)
        payload = shot.to_dict()
        self.assertEqual(payload["width"], 640)
        self.assertEqual(payload["version"], 3)
        self.assertNotIn("image", payload)
        json.dumps(payload)

        with self.assertRaises(ValueError):
            Screenshot(width=-1)
        with self.assertRaises(ValueError):
            Screenshot(version=-1)

    def test_action_model(self):
        action = Action("click", {"x": 1, "y": 2}, timeout=1.5)
        self.assertEqual(action.type, "click")
        self.assertEqual(action.parameters, {"x": 1, "y": 2})
        self.assertEqual(action.timeout, 1.5)
        payload = action.to_dict()
        self.assertEqual(payload["timeout"], 1.5)
        json.dumps(payload)

        with self.assertRaises(ValueError):
            Action("")
        with self.assertRaises(ValueError):
            Action("click", timeout=-1)
        with self.assertRaises(ValueError):
            Action("click", timeout="soon")

    def test_action_result_model(self):
        action = Action("click", {"x": 1, "y": 2})
        result = ActionResult(action=action, output="done", duration_ms=12.5)
        self.assertTrue(result.ok)
        self.assertTrue(result.success)
        self.assertEqual(result.duration, 12.5)
        self.assertIsNone(result.screenshot_version)

        shot = Screenshot(width=10, height=10, version=9)
        with_shot = ActionResult(action=action, screenshot=shot)
        self.assertEqual(with_shot.screenshot_version, 9)

        metadata_only = ActionResult(action=action, metadata={"screenshot_version": 4})
        self.assertEqual(metadata_only.screenshot_version, 4)

        cancelled = ActionResult(action=action, cancelled=True)
        self.assertFalse(cancelled.ok)
        timed_out = ActionResult(action=action, timed_out=True)
        self.assertFalse(timed_out.ok)

        with self.assertRaises(ValueError):
            ActionResult(action=action, duration_ms=-1)
        json.dumps(result.to_dict())

    def test_bbox_model(self):
        box = BBox.from_xyxy(10, 20, 30, 50)
        self.assertEqual(box.as_xyxy(), (10.0, 20.0, 30.0, 50.0))
        self.assertEqual(box.center, (20.0, 35.0))
        self.assertTrue(box.contains(20, 35))
        self.assertFalse(box.contains(0, 0))
        with self.assertRaises(ValueError):
            BBox(0, 0, -1, 10)


# ---------------------------------------------------------------------------
# Capabilities on the real backends
# ---------------------------------------------------------------------------

class BackendCapabilityTests(unittest.TestCase):
    def test_windows_capabilities(self):
        computer = WindowsComputer(dry_run=True)
        names = {cap.name: cap for cap in computer.get_capabilities()}
        for required in ("screenshot", "pointer", "keyboard", "clipboard", "window"):
            self.assertIn(required, names)
            self.assertTrue(names[required].supported)
        self.assertFalse(names["multi_monitor"].supported)
        self.assertTrue(computer.supports("screenshot"))
        self.assertTrue(computer.supports("timeout"))
        self.assertTrue(computer.supports("cancellation"))
        self.assertFalse(computer.supports("wayland"))
        self.assertFalse(computer.supports("nonsense"))
        self.assertTrue(computer.device.has_capability("pointer"))
        self.assertEqual(computer.platform, "windows")
        self.assertEqual(computer.verification_status, "PARTIALLY_VERIFIED")

    def test_macos_capabilities_without_quartz(self):
        computer = MacOSComputer(dry_run=True, window_backend_factory=None)
        names = {cap.name: cap for cap in computer.get_capabilities()}
        self.assertTrue(names["screenshot"].supported)
        self.assertFalse(names["window"].supported)  # factory disabled
        self.assertEqual(computer.verification_status, "NOT_VERIFIED")

    def test_linux_capabilities_and_wayland(self):
        computer = LinuxComputer(dry_run=True, window_backend_factory=None)
        names = {cap.name: cap for cap in computer.get_capabilities()}
        self.assertTrue(names["screenshot"].supported)
        self.assertIn("wayland", names)
        self.assertFalse(names["wayland"].supported)  # NOT IMPLEMENTED
        self.assertIn("reason", names["wayland"].details)
        self.assertFalse(names["window"].supported)
        self.assertEqual(computer.verification_status, "NOT_VERIFIED")


# ---------------------------------------------------------------------------
# Action dispatch / validation (dry run; no desktop input)
# ---------------------------------------------------------------------------

class ActionDispatchTests(unittest.TestCase):
    def setUp(self):
        self.computer = WindowsComputer(dry_run=True)
        self.computer.set_coordinate_mapping(
            screenshot_size=(1280, 720), screen_size=(1920, 1080))

    def _run(self, name, **arguments):
        return self.computer.execute(Action(name, arguments))

    def test_all_interface_actions_dispatch_and_validate(self):
        cases = [
            ("click", {"x": 10, "y": 20}),
            ("click", {"x": 10, "y": 20, "button": "right"}),
            ("click", {"x": 10, "y": 20, "count": 3, "hold_keys": "ctrl+shift"}),
            ("double_click", {"x": 10, "y": 20}),
            ("move", {"x": 10, "y": 20}),
            ("drag", {"start": [10, 20], "end": [30, 40]}),
            ("type_text", {"text": "hello"}),
            ("type_text", {"text": "你好"}),
            ("press_key", {"keys": "ctrl+c", "repeat": 2}),
            ("scroll", {"direction": "down", "amount": 3}),
            ("scroll", {"direction": "up", "x": 10, "y": 20}),
        ]
        for name, arguments in cases:
            with self.subTest(action=name, arguments=arguments):
                result = self._run(name, **arguments)
                self.assertTrue(result.ok, result.error)
                self.assertIn("dry run", str(result.output))

    def test_invalid_action_arguments_fail_cleanly(self):
        cases = [
            ("click", {"x": 1, "y": 2, "button": "banana"}),
            ("click", {"x": 1, "y": 2, "count": 4}),
            ("click", {"x": 1, "y": 2, "button": "right", "count": 2}),
            ("double_click", {"x": 1, "y": 2, "button": "middle"}),
            ("drag", {"start": [0, 0], "end": [1]}),
            ("press_key", {"keys": "definitely-not-a-key"}),
            ("scroll", {"direction": "sideways"}),
        ]
        for name, arguments in cases:
            with self.subTest(action=name, arguments=arguments):
                result = self._run(name, **arguments)
                self.assertFalse(result.ok)
                self.assertTrue(result.error)

    def test_unknown_action_fails(self):
        result = self._run("teleport", x=1)
        self.assertFalse(result.ok)
        self.assertIn("unsupported action", result.error)

    def test_supports_reflects_capabilities(self):
        self.assertTrue(self.computer.supports("pointer"))
        self.assertFalse(self.computer.supports("multi_monitor"))


# ---------------------------------------------------------------------------
# Timeout / cancellation / logging
# ---------------------------------------------------------------------------

class TimeoutAndCancellationTests(unittest.TestCase):
    def test_timeout_triggers_and_blocks_overlap(self):
        computer = _EngineTestComputer()
        result = computer.execute(Action("sleep", {"seconds": 0.6}, timeout=0.05))
        self.assertFalse(result.ok)
        self.assertTrue(result.timed_out)
        self.assertFalse(result.cancelled)
        self.assertIn("ActionTimeoutError", result.error)
        self.assertLess(result.duration_ms, 400)
        self.assertEqual(computer.metrics["timeout"], 1)

        # The worker cannot be killed; a second action must not overlap input.
        blocked = computer.execute(Action("fast"))
        self.assertFalse(blocked.ok)
        self.assertIn("previous action is still running", blocked.error)

        deadline = time.time() + 2.0
        while time.time() < deadline:
            time.sleep(0.05)
            recovered = computer.execute(Action("fast"))
            if recovered.ok:
                break
        self.assertTrue(recovered.ok, recovered.error)

    def test_invalid_timeout_values_return_failed_results(self):
        computer = _EngineTestComputer()
        result = computer.execute(Action("fast"), timeout="not-a-number")
        self.assertFalse(result.ok)
        self.assertIn("timeout must be a number", result.error)
        result = computer.execute(Action("fast"), timeout=-1)
        self.assertFalse(result.ok)
        self.assertIn("timeout must be >= 0", result.error)

    def test_cancellation_before_execution(self):
        computer = _EngineTestComputer()
        token = CancellationToken()
        token.cancel("pre-cancelled")
        result = computer.execute(Action("fast", cancel_token=token))
        self.assertFalse(result.ok)
        self.assertTrue(result.cancelled)
        self.assertFalse(result.timed_out)
        self.assertIn("ActionCancelledError", result.error)
        self.assertEqual(computer.metrics["cancelled"], 1)

    def test_cancellation_during_execution(self):
        computer = _EngineTestComputer()
        token = CancellationToken()
        timer = threading.Timer(0.05, token.cancel, kwargs={"reason": "unit-test"})
        timer.start()
        try:
            result = computer.execute(Action("loop", cancel_token=token, timeout=5.0))
        finally:
            timer.cancel()
        self.assertFalse(result.ok)
        self.assertTrue(result.cancelled)
        self.assertIn("ActionCancelledError", result.error)
        self.assertEqual(computer.metrics["cancelled"], 1)
        self.assertLess(result.duration_ms, 2000)

    def test_threading_event_as_cancel_token(self):
        computer = _EngineTestComputer()
        event = threading.Event()
        event.set()
        result = computer.execute(Action("fast", cancel_token=event))
        self.assertTrue(result.cancelled)

    def test_cancellation_token_semantics(self):
        parent = CancellationToken()
        child = CancellationToken(parent=parent)
        self.assertFalse(child.is_cancelled())
        parent.cancel("parent")
        self.assertTrue(child.is_cancelled())
        self.assertEqual(child.reason, "parent")

        token = CancellationToken()
        token.cancel("first")
        token.cancel("second")
        self.assertEqual(token.reason, "first")
        token.reset()
        self.assertFalse(token.is_cancelled())

        self.assertTrue(bool(CancellationToken()))
        cancelled = CancellationToken()
        cancelled.cancel()
        self.assertFalse(bool(cancelled))

    def test_action_logs_timestamp_type_parameters_result_duration(self):
        computer = _EngineTestComputer()
        with self.assertLogs("vision_computer.computer.test", level="INFO") as captured:
            result = computer.execute(Action("echo", {"value": 7}))
        self.assertTrue(result.ok)
        messages = "\n".join(captured.output)
        self.assertIn('"action":"echo"', messages)
        self.assertIn('"parameters":{"value":7}', messages)
        self.assertIn('"duration_ms"', messages)
        self.assertIn('"status":"ok"', messages)
        self.assertIn('"timestamp"', messages)

    def test_error_logging_includes_stack_trace(self):
        computer = _EngineTestComputer()
        with self.assertLogs("vision_computer.computer.test", level="ERROR") as captured:
            result = computer.execute(Action("fail"))
        self.assertFalse(result.ok)
        self.assertIn("RuntimeError: boom", result.error)
        self.assertTrue(any(record.exc_info for record in captured.records))

    def test_result_carries_screenshot_version(self):
        computer = _EngineTestComputer()
        computer._last_screenshot = Screenshot(width=10, height=10, version=42)
        result = computer.execute(Action("fast"))
        self.assertTrue(result.ok)
        self.assertEqual(result.screenshot_version, 42)
        self.assertEqual(result.metadata["screenshot_version"], 42)

    def test_metrics_accounting(self):
        computer = _EngineTestComputer()
        computer.execute(Action("fast"))
        computer.execute(Action("fail"))
        self.assertEqual(computer.metrics["actions"], 2)
        self.assertEqual(computer.metrics["ok"], 1)
        self.assertEqual(computer.metrics["failed"], 1)

    def test_execute_rejects_non_action(self):
        computer = _EngineTestComputer()
        with self.assertRaises(TypeError):
            computer.execute("click")


if __name__ == "__main__":
    unittest.main(verbosity=2)
