#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.macos —— macOS Computer + window backend.

**Verification status: NOT VERIFIED.**  No macOS hardware was available in the
Phase 2 environment.  The code paths use the same mss/pyautogui/pyperclip
engine as Windows, with Quartz for window enumeration and ``command`` as the
clipboard paste modifier; they are implemented but have not been executed on
macOS.

``MacBackend`` is moved verbatim from ``computer_windows.py`` (Quartz window
list + osascript activation).  The module does not raise at import when Quartz
is missing (the backend raises only when instantiated).
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys

from vision_computer.core.errors import WindowError
from vision_computer.core.models import Capability, CapabilityName
from vision_computer.computer.desktop import DesktopComputer
from vision_computer.computer.window import WindowInfo, WindowManager

#: Honest platform status for this Phase 5 deliverable.
VERIFICATION_STATUS = "NOT_VERIFIED"
VERIFICATION_REASON = "No macOS hardware available for testing"

#: Backend primitives behind each ComputerInterface method.
#:
#: mss captures through CoreGraphics (``CGDisplayCreateImage``); pyautogui's
#: macOS implementation emits Quartz ``CGEvent`` mouse/keyboard/scroll events
#: (``pyautogui._pyautogui_osx``).  No extra native bridge is used.
BACKEND_PRIMITIVES = {
    "get_screenshot": "mss -> CoreGraphics CGDisplayCreateImage (+ Pillow ImageGrab fallback)",
    "click": "pyautogui -> Quartz CGEvent mouse down/up",
    "double_click": "pyautogui -> Quartz CGEvent click state 2",
    "move": "pyautogui -> Quartz CGEvent mouse moved",
    "drag": "pyautogui -> Quartz CGEvent left mouse dragged",
    "type_text": "pyautogui.write -> Quartz CGEvent keyboard (Unicode); non-ASCII via clipboard + Cmd+V",
    "press_key": "pyautogui.press/hotkey -> Quartz CGEvent key down/up",
    "scroll": "pyautogui.scroll/hscroll -> Quartz CGEvent scroll wheel",
    "get_capabilities": "Capability model (mss / pyautogui / pyperclip / Quartz windows)",
}

#: macOS permissions required for real use (documented, NOT VERIFIED here).
REQUIRED_PERMISSIONS = {
    "screen_recording": "System Settings > Privacy & Security > Screen Recording",
    "accessibility": "System Settings > Privacy & Security > Accessibility "
                     "(synthetic Quartz input events)",
}


