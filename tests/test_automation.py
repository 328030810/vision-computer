#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 4 unit tests for the Automation Engine (Macro + Rule).

The tests exercise the real engine code with:

* a real ``ComputerInterface`` implementation (a recording test port, not a
  mock of the engine);
* the real ``locator.image_locator.ImageLocator`` and the generated PNG
  fixtures for image conditions/rule matching;
* real threads/events for timeout, cancellation and captcha pause/resume.

The only mocked piece is the captcha *detection* callable, exactly as the
Phase 4 task requires ("mock the detection, test the pause/resume logic").

Run from the repository root:

    python -m unittest tests.test_automation -v
"""
from __future__ import annotations

import ast
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from vision_computer.automation import (  # noqa: E402
    MacroEngine,
    MacroError,
    RuleEngine,
    RuleEngineError,
    build_condition,
)
from vision_computer.automation.actions import ActionDispatcher  # noqa: E402
from vision_computer.core.errors import RuleError  # noqa: E402
from vision_computer.core.models import (  # noqa: E402
    Action,
    ActionResult,
    Capability,
    Device,
    Screenshot,
)
from vision_computer.interfaces.computer import ComputerInterface  # noqa: E402
from vision_computer.locator.image_locator import ImageLocator  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


# ---------------------------------------------------------------------------
# Real Computer port implementation used by the engines
# ---------------------------------------------------------------------------

class RecordingComputer(ComputerInterface):
    """A real ComputerInterface implementation that records calls.

    It is a test adapter for the *port*, not a mock of engine logic: every
    action goes through the production dispatcher/engine path.
    """

    def __init__(self, image: Image.Image, *, fail_clicks: int = 0,
                 click_delay: float = 0.0):
        self.image = image
        self.fail_clicks = int(fail_clicks)
        self.click_delay = float(click_delay)
        self.calls: list[dict] = []
        self.cancel_calls: list[str] = []
        self.version = 0
        self._device = Device(id="test:record", name="recording computer",
                              platform="test", kind="desktop")

    # ---- identity ------------------------------------------------------
    @property
    def name(self) -> str:
        return "recording-computer"

    @property
    def platform(self) -> str:
        return "test"

    @property
    def device(self) -> Device:
        return self._device

    @property
    def connected(self) -> bool:
        return True

    def connect(self) -> None:
        return None

    def disconnect(self) -> None:
        return None

    def get_capabilities(self) -> list[Capability]:
        return [Capability("screenshot", True), Capability("pointer", True),
                Capability("keyboard", True)]

    def cancel_active_action(self, reason: str = "cancelled") -> bool:
        self.cancel_calls.append(str(reason))
        return True

    # ---- capture -------------------------------------------------------
    def get_screenshot(self, *, region=None, save_path=None) -> Screenshot:
        self.version += 1
        return Screenshot(image=self.image, width=self.image.width,
                          height=self.image.height, version=self.version,
                          screen_id="test-screen")

    # ---- actions -------------------------------------------------------
    def _record(self, name: str, **arguments) -> ActionResult:
        self.calls.append({"name": name, "arguments": arguments})
        action = Action(name=name, arguments=arguments)
        if name == "click" and self.fail_clicks > 0:
            self.fail_clicks -= 1
            return ActionResult(action=action, ok=False,
                                error="forced click failure")
        return ActionResult(action=action, ok=True,
                            output=f"{name} done")

    def click(self, x, y, *, button="left", count=1, hold_keys=None) -> ActionResult:
        if self.click_delay:
            time.sleep(self.click_delay)
        return self._record("click", x=x, y=y, button=button, count=count,
                            hold_keys=hold_keys)

    def double_click(self, x, y, *, button="left", hold_keys=None) -> ActionResult:
        return self._record("double_click", x=x, y=y, button=button)

    def move(self, x, y) -> ActionResult:
        return self._record("move", x=x, y=y)

    def drag(self, start, end, *, button="left", hold_keys=None) -> ActionResult:
        return self._record("drag", start=list(start), end=list(end),
                            button=button)

    def type_text(self, text) -> ActionResult:
        return self._record("type_text", text=text)

    def press_key(self, keys, *, repeat=1) -> ActionResult:
        return self._record("press_key", keys=keys, repeat=repeat)

    def scroll(self, direction, amount=3, *, x=None, y=None,
               hold_keys=None) -> ActionResult:
        return self._record("scroll", direction=direction, amount=amount,
                            x=x, y=y)


def _scene() -> Image.Image:
    return Image.open(FIXTURES / "scene_a_640x480.png").convert("RGB")


def _negative_scene() -> Image.Image:
    return Image.open(FIXTURES / "negative_scene_640x480.png").convert("RGB")


def _locator() -> ImageLocator:
    return ImageLocator(FIXTURES)


# ---------------------------------------------------------------------------
# Macro Engine
# ---------------------------------------------------------------------------

class MacroSequentialTests(unittest.TestCase):
    def test_three_steps_execute_in_order(self):
        computer = RecordingComputer(_scene())
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "task": "three steps",
            "steps": [
                {"name": "left_click", "input": {"coordinate": [10, 20]}},
                {"name": "type", "input": {"text": "hello"}},
                {"name": "key", "input": {"text": "enter"}},
            ],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.ok)
        self.assertEqual([r.name for r in result.steps],
                         ["left_click", "type", "key"])
        self.assertEqual([r.index for r in result.steps], [1, 2, 3])
        self.assertTrue(all(r.status == "ok" for r in result.steps))
        self.assertEqual([c["name"] for c in computer.calls],
                         ["click", "type_text", "press_key"])
        self.assertEqual(computer.calls[0]["arguments"]["x"], 10.0)
        self.assertEqual(computer.calls[0]["arguments"]["y"], 20.0)
        self.assertEqual(computer.calls[1]["arguments"]["text"], "hello")
        self.assertEqual(computer.calls[2]["arguments"]["keys"], "enter")
        # Execution recording must be JSON serializable.
        json.dumps(result.to_dict())

    def test_recorded_coordinates_are_scaled_to_current_frame(self):
        computer = RecordingComputer(_scene())  # 640x480
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [1280, 960],  # recorded at 2x
            "steps": [{"name": "left_click", "input": {"coordinate": [100, 200]}}],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        # 640/1280 = 0.5 -> (50, 100)
        self.assertEqual(computer.calls[0]["arguments"]["x"], 50.0)
        self.assertEqual(computer.calls[0]["arguments"]["y"], 100.0)

    def test_invalid_macro_rejected(self):
        engine = MacroEngine(RecordingComputer(_scene()), _locator())
        with self.assertRaises(MacroError):
            engine.load_macro({"steps": []})
        with self.assertRaises(MacroError):
            engine.load_macro({"steps": [{"input": {}}]})


class MacroConditionalTests(unittest.TestCase):
    def test_image_condition_true_executes_step(self):
        computer = RecordingComputer(_scene())
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{
                "name": "left_click",
                "input": {"coordinate": [10, 10]},
                "if": {"type": "image", "image": "template_red_circle.png",
                       "threshold": 0.8},
            }],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        record = result.steps[0]
        self.assertEqual(record.status, "ok")
        self.assertTrue(record.condition["matched"])
        self.assertEqual(len(computer.calls), 1)

    def test_image_condition_false_skips_step(self):
        computer = RecordingComputer(_negative_scene())
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{
                "name": "left_click",
                "input": {"coordinate": [10, 10]},
                "if": {"type": "image", "image": "template_red_circle.png",
                       "threshold": 0.8},
            }],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps[0].status, "skipped")
        self.assertFalse(result.steps[0].condition["matched"])
        self.assertEqual(computer.calls, [])

    def test_variable_condition_controls_execution(self):
        variables = {"enabled": True, "disabled": False}
        computer = RecordingComputer(_scene())
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES,
                            variables=variables)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [
                {"name": "left_click", "input": {"coordinate": [1, 1]},
                 "if": {"type": "variable", "name": "enabled", "op": "==",
                        "value": True}},
                {"name": "left_click", "input": {"coordinate": [2, 2]},
                 "if": {"type": "variable", "name": "disabled"}},
            ],
        })
        result = engine.execute()
        self.assertEqual([r.status for r in result.steps], ["ok", "skipped"])
        self.assertEqual(len(computer.calls), 1)

    def test_all_any_not_conditions(self):
        condition = build_condition({
            "type": "all",
            "conditions": [
                {"type": "variable", "name": "ready", "op": "==", "value": True},
                {"type": "not", "condition": {"type": "variable",
                                              "name": "blocked"}},
            ],
        })
        from vision_computer.automation.conditions import ConditionContext
        context = ConditionContext(dry_run=True)
        context.variables.update({"ready": True, "blocked": False})
        self.assertTrue(condition.evaluate(context).matched)
        context.variables["blocked"] = True
        self.assertFalse(condition.evaluate(context).matched)


class MacroTimeoutRetryTests(unittest.TestCase):
    def test_step_timeout_cancels_and_reports(self):
        computer = RecordingComputer(_scene(), click_delay=0.5)
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{"name": "left_click", "input": {"coordinate": [5, 5]},
                       "timeout": 0.05}],
        })
        started = time.monotonic()
        result = engine.execute()
        elapsed = time.monotonic() - started
        self.assertEqual(result.status, "timeout")
        record = result.steps[0]
        self.assertTrue(record.timed_out)
        self.assertEqual(record.status, "timed_out")
        self.assertEqual(record.attempts, 1)
        self.assertLess(elapsed, 0.45, "timeout must not wait for the blocked action")
        self.assertTrue(computer.cancel_calls,
                        "a timed-out step must ask the computer to cancel")

    def test_failed_step_retried_three_times_then_fails(self):
        computer = RecordingComputer(_scene(), fail_clicks=99)
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{"name": "left_click", "input": {"coordinate": [5, 5]},
                       "retries": 3}],
        })
        result = engine.execute()
        self.assertEqual(result.status, "failed")
        record = result.steps[0]
        # initial attempt + 3 retries
        self.assertEqual(record.attempts, 4)
        self.assertEqual(record.status, "failed")
        self.assertEqual(len(computer.calls), 4)
        self.assertIn("forced click failure", record.error or "")

    def test_retry_recovers_when_action_succeeds(self):
        computer = RecordingComputer(_scene(), fail_clicks=2)
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{"name": "left_click", "input": {"coordinate": [5, 5]},
                       "retries": 3, "retry_delay": 0.0}],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.steps[0].attempts, 3)
        self.assertEqual(len(computer.calls), 3)

    def test_on_error_continue_runs_remaining_steps(self):
        computer = RecordingComputer(_scene(), fail_clicks=1)
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [
                {"name": "left_click", "input": {"coordinate": [1, 1]},
                 "on_error": "continue"},
                {"name": "type", "input": {"text": "after failure"}},
            ],
        })
        result = engine.execute()
        self.assertEqual(result.status, "failed")
        self.assertEqual([r.status for r in result.steps], ["failed", "ok"])
        self.assertEqual(computer.calls[-1]["name"], "type_text")

    def test_external_cancellation(self):
        computer = RecordingComputer(_scene())
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [{"name": "wait", "input": {"duration": 5}}],
        })
        box: dict = {}
        thread = threading.Thread(target=lambda: box.setdefault("r", engine.execute()))
        thread.start()
        time.sleep(0.1)
        engine.cancel("test cancel")
        thread.join(2.0)
        self.assertFalse(thread.is_alive())
        result = box["r"]
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.steps[0].status, "cancelled")


class MacroDryRunTests(unittest.TestCase):
    def test_dry_run_does_not_inject_input_or_capture(self):
        computer = RecordingComputer(_scene(), click_delay=0.2)
        engine = MacroEngine(computer, _locator(), base_dir=FIXTURES, dry_run=True)
        engine.load_macro({
            "screen": [640, 480],
            "steps": [
                {"name": "left_click", "input": {"coordinate": [10, 20]}},
                {"name": "wait_for", "input": {"image": "does_not_exist.png"}},
            ],
        })
        result = engine.execute()
        self.assertEqual(result.status, "completed")
        self.assertEqual(computer.calls, [])
        self.assertEqual(computer.version, 0)
        self.assertTrue(all(r.status in ("ok", "skipped") for r in result.steps))


class AutomationArchitectureTests(unittest.TestCase):
    def test_engine_modules_do_not_import_backends_or_ai_sdks(self):
        forbidden_prefixes = {
            "vision_computer.computer", "vision_computer.locator",
            "vision_agent", "computer_tools", "computer_core", "local_engine",
            "anthropic", "openai", "google", "mcp", "pyautogui", "mss", "PIL",
            "cv2", "numpy",
        }
        allowed_prefixes = {
            "vision_computer.core", "vision_computer.interfaces",
            "vision_computer.automation",
        }

        def _matches(name: str, prefixes: set[str]) -> bool:
            return any(name == p or name.startswith(p + ".") for p in prefixes)

        for path in sorted((ROOT / "vision_computer" / "automation").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                for name in names:
                    self.assertFalse(_matches(name, forbidden_prefixes),
                                     f"{path.name} imports forbidden module {name}")
                    if not _matches(name, allowed_prefixes):
                        self.assertIn(name.split(".")[0], sys.stdlib_module_names,
                                      f"{path.name} imports non-stdlib {name}")

    def test_dispatcher_rejects_backend_specific_actions(self):
        computer = RecordingComputer(_scene())
        dispatcher = ActionDispatcher(computer)
        self.assertTrue(dispatcher.supports("left_click"))
        self.assertFalse(dispatcher.supports("hold_key"))
        with self.assertRaises(Exception):
            dispatcher.execute("hold_key", {"text": "shift", "duration": 0.1})


# ---------------------------------------------------------------------------
# Rule Engine
# ---------------------------------------------------------------------------

def _button_rule(**extra) -> dict:
    rule = {
        "name": "ok_button",
        "image": "template_ok_button.png",
        "threshold": 0.8,
        "cooldown": 0.0,
        "after": 0.0,
        "actions": [{"name": "left_click", "at": "match", "after": 0.0}],
    }
    rule.update(extra)
    return rule


class RuleEngineConditionTests(unittest.TestCase):
    def test_button_detected_then_click_at_match(self):
        computer = RecordingComputer(_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=3.0, max_actions=1)
        engine.load_rules({"rules": [_button_rule()]})
        result = engine.run()
        self.assertEqual(result.status, "max_actions")
        self.assertEqual(result.fired, 1)
        self.assertEqual(len(computer.calls), 1)
        click = computer.calls[0]["arguments"]
        execution = result.executions[0]
        self.assertEqual(execution.status, "ok")
        bbox = execution.bbox
        self.assertIsNotNone(bbox)
        expected_x = bbox["x"] + bbox["width"] / 2.0
        expected_y = bbox["y"] + bbox["height"] / 2.0
        self.assertAlmostEqual(click["x"], expected_x, places=2)
        self.assertAlmostEqual(click["y"], expected_y, places=2)
        self.assertGreater(execution.confidence, 0.9)
        json.dumps(result.to_dict())

    def test_stop_condition_stops_before_firing(self):
        computer = RecordingComputer(_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=2.0, max_actions=10)
        engine.load_rules({
            "rules": [_button_rule()],
            "stop_when": {"image": "template_settings.png", "threshold": 0.8},
        })
        result = engine.run()
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.fired, 0)
        self.assertEqual(computer.calls, [])

    def test_rule_engine_dry_run_fires_without_input(self):
        computer = RecordingComputer(_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=2.0, max_actions=1, dry_run=True)
        engine.load_rules({"rules": [_button_rule()]})
        result = engine.run()
        self.assertEqual(result.status, "max_actions")
        self.assertEqual(result.fired, 1)
        self.assertEqual(computer.calls, [])
        self.assertTrue(result.executions[0].dry_run)
        self.assertTrue(result.executions[0].actions[0]["dry_run"])

    def test_unknown_screen_paths(self):
        computer = RecordingComputer(_negative_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=3.0, max_actions=10)
        engine.load_rules({"rules": [_button_rule()], "unknown_after": 0.02})
        result = engine.run(on_unknown=lambda n: False)
        self.assertEqual(result.status, "assist_limit")
        self.assertEqual(result.unknowns, 1)

        computer2 = RecordingComputer(_negative_scene())
        engine2 = RuleEngine(computer2, _locator(), base_dir=FIXTURES,
                             poll=0.005, timeout=3.0, max_actions=10)
        engine2.load_rules({"rules": [_button_rule()], "unknown_after": 0.02})
        result2 = engine2.run()
        self.assertEqual(result2.status, "unknown_screen")

    def test_rule_engine_external_cancel(self):
        computer = RecordingComputer(_negative_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=5.0, max_actions=10)
        engine.load_rules({"rules": [_button_rule()]})
        box: dict = {}
        thread = threading.Thread(target=lambda: box.setdefault("r", engine.run()))
        thread.start()
        time.sleep(0.05)
        engine.cancel("test cancel")
        thread.join(3.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(box["r"].status, "cancelled")

    def test_invalid_rule_action_is_rejected(self):
        engine = RuleEngine(RecordingComputer(_scene()), _locator(),
                            base_dir=FIXTURES)
        with self.assertRaises(RuleError):
            engine.load_rules({"rules": [{
                "name": "bad", "image": "template_ok_button.png",
                "actions": [{"name": "screenshot"}],
            }]})
        with self.assertRaises(RuleEngineError):
            engine.load_rules({"rules": [{"name": "no_condition",
                                          "actions": [{"name": "wait"}]}]})


class RuleEnginePauseTests(unittest.TestCase):
    def test_captcha_pause_and_manual_resume(self):
        computer = RecordingComputer(_scene())
        pause_seen = threading.Event()
        allow_resume = threading.Event()
        observed: dict = {}

        def on_pause(event):
            observed["paused"] = event.engine.is_paused
            observed["state"] = event.engine.state
            observed["reason"] = event.reason
            observed["rule"] = event.rule.name if event.rule else None
            pause_seen.set()
            allow_resume.wait(2.0)
            event.resume()

        engine = RuleEngine(
            computer, _locator(), base_dir=FIXTURES,
            poll=0.005, timeout=5.0, max_actions=1,
            pause_detector=lambda ctx: "captcha",
            on_pause=on_pause, pause_timeout=3.0,
        )
        engine.load_rules({"rules": [_button_rule()]})
        box: dict = {}
        thread = threading.Thread(target=lambda: box.setdefault("r", engine.run()))
        thread.start()
        self.assertTrue(pause_seen.wait(3.0), "engine never paused")
        self.assertTrue(engine.is_paused)
        self.assertEqual(engine.state, "paused")
        allow_resume.set()
        thread.join(4.0)
        self.assertFalse(thread.is_alive())

        result = box["r"]
        self.assertEqual(result.status, "max_actions")
        self.assertEqual(result.fired, 1)
        self.assertEqual(len(result.pauses), 1)
        self.assertTrue(result.pauses[0].resumed)
        self.assertFalse(result.pauses[0].timed_out)
        self.assertEqual(observed["reason"], "captcha")
        self.assertTrue(observed["paused"])
        self.assertEqual(observed["state"], "paused")
        self.assertEqual(observed["rule"], "ok_button")
        self.assertEqual(len(computer.calls), 1,
                         "the click must run after the manual resume")

    def test_rule_pause_on_verification(self):
        computer = RecordingComputer(_scene())
        resumed = threading.Event()

        def on_pause(event):
            resumed.set()
            event.resume()

        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=3.0, max_actions=1,
                            on_pause=on_pause, pause_timeout=2.0)
        engine.load_rules({"rules": [
            _button_rule(pause_on="verification")
        ]})
        result = engine.run()
        self.assertTrue(resumed.is_set())
        self.assertEqual(result.pauses[0].reason, "verification")
        self.assertTrue(result.pauses[0].resumed)
        self.assertEqual(result.fired, 1)

    def test_pause_timeout_stops_without_actions(self):
        computer = RecordingComputer(_scene())
        engine = RuleEngine(computer, _locator(), base_dir=FIXTURES,
                            poll=0.005, timeout=3.0, max_actions=1,
                            pause_detector=lambda ctx: "captcha",
                            pause_timeout=0.05)
        engine.load_rules({"rules": [_button_rule()]})
        started = time.monotonic()
        result = engine.run()
        elapsed = time.monotonic() - started
        self.assertEqual(result.status, "pause_timeout")
        self.assertEqual(result.fired, 0)
        self.assertEqual(computer.calls, [])
        self.assertTrue(result.pauses[0].timed_out)
        self.assertFalse(result.pauses[0].resumed)
        self.assertLess(elapsed, 2.0)


class LiveDesktopNotVerifiedTests(unittest.TestCase):
    @unittest.skip(
        "NOT VERIFIED: this host session rejects BitBlt/ImageGrab capture "
        "(same environment limit as Phase 2), so live desktop macro/rule "
        "execution and physical input injection were not run. The engines are "
        "verified through the real ComputerInterface/LocatorInterface code paths."
    )
    def test_live_desktop_execution_not_verified(self):
        """Placeholder documenting the unverified live-desktop path."""


if __name__ == "__main__":
    unittest.main()
