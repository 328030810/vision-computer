#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.android —— Android backend evaluation (NOT IMPLEMENTED).

**Status: NOT IMPLEMENTED — "No Android device available, implementation
deferred".**  No Android device (physical or emulator) was attached to the
Phase 5 environment, so no Android code path could be executed or verified.

This module deliberately contains no fake capture/input implementation.  It
documents the three viable real backends and exposes an :class:`AndroidComputer`
that fails clearly on ``connect()`` / every action instead of pretending to
work.

Real implementation options (for a future phase)
------------------------------------------------
1. **ADB (simplest, requires USB debugging / wireless debugging)**
   * capture: ``adb -s <serial> exec-out screencap -p`` (PNG bytes) or
     ``adb shell screencap -p /sdcard/... && adb pull``;
   * input: ``adb shell input tap X Y``, ``input swipe``,
     ``input keyevent KEYCODE_*``; text typing is ASCII-only through
     ``input text`` (spaces need ``%s`` escaping);
   * non-ASCII typing: install an ADB-aware IME (e.g. ADB Keyboard) and send
     ``am broadcast -a ADB_INPUT_TEXT --es msg ...``.
   * requirements: Android 4.0+, ``adb`` on PATH, authorized device.
2. **Accessibility Service (no root, in-device agent)**
   * an APK with an AccessibilityService can read the node tree
     (``uiautomator dump`` equivalent) and dispatch gestures via
     ``dispatchGesture``; text input uses ``ACTION_SET_TEXT``;
   * requirements: install/authorize the companion app; Play-protected
     devices may restrict it; not a host-side-only solution.
3. **Root / input device access**
   * ``sendevent`` on ``/dev/input/event*`` or ``uinput`` gives full
     synthetic touch/key control and ``screencap`` gives frames;
   * requirements: rooted device or an engineering build; highest risk.

Why it is deferred
------------------
* No device/emulator was available, so none of the above could be verified.
* The desktop ``ComputerInterface`` coordinate/DPI model assumes a desktop
  window manager; Android needs its own screen-density and rotation model.
* Android input is laced with permission and IME constraints that differ by
  vendor/version and must be tested on real hardware.