class MacBackend:
    name = "macos"

    def __init__(self):
        import Quartz  # pip install pyobjc-framework-Quartz

        self.Q = Quartz

    def list_windows(self) -> list[WindowInfo]:
        Q = self.Q
        infos = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements, Q.kCGNullWindowID)
        out, first = [], True
        for d in infos or []:
            if d.get("kCGWindowLayer", 0) != 0:
                continue
            b = d.get("kCGWindowBounds") or {}
            w, h = int(b.get("Width", 0)), int(b.get("Height", 0))
            if w < 16 or h < 16:
                continue
            app = d.get("kCGWindowOwnerName", "") or ""
            title = d.get("kCGWindowName", "") or app  # no Screen Recording permission -> app name
            out.append(WindowInfo(int(d.get("kCGWindowNumber", 0)), title, app, int(b.get("X", 0)), int(b.get("Y", 0)), w, h, False, first))
            first = False
        return out

    def get(self, wid) -> WindowInfo | None:
        return next((w for w in self.list_windows() if w.id == wid), None)

    def focus(self, w: WindowInfo) -> None:
        r = subprocess.run(["osascript", "-e", f'tell application "{w.app.replace(chr(34), "")}" to activate'], capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            raise WindowError(r.stderr.strip() or "osascript 失败")


class MacOSComputer(DesktopComputer):
    """macOS Computer: mss capture + pyautogui input (NOT VERIFIED on hardware).

    Coordinates are screenshot pixels and are mapped through the shared
    ``CoordinateMapper``.  Retina displays are handled by the capture ratio
    (mss physical pixels vs pyautogui logical points).  Clipboard paste uses
    ``command+v``.  Window support needs ``pyobjc-framework-Quartz``.
    """

    platform_name = "macos"
    verification_status = VERIFICATION_STATUS
    verification_reason = VERIFICATION_REASON
    capture_backend = "mss (CoreGraphics) + PIL.ImageGrab fallback"
    input_backend = "pyautogui (Quartz CoreGraphics events)"
    default_scroll_unit = 5
    default_paste_hotkey = "command"

    def __init__(self, *, window_backend_factory=MacBackend, **kwargs):
        self._window_backend_factory = window_backend_factory
        super().__init__(**kwargs)

    # ---- verification / diagnostics -----------------------------------
    @staticmethod
    def permissions_status() -> dict:
        """Report macOS Screen Recording / Accessibility status when on macOS.

        Uses the real ``CGPreflightScreenCaptureAccess`` /
        ``AXIsProcessTrusted`` APIs when available.  Off macOS it returns an
        explicit NOT VERIFIED record instead of guessing.
        """
        if sys.platform != "darwin":
            return {
                "available": False,
                "platform": sys.platform,
                "reason": "not running on macOS; permissions cannot be queried",
                "required": dict(REQUIRED_PERMISSIONS),
            }
        result = {"available": True, "platform": "macos",
                  "screen_recording": None, "accessibility": None,
                  "required": dict(REQUIRED_PERMISSIONS)}
        try:
            import Quartz
            preflight = getattr(Quartz, "CGPreflightScreenCaptureAccess", None)
            if callable(preflight):
                result["screen_recording"] = bool(preflight())
        except Exception as exc:  # noqa: BLE001 - diagnostics only
            result["screen_recording_error"] = f"{type(exc).__name__}: {exc}"
        try:
            from ApplicationServices import AXIsProcessTrusted
            result["accessibility"] = bool(AXIsProcessTrusted())
        except Exception as exc:  # noqa: BLE001
            result["accessibility_error"] = f"{type(exc).__name__}: {exc}"
        return result

    @staticmethod
    def display_scale() -> dict:
        """Return the Retina backing scale from Quartz, or NOT VERIFIED off macOS."""
        if sys.platform != "darwin":
            return {"available": False, "platform": sys.platform,
                    "reason": "not running on macOS; display scale NOT VERIFIED"}
        try:
            import Quartz
            display = Quartz.CGMainDisplayID()
            pixels_wide = int(Quartz.CGDisplayPixelsWide(display))
            bounds = Quartz.CGDisplayBounds(display)
            logical_wide = float(bounds.size.width) or 0.0
            scale = (pixels_wide / logical_wide) if logical_wide else None
            return {"available": True, "display_id": int(display),
                    "physical_pixels": pixels_wide,
                    "logical_points": logical_wide, "scale": scale,
                    "verification": "NOT VERIFIED on this host"}
        except Exception as exc:  # noqa: BLE001 - Quartz missing
            return {"available": False, "platform": "macos",
                    "reason": f"Quartz unavailable: {type(exc).__name__}: {exc}"}

    def _connect_impl(self) -> None:
        if sys.platform != "darwin":
            self._logger.warning(
                "MacOSComputer is running on %s; macOS-specific behavior "
                "(Quartz capture/events, permissions, Retina) is NOT VERIFIED "
                "on this host", sys.platform)
        super()._connect_impl()

    def _build_capabilities(self) -> list[Capability]:
        caps = super()._build_capabilities()
        quartz_available = importlib.util.find_spec("Quartz") is not None
        caps.append(Capability(
            CapabilityName.WINDOW,
            self._window_backend_factory is not None and quartz_available,
            {"backend": "quartz", "requires": "pyobjc-framework-Quartz",
             "quartz_installed": quartz_available},
        ))
        return caps

    # ---- ComputerInterface (explicit macOS implementations) ------------
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None):
        """Capture the primary display with mss (Retina ratio handled)."""
        return self._take_screenshot(region=region, save_path=save_path)

    def click(self, x: float, y: float, *, button: str = "left", count: int = 1,
              hold_keys: str | None = None, timeout: float | None = None,
              cancel_token=None):
        return self._action("click", x=x, y=y, button=button, count=count,
                            hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def double_click(self, x: float, y: float, *, button: str = "left",
                     hold_keys: str | None = None, timeout: float | None = None,
                     cancel_token=None):
        return self._action("double_click", x=x, y=y, button=button,
                            hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def move(self, x: float, y: float, *, timeout: float | None = None,
             cancel_token=None):
        return self._action("move", x=x, y=y, timeout=timeout,
                            cancel_token=cancel_token)

    def drag(self, start, end, *, button: str = "left",
             hold_keys: str | None = None, timeout: float | None = None,
             cancel_token=None):
        return self._action("drag", start=list(start), end=list(end),
                            button=button, hold_keys=hold_keys,
                            timeout=timeout, cancel_token=cancel_token)

    def type_text(self, text: str, *, timeout: float | None = None,
                  cancel_token=None):
        """ASCII via pyautogui.write; non-ASCII via pyperclip + Cmd+V."""
        return self._action("type_text", text=text, timeout=timeout,
                            cancel_token=cancel_token)

    def press_key(self, keys: str, *, repeat: int = 1,
                  timeout: float | None = None, cancel_token=None):
        return self._action("press_key", keys=keys, repeat=repeat,
                            timeout=timeout, cancel_token=cancel_token)

    def scroll(self, direction: str, amount: int = 3, *, x: float | None = None,
               y: float | None = None, hold_keys: str | None = None,
               timeout: float | None = None, cancel_token=None):
        return self._action("scroll", direction=direction, amount=amount,
                            x=x, y=y, hold_keys=hold_keys, timeout=timeout,
                            cancel_token=cancel_token)

    def get_capabilities(self) -> list[Capability]:
        return list(self._capabilities)

    def get_window_backend(self):
        if self._window_backend_factory is None:
            return None, "window backend disabled"
        try:
            return self._window_backend_factory(), None
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"

    def get_window_manager(self):
        backend, why = self.get_window_backend()
        return (WindowManager(backend), None) if backend is not None else (None, why)

    def list_windows(self) -> list[WindowInfo]:
        backend, why = self.get_window_backend()
        if backend is None:
            raise WindowError(why or "window backend unavailable")
        return backend.list_windows()


__all__ = [
    "MacBackend", "MacOSComputer", "WindowInfo", "WindowError",
    "VERIFICATION_STATUS", "VERIFICATION_REASON", "BACKEND_PRIMITIVES",
    "REQUIRED_PERMISSIONS",
]
