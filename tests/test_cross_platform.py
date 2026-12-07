#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 5 cross-platform integration contract tests.

Scope
-----
This suite verifies that the **ports** behave identically regardless of the
concrete platform backend:

* every ``ComputerInterface`` method is implemented explicitly by
  ``WindowsComputer``, ``MacOSComputer`` and ``LinuxComputer``;
* the method signatures accept the interface parameters (plus additive
  timeout/cancel keywords) and return the same types;
* dry-run action dispatch, validation and structured-error behaviour is
  identical across the three backends;
* capability records have the same shape and platform verification reasons
  are explicit;
* ``ImageLocator`` / ``RegionLocator`` / ``OCRLocator`` / ``ModelVisionLocator``
  implement ``LocatorInterface`` identically, with the same structured result;
* ``MacroEngine`` and ``RuleEngine`` work against *any* Computer/Locator
  implementation.  This is proven with faithful test adapters that implement
  the ports (not mocks of engine internals), so the production engine code
  paths execute unchanged.

Platform caveat
---------------
macOS and Linux classes are instantiated on Windows only in **dry-run** mode:
no macOS/Linux capture or input is attempted, and nothing here is evidence
that those platforms work.  Their status remains NOT VERIFIED with the reason
documented in ``PLATFORM_SUPPORT.md``.  Windows real capture/input is NOT
VERIFIED on this session-0 host (see ``tests/test_windows_backend.py``).
"""
from __future__ import annotations

import inspect
import json
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from vision_computer.automation import MacroEngine, RuleEngine
from vision_computer.computer.android import AndroidComputer
from vision_computer.computer.base import BaseComputer
from vision_computer.computer.linux import LinuxComputer, WAYLAND_LIMITATIONS
from vision_computer.computer.macos import MacOSComputer
from vision_computer.computer.windows import WindowsComputer
from vision_computer.core.errors import LocatorError
from vision_computer.core.models import (
    ActionResult,
    BBox,
    Capability,
    Device,
    LocateResult,
    Screenshot,
    VerifyResult,
    WaitResult,
)
from vision_computer.interfaces.computer import ComputerInterface
from vision_computer.interfaces.locator import LocatorInterface
from vision_computer.locator import (
    ImageLocator,
    LocatorResult,
    ModelVisionLocator,
    OCRLocator,
    RegionLocator,
    result_to_dict,
)

COMPUTER_CLASSES = (WindowsComputer, MacOSComputer, LinuxComputer)
EXPECTED_BACKEND_STATUS = {
    "windows": "PARTIALLY_VERIFIED",
    "macos": "NOT_VERIFIED",
    "linux": "NOT_VERIFIED",
}
EXPECTED_BACKEND_REASON = {
    "macos": "No macOS hardware available for testing",
    "linux": "No Linux X11 environment available for testing",
}

ACTION_CASES = (
    ("click", (10, 20), {}),
    ("double_click", (30, 40), {}),
    ("move", (50, 60), {}),
    ("drag", ((10, 20), (30, 40)), {}),
    ("type_text", ("hello",), {}),
    ("press_key", ("ctrl+c",), {"repeat": 2}),
    ("scroll", ("down", 3), {}),
)


def make_backend(cls):
    """Instantiate a backend in dry-run mode (no capture/input on any OS)."""
    return cls(dry_run=True, window_backend_factory=None)


class ComputerContractTests(unittest.TestCase):
    """The three desktop backends expose the same port surface."""

    def test_all_interface_methods_are_explicit(self):
        for cls in COMPUTER_CLASSES:
            with self.subTest(backend=cls.__name__):
                self.assertEqual(cls.__abstractmethods__, frozenset())
                info = cls.verification_info()
                self.assertFalse(info["abstract"])
                for method_name in BaseComputer.INTERFACE_METHODS:
                    self.assertEqual(info["methods"][method_name], "explicit",
                                     f"{cls.__name__}.{method_name}")
                self.assertEqual(info["platform"], cls.platform_name)
                self.assertEqual(info["status"], EXPECTED_BACKEND_STATUS[cls.platform_name])
                self.assertTrue(info["reason"])

    def test_signatures_accept_interface_parameters(self):
        for cls in COMPUTER_CLASSES:
            for method_name in BaseComputer.INTERFACE_METHODS:
                with self.subTest(backend=cls.__name__, method=method_name):
                    interface_sig = inspect.signature(
                        getattr(ComputerInterface, method_name))
                    backend_sig = inspect.signature(getattr(cls, method_name))
                    interface_params = interface_sig.parameters
                    backend_params = backend_sig.parameters
                    for name, parameter in interface_params.items():
                        if name == "self":
                            continue
                        self.assertIn(
                            name, backend_params,
                            f"{cls.__name__}.{method_name} missing {name!r}")
                        backend_parameter = backend_params[name]
                        if parameter.kind is inspect.Parameter.KEYWORD_ONLY:
                            self.assertEqual(
                                backend_parameter.kind,
                                inspect.Parameter.KEYWORD_ONLY,
                                f"{cls.__name__}.{method_name}.{name} must stay "
                                "keyword-only")
                        else:
                            self.assertIn(
                                backend_parameter.kind,
                                (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                 inspect.Parameter.POSITIONAL_ONLY))
                        if parameter.default is inspect.Parameter.empty:
                            # A required port parameter must stay callable with
                            # the same positional/keyword form; defaults may be
                            # added (more permissive), never made stricter.
                            self.assertTrue(
                                backend_parameter.default is not inspect.Parameter.empty
                                or backend_parameter.kind
                                in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                    inspect.Parameter.KEYWORD_ONLY),
                                f"{cls.__name__}.{method_name}.{name}")
                    for name, parameter in backend_params.items():
                        if name == "self" or name in interface_params:
                            continue
                        self.assertNotEqual(
                            parameter.default, inspect.Parameter.empty,
                            f"{cls.__name__}.{method_name} added required "
                            f"parameter {name!r} not present in the port")

    def test_platform_identity_and_reasons(self):
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            with self.subTest(backend=cls.__name__):
                self.assertEqual(computer.platform, cls.platform_name)
                self.assertEqual(computer.verification_status,
                                 EXPECTED_BACKEND_STATUS[cls.platform_name])
                self.assertIn("verification_reason",
                              computer.device.metadata)
                if cls.platform_name in EXPECTED_BACKEND_REASON:
                    self.assertEqual(
                        computer.device.metadata["verification_reason"],
                        EXPECTED_BACKEND_REASON[cls.platform_name])
                computer.disconnect()

    def test_capabilities_have_consistent_shape(self):
        results = {}
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            caps = computer.get_capabilities()
            with self.subTest(backend=cls.__name__):
                self.assertIsInstance(caps, list)
                self.assertGreater(len(caps), 0)
                names = set()
                for cap in caps:
                    self.assertIsInstance(cap, Capability)
                    self.assertIsInstance(cap.name, str)
                    self.assertIsInstance(cap.supported, bool)
                    json.dumps(cap.to_dict())
                    names.add(cap.name)
                for required in ("screenshot", "pointer", "keyboard",
                                 "clipboard", "window"):
                    self.assertIn(required, names)
                results[cls.__name__] = names
            computer.disconnect()
        # The shared port vocabulary must be present on every backend; a
        # backend may add platform-specific capabilities (e.g. Windows
        # dpi_query).  Support flags/details legitimately differ.
        common = set.intersection(*results.values())
        for required in ("screenshot", "pointer", "keyboard", "clipboard",
                         "window", "monitor_capture", "dpi_scaling",
                         "timeout", "cancellation"):
            self.assertIn(required, common, f"capability sets: {results}")
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            with self.subTest(backend=cls.__name__):
                self.assertTrue(computer.supports("screenshot"))
                self.assertTrue(computer.supports("pointer"))
                self.assertTrue(computer.supports("keyboard"))
                self.assertTrue(computer.supports("dpi_scaling"))
                self.assertTrue(computer.supports("timeout"))
                self.assertFalse(computer.supports("wayland"))
            computer.disconnect()

    def test_dry_run_actions_return_identical_structured_results(self):
        outputs = {}
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            computer.connect()
            try:
                per_action = {}
                for method_name, args, kwargs in ACTION_CASES:
                    if method_name == "drag":
                        result = computer.drag(args[0], args[1], **kwargs)
                    else:
                        result = getattr(computer, method_name)(*args, **kwargs)
                    with self.subTest(backend=cls.__name__, action=method_name):
                        self.assertIsInstance(result, ActionResult)
                        self.assertTrue(result.ok, result.error)
                        self.assertIsNone(result.error)
                        self.assertIsInstance(result.output, str)
                        self.assertGreaterEqual(result.duration_ms, 0.0)
                        self.assertFalse(result.cancelled)
                        self.assertFalse(result.timed_out)
                        self.assertEqual(result.action.name, method_name)
                        per_action[method_name] = str(result.output)
                outputs[cls.__name__] = per_action
            finally:
                computer.disconnect()
        baseline = outputs["WindowsComputer"]
        for cls_name, per_action in outputs.items():
            for method_name, output in per_action.items():
                self.assertEqual(
                    output, baseline[method_name],
                    f"{cls_name}.{method_name} output differs from Windows: "
                    f"{output!r} != {baseline[method_name]!r}")

    def test_validation_errors_are_identical(self):
        errors = {}
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            computer.connect()
            try:
                cases = {
                    "bad_button": computer.click(1, 2, button="banana"),
                    "bad_count": computer.click(1, 2, count=9),
                    "bad_double": computer.double_click(1, 2, button="right"),
                    "bad_scroll": computer.scroll("diagonal", 1),
                    "bad_key": computer.press_key("not-a-real-key"),
                }
                with self.subTest(backend=cls.__name__):
                    for label, result in cases.items():
                        self.assertIsInstance(result, ActionResult)
                        self.assertFalse(result.ok, label)
                        self.assertTrue(result.error, label)
                        self.assertGreaterEqual(result.duration_ms, 0.0)
                errors[cls.__name__] = {
                    label: result.error for label, result in cases.items()}
            finally:
                computer.disconnect()
        baseline = errors["WindowsComputer"]
        for cls_name, per_error in errors.items():
            self.assertEqual(per_error, baseline,
                             f"{cls_name} validation errors differ from Windows")

    def test_timeout_and_cancellation_are_uniform(self):
        for cls in COMPUTER_CLASSES:
            computer = make_backend(cls)
            computer.connect()
            try:
                with self.subTest(backend=cls.__name__):
                    ok = computer.type_text("hello", timeout=5.0)
                    self.assertTrue(ok.ok, ok.error)
                    self.assertFalse(ok.timed_out)

                    token = computer.new_cancellation_token()
                    token.cancel("contract-test")
                    cancelled = computer.click(1, 2, cancel_token=token)
                    self.assertFalse(cancelled.ok)
                    self.assertTrue(cancelled.cancelled)
                    self.assertIn("ActionCancelledError", cancelled.error)

                    self.assertTrue(hasattr(computer, "cancel_active_action"))
                    self.assertEqual(computer.metrics["cancelled"], 1)
            finally:
                computer.disconnect()

    def test_android_backend_is_explicitly_not_implemented(self):
        info = AndroidComputer.verification_info()
        self.assertEqual(info["status"], "NOT_IMPLEMENTED")
        self.assertEqual(info["reason"],
                         "No Android device available, implementation deferred")
        self.assertFalse(info["implemented"])
        android = AndroidComputer()
        self.assertFalse(android.connected)
        self.assertEqual(android.platform, "android")
        self.assertTrue(android.get_capabilities())
        self.assertFalse(any(cap.supported for cap in android.get_capabilities()))
        for method_name in BaseComputer.INTERFACE_METHODS:
            self.assertEqual(info["methods"][method_name],
                             "explicit-not-implemented")
        with self.assertRaises(Exception) as ctx:
            android.connect()
        self.assertIn("NOT IMPLEMENTED", str(ctx.exception))
        self.assertIn("No Android device available", str(ctx.exception))


class LocatorContractTests(unittest.TestCase):
    """Locators are platform-independent and expose one structured contract."""

    @classmethod
    def setUpClass(cls):
        image = Image.new("RGB", (640, 480), (24, 28, 32))
        draw = ImageDraw.Draw(image)
        # A textured (non-uniform) target: template matching rejects pure
        # single-colour templates, so add stripes inside the red block.
        draw.rectangle((100, 120, 180, 160), fill=(220, 40, 40))
        for x in range(104, 180, 8):
            draw.line((x, 120, x, 159), fill=(250, 250, 250), width=2)
        draw.rectangle((300, 250, 360, 300), fill=(40, 200, 90))
        draw.text((20, 20), "Vision Computer", fill=(240, 240, 240))
        cls.image = image
        cls.template = image.crop((100, 120, 180, 160))

    def test_all_locators_implement_the_interface(self):
        for cls in (ImageLocator, RegionLocator, OCRLocator, ModelVisionLocator):
            with self.subTest(locator=cls.__name__):
                self.assertEqual(cls.__abstractmethods__, frozenset())
                for method_name in ("locate", "locate_all", "wait_until", "verify"):
                    self.assertTrue(callable(getattr(cls, method_name)))
                interface_sig = inspect.signature(
                    getattr(LocatorInterface, "locate"))
                backend_sig = inspect.signature(cls.locate)
                for name in interface_sig.parameters:
                    if name == "self":
                        continue
                    self.assertIn(name, backend_sig.parameters,
                                  f"{cls.__name__}.locate missing {name!r}")

    def test_image_and_region_locators_return_the_same_result(self):
        image_locator = ImageLocator()
        region_locator = RegionLocator(ImageLocator(), region=(0, 0, 640, 480),
                                       relative=False)
        results = []
        for locator in (image_locator, region_locator):
            result = locator.locate(
                self.image, self.template, threshold=0.8, scale=(1.0, 1.0),
                screenshot_version=7)
            with self.subTest(locator=type(locator).__name__):
                self.assertIsInstance(result, LocatorResult)
                self.assertIsInstance(result, LocateResult)
                self.assertTrue(result.found)
                self.assertTrue(result.success)
                self.assertGreaterEqual(result.confidence, 0.8)
                self.assertEqual(result.screenshot_version, 7)
                self.assertIsNotNone(result.method)
                self.assertIsNotNone(result.timestamp)
                self.assertIsNone(result.error)
                self.assertAlmostEqual(result.bbox.x0, 100, delta=2)
                self.assertAlmostEqual(result.bbox.y0, 120, delta=2)
                self.assertAlmostEqual(result.bbox.width, 80, delta=2)
                self.assertAlmostEqual(result.bbox.height, 40, delta=2)
                payload = result_to_dict(result)
                json.dumps(payload)
                for field in ("target", "bbox", "center", "confidence", "method",
                              "screenshot_version", "timestamp", "success", "error"):
                    self.assertIn(field, payload)
            results.append(result)
        self.assertAlmostEqual(results[0].bbox.x0, results[1].bbox.x0, delta=1)
        self.assertAlmostEqual(results[0].bbox.y0, results[1].bbox.y0, delta=1)

    def test_locate_all_and_wait_verify_contract(self):
        locator = ImageLocator()
        matches = locator.locate_all(self.image, self.template, threshold=0.8,
                                     scale=(1.0, 1.0), max_results=5)
        self.assertIsInstance(matches, list)
        self.assertGreaterEqual(len(matches), 1)
        self.assertTrue(all(isinstance(m, LocateResult) for m in matches))

        capture = lambda: Screenshot(image=self.image, width=640, height=480,
                                     version=11)
        waited = locator.wait_until(capture, self.template, timeout=1.0,
                                    threshold=0.8, scale=(1.0, 1.0),
                                    poll=0.01)
        self.assertIsInstance(waited, WaitResult)
        self.assertTrue(waited.matched)
        self.assertEqual(waited.result.screenshot_version, 11)

        verified = locator.verify(self.image, self.template, threshold=0.8,
                                  scale=(1.0, 1.0), screenshot_version=12)
        self.assertIsInstance(verified, VerifyResult)
        self.assertTrue(verified.ok)
        self.assertEqual(verified.result.screenshot_version, 12)

    def test_invalid_input_raises_structured_locator_errors(self):
        locator = ImageLocator()
        with self.assertRaises(LocatorError):
            locator.locate("not-an-image", self.template)
        with self.assertRaises(LocatorError):
            locator.locate(self.image, self.template,
                           threshold=float("nan"))
        region_locator = RegionLocator(ImageLocator(), region=(0, 0, 10, 10),
                                       relative=False)
        with self.assertRaises(LocatorError):
            # A per-call region that does not overlap the locator's region is
            # a structured LocatorError, not a silent empty result.
            region_locator.locate(self.image, self.template,
                                  region=(500, 400, 600, 480))

    def test_optional_locators_report_their_status_honestly(self):
        ocr = OCRLocator()
        self.assertIsInstance(ocr.available, bool)
        if ocr.available:
            self.assertTrue(ocr.backend_name)
        else:
            self.assertTrue(ocr.unavailable_reason.startswith("NOT VERIFIED"))

        model = ModelVisionLocator(api_key=None, env={})
        self.assertFalse(model.available)
        self.assertTrue(model.unavailable_reason.startswith("NOT VERIFIED"))
        with self.assertRaises(LocatorError) as ctx:
            model.locate(self.image, "a button", scale=(1.0, 1.0))
        self.assertTrue((ctx.exception.details or {}).get("not_verified"))


# ---------------------------------------------------------------------------
# Engine port-agreement tests: fake the *interface*, never the engine
# ---------------------------------------------------------------------------

class ContractComputer(ComputerInterface):
    """A faithful ComputerInterface adapter for engine tests."""

    def __init__(self):
        self.image = Image.new("RGB", (120, 80), (10, 10, 10))
        self.calls: list[dict] = []
        self.version = 0
        self._device = Device(id="contract:computer", name="contract computer",
                              platform="contract", kind="desktop")

    @property
    def name(self) -> str:
        return "contract-computer"

    @property
    def platform(self) -> str:
        return "contract"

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

    def get_screenshot(self, *, region=None, save_path=None) -> Screenshot:
        self.version += 1
        return Screenshot(image=self.image, width=self.image.width,
                          height=self.image.height, version=self.version,
                          screen_id="contract")

    def get_capabilities(self) -> list[Capability]:
        return [Capability("screenshot"), Capability("pointer"),
                Capability("keyboard")]

    def _record(self, name, **arguments):
        self.calls.append({"name": name, "arguments": arguments})
        return ActionResult(action=self._action(name, arguments), ok=True,
                            output=f"{name} done")

    @staticmethod
    def _action(name, arguments):
        from vision_computer.core.models import Action
        return Action(name=name, arguments=arguments)

    def click(self, x, y, *, button="left", count=1, hold_keys=None):
        return self._record("click", x=x, y=y, button=button, count=count,
                            hold_keys=hold_keys)

    def double_click(self, x, y, *, button="left", hold_keys=None):
        return self._record("double_click", x=x, y=y, button=button,
                            hold_keys=hold_keys)

    def move(self, x, y):
        return self._record("move", x=x, y=y)

    def drag(self, start, end, *, button="left", hold_keys=None):
        return self._record("drag", start=list(start), end=list(end),
                            button=button, hold_keys=hold_keys)

    def type_text(self, text):
        return self._record("type_text", text=text)

    def press_key(self, keys, *, repeat=1):
        return self._record("press_key", keys=keys, repeat=repeat)

    def scroll(self, direction, amount=3, *, x=None, y=None, hold_keys=None):
        return self._record("scroll", direction=direction, amount=amount,
                            x=x, y=y, hold_keys=hold_keys)


class ContractLocator(LocatorInterface):
    """A faithful LocatorInterface adapter with deterministic results."""

    def __init__(self, found=True):
        self.found = bool(found)
        self.calls: list[dict] = []

    @property
    def name(self) -> str:
        return "contract"

    @property
    def method(self) -> str:
        return "contract"

    def _result(self, screenshot_version=None, error=None):
        return LocatorResult(
            found=self.found,
            bbox=BBox(40.0, 20.0, 80.0, 50.0),
            confidence=0.99 if self.found else 0.1,
            method="contract",
            screenshot_version=screenshot_version,
            target="contract-target",
            error=error,
        )

    def locate(self, image, template, *, threshold=0.85, region=None,
               scale=None, screenshot_version=None, **kwargs):
        self.calls.append({"op": "locate", "threshold": threshold,
                           "region": region})
        return self._result(screenshot_version)

    def locate_all(self, image, template, *, threshold=0.85, region=None,
                   scale=None, max_results=10, screenshot_version=None, **kwargs):
        result = self._result(screenshot_version)
        return [result] if self.found else []

    def wait_until(self, capture, template, *, timeout=10.0, threshold=0.85,
                   region=None, scale=None, present=True, poll=0.1,
                   screenshot_version=None, should_stop=None):
        frame = capture()
        version = getattr(frame, "version", screenshot_version)
        result = self._result(version)
        matched = result.found if present else not result.found
        self.calls.append({"op": "wait_until", "present": present,
                           "version": version})
        return WaitResult(matched=matched, result=result, attempts=1,
                          elapsed=0.0, present=present)

    def verify(self, image, template, *, threshold=0.85, region=None,
               scale=None, screenshot_version=None, expected_present=True):
        result = self._result(screenshot_version)
        ok = result.found if expected_present else not result.found
        return VerifyResult(ok=ok, result=result,
                            expected_present=expected_present,
                            threshold=threshold)


class EnginePortAgreementTests(unittest.TestCase):
    """MacroEngine/RuleEngine must not care which Computer/Locator they get."""

    def test_macro_engine_runs_on_the_computer_and_locator_ports(self):
        computer = ContractComputer()
        locator = ContractLocator(found=True)
        macro = {
            "task": "phase5-contract",
            "screen": [120, 80],
            "steps": [
                {"name": "left_click", "input": {"coordinate": [10, 20]}},
                {"name": "type", "input": {"text": "hello"}},
                {"name": "key", "input": {"text": "ctrl+s"}},
                {"name": "scroll", "input": {"scroll_direction": "down",
                                             "scroll_amount": 2}},
                {"name": "wait_for", "input": {"image": "target.png",
                                               "timeout": 0.2,
                                               "threshold": 0.8}},
            ],
        }
        engine = MacroEngine(computer, locator=locator, dry_run=False,
                             sleep=lambda _seconds: None)
        engine.load_macro(macro)
        result = engine.execute()
        self.assertEqual(result.status, "completed", result.error)
        names = [call["name"] for call in computer.calls]
        self.assertEqual(names, ["click", "type_text", "press_key", "scroll"])
        self.assertEqual(computer.calls[0]["arguments"]["x"], 10)
        self.assertEqual(computer.calls[0]["arguments"]["y"], 20)
        self.assertEqual(computer.calls[1]["arguments"]["text"], "hello")
        self.assertEqual(computer.calls[2]["arguments"], {"keys": "ctrl+s",
                                                          "repeat": 1})
        self.assertEqual(len(locator.calls), 1)
        self.assertEqual(locator.calls[0]["op"], "wait_until")
        self.assertTrue(all(step.status == "ok" for step in result.steps))
        # One initial macro capture + one capture by Locator.wait_until.
        self.assertEqual(computer.version, 2)

    def test_macro_engine_works_with_a_second_computer_implementation(self):
        class QuietComputer(ContractComputer):
            @property
            def name(self):
                return "quiet-computer"

        for computer_cls in (ContractComputer, QuietComputer):
            with self.subTest(computer=computer_cls.__name__):
                computer = computer_cls()
                engine = MacroEngine(computer, dry_run=False,
                                     sleep=lambda _seconds: None)
                engine.load_macro({
                    "steps": [{"name": "left_click",
                               "input": {"coordinate": [1, 2]}}]})
                result = engine.execute()
                self.assertEqual(result.status, "completed", result.error)
                self.assertEqual([c["name"] for c in computer.calls], ["click"])

    def test_rule_engine_runs_on_the_computer_and_locator_ports(self):
        computer = ContractComputer()
        locator = ContractLocator(found=True)
        engine = RuleEngine(computer, locator=locator, poll=0.01,
                            timeout=5.0, max_actions=1, variables={"ready": True},
                            sleep=lambda _seconds: None)
        ruleset = engine.load_rules({
            "rules": [{
                "name": "click_when_ready",
                "condition": {"type": "variable", "name": "ready",
                              "op": "truthy"},
                "actions": [{"name": "left_click",
                             "input": {"coordinate": [50, 60]}}],
                "max_times": 1,
                "cooldown": 0,
            }]
        })
        result = engine.run(ruleset)
        self.assertEqual(result.status, "max_actions", result.error)
        self.assertEqual(result.fired, 1)
        self.assertEqual(len(computer.calls), 1)
        self.assertEqual(computer.calls[0]["name"], "click")
        self.assertEqual(computer.calls[0]["arguments"]["x"], 50)
        self.assertEqual(computer.calls[0]["arguments"]["y"], 60)
        self.assertEqual(result.executions[0].status, "ok")

    def test_rule_engine_can_use_a_different_locator_implementation(self):
        computer = ContractComputer()
        unavailable = ContractLocator(found=False)
        engine = RuleEngine(computer, locator=unavailable, poll=0.01,
                            timeout=0.05, max_actions=1,
                            variables={"ready": False},
                            sleep=lambda _seconds: None)
        ruleset = engine.load_rules({
            "rules": [{
                "name": "never",
                "condition": {"type": "variable", "name": "ready"},
                "actions": [{"name": "left_click",
                             "input": {"coordinate": [1, 1]}}],
            }]
        })
        result = engine.run(ruleset)
        self.assertEqual(result.fired, 0)
        self.assertEqual(computer.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