The class below is a truthful placeholder: ``available`` is always False and
every operation raises :class:`core.errors.ComputerConnectionError` with the
NOT IMPLEMENTED reason.  It is **not** registered in the runtime computer
registry.
"""
from __future__ import annotations

from typing import Any

from vision_computer.core.errors import ComputerConnectionError
from vision_computer.core.models import ActionResult, Capability, Device
from vision_computer.interfaces.computer import ComputerInterface

VERIFICATION_STATUS = "NOT_IMPLEMENTED"
VERIFICATION_REASON = "No Android device available, implementation deferred"

#: Documented requirements for a future real implementation.
ANDROID_REQUIREMENTS = {
    "adb": {
        "capture": "adb exec-out screencap -p (PNG)",
        "input": "adb shell input tap/swipe/keyevent/text (ASCII)",
        "non_ascii": "ADB Keyboard IME broadcast (ADB_INPUT_TEXT)",
        "requires": "adb on PATH, USB/wireless debugging authorized",
    },
    "accessibility_service": {
        "capture": "AccessibilityService window/node tree + screenshot API",
        "input": "dispatchGesture / ACTION_SET_TEXT",
        "requires": "companion APK installed and accessibility permission granted",
    },
    "root": {
        "capture": "screencap / SurfaceFlinger",
        "input": "sendevent on /dev/input/event* or uinput",
        "requires": "rooted device or engineering build",
    },
    "device": "No Android device (physical or emulator) available in Phase 5",
}

#: Machine-readable platform status used by reports and tests.
ANDROID_STATUS = {
    "platform": "android",
    "implemented": False,
    "status": VERIFICATION_STATUS,
    "reason": VERIFICATION_REASON,
    "requirements": ANDROID_REQUIREMENTS,
}

_UNSUPPORTED_CAPABILITIES = ("screenshot", "pointer", "keyboard", "clipboard",
                             "window", "multi_monitor", "monitor_capture")


class AndroidComputer(ComputerInterface):
    """A truthful NOT IMPLEMENTED Android placeholder.

    The object is constructible (so tools can report a precise status) but
    ``connect()`` and every action raise ``ComputerConnectionError`` with the
    NOT IMPLEMENTED reason.  Nothing is simulated.
    """

    platform_name = "android"
    verification_status = VERIFICATION_STATUS
    verification_reason = VERIFICATION_REASON
    capture_backend = "none (NOT IMPLEMENTED)"
    input_backend = "none (NOT IMPLEMENTED)"

    def __init__(self, *, device_id: str | None = None,
                 device_name: str | None = None, **kwargs: Any):
        self._device = Device(
            id=device_id or "android:unavailable",
            name=device_name or "Android device (NOT IMPLEMENTED)",
            platform="android",
            kind="mobile",
            capabilities=[
                Capability(name, False, {"reason": VERIFICATION_REASON})
                for name in _UNSUPPORTED_CAPABILITIES
            ],
            metadata={
                "verification_status": VERIFICATION_STATUS,
                "verification_reason": VERIFICATION_REASON,
                "backend": type(self).__name__,
                "requirements": ANDROID_REQUIREMENTS,
                "constructor_kwargs": {k: repr(v) for k, v in kwargs.items()},
            },
        )

    # ---- identity ------------------------------------------------------
    @property
    def name(self) -> str:
        return self._device.name

    @property
    def platform(self) -> str:
        return "android"

    @property
    def device(self) -> Device:
        return self._device

    @property
    def connected(self) -> bool:
        return False

    # ---- lifecycle -----------------------------------------------------
    @staticmethod
    def _unavailable(operation: str) -> ComputerConnectionError:
        return ComputerConnectionError(
            f"Android backend is NOT IMPLEMENTED: {VERIFICATION_REASON} "
            f"({operation} unavailable)",
            details={"status": VERIFICATION_STATUS,
                     "reason": VERIFICATION_REASON,
                     "requirements": ANDROID_REQUIREMENTS},
        )

    def connect(self) -> None:
        raise self._unavailable("connect")

    def disconnect(self) -> None:
        raise self._unavailable("disconnect")

    # ---- ComputerInterface surface ------------------------------------
    def get_screenshot(self, *, region=None, save_path=None):
        raise self._unavailable("get_screenshot")

    def click(self, x: float, y: float, *, button: str = "left", count: int = 1,
              hold_keys: str | None = None) -> ActionResult:
        raise self._unavailable("click")

    def double_click(self, x: float, y: float, *, button: str = "left",
                     hold_keys: str | None = None) -> ActionResult:
        raise self._unavailable("double_click")

    def move(self, x: float, y: float) -> ActionResult:
        raise self._unavailable("move")

    def drag(self, start, end, *, button: str = "left",
             hold_keys: str | None = None) -> ActionResult:
        raise self._unavailable("drag")

    def type_text(self, text: str) -> ActionResult:
        raise self._unavailable("type_text")

    def press_key(self, keys: str, *, repeat: int = 1) -> ActionResult:
        raise self._unavailable("press_key")

    def scroll(self, direction: str, amount: int = 3, *, x: float | None = None,
               y: float | None = None, hold_keys: str | None = None) -> ActionResult:
        raise self._unavailable("scroll")

    def get_capabilities(self) -> list[Capability]:
        return list(self._device.capabilities)

    @classmethod
    def verification_info(cls) -> dict[str, Any]:
        return {
            "platform": "android",
            "status": VERIFICATION_STATUS,
            "reason": VERIFICATION_REASON,
            "abstract": bool(getattr(cls, "__abstractmethods__", frozenset())),
            "implemented": False,
            "requirements": ANDROID_REQUIREMENTS,
            "methods": {name: "explicit-not-implemented"
                        for name in ("get_screenshot", "click", "double_click",
                                     "move", "drag", "type_text", "press_key",
                                     "scroll", "get_capabilities")},
        }


__all__ = [
    "AndroidComputer",
    "ANDROID_REQUIREMENTS",
    "ANDROID_STATUS",
    "VERIFICATION_STATUS",
    "VERIFICATION_REASON",
]
