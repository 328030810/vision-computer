#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.linux —— Linux/X11 Computer + window backend.

**Verification status: NOT VERIFIED.**  No Linux/X11 desktop was available in
the Phase 2 environment.  The backend uses the shared mss/pyautogui engine and
wmctrl/xdotool for windows; it is implemented but unexecuted on Linux.

**Wayland: NOT IMPLEMENTED.**  mss/pyautogui only understand X11 (or XWayland).
There is no native Wayland input/capture code; a Wayland session is detected
and reported as an unsupported capability.  XWayland sessions may still work
when ``DISPLAY`` is set.

``LinuxBackend`` is moved verbatim from ``computer_windows.py`` (wmctrl +
optional xdotool).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from vision_computer.core.errors import WindowError
from vision_computer.core.models import Capability, CapabilityName
from vision_computer.computer.desktop import DesktopComputer
from vision_computer.computer.window import WindowInfo, WindowManager

VERIFICATION_STATUS = "NOT_VERIFIED"
VERIFICATION_REASON = "No Linux X11 environment available for testing"

#: Native Wayland is intentionally **NOT IMPLEMENTED**.  These are the real
#: protocol limitations that would require a compositor-specific bridge
#: (e.g. the ``org.freedesktop.portal.Screenshot`` / ``RemoteDesktop`` portals):
WAYLAND_LIMITATIONS = {
    "screenshot": (
        "No global screenshot API: wlroots/X11-style root-window capture does "
        "not exist. The xdg-desktop-portal Screenshot interface needs an "
        "interactive portal session and compositor permission; mss only sees "
        "X11/XWayland surfaces."
    ),
    "input": (
        "No synthetic input without compositor permission: the RemoteDesktop "
        "portal (or a compositor-specific virtual-keyboard protocol) must be "
        "granted by the user; pyautogui's XTest calls only reach XWayland, "
        "not native Wayland clients."
    ),
    "window_enumeration": (
        "No global window list: wmctrl/xdotool require X11; Wayland compositors "
        "do not expose other clients' surfaces without a compositor protocol."
    ),
    "status": "NOT IMPLEMENTED",
    "workaround": "Run the X11 backend in an X11 session or an XWayland session "
                  "where DISPLAY is set; native Wayland remains unsupported.",
}

#: Linux/X11 requirements (documented; NOT VERIFIED in Phase 5).
X11_REQUIREMENTS = {
    "display": "X11 session (DISPLAY set); XWayland accepted when DISPLAY is set",
    "capture": "mss (XGetImage/XShm) or Pillow ImageGrab",
    "input": "pyautogui -> python-xlib/Xlib XTEST extension",
    "windows": "wmctrl (required for the window backend); xdotool optional "
               "(active-window detection)",
}


class LinuxBackend:
    name = "linux-x11"

    def __init__(self):
        if not shutil.which("wmctrl"):
            raise RuntimeError("需要安装 wmctrl(X11)。Wayland 不支持。")

    def list_windows(self) -> list[WindowInfo]:
        r = subprocess.run(["wmctrl", "-lGp"], capture_output=True, text=True, timeout=10)
        active = ""
        if shutil.which("xdotool"):
            a = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=5)
            active = a.stdout.strip()
        out = []
        for line in r.stdout.splitlines():
            parts = line.split(None, 8)
            if len(parts) < 9 or parts[1] == "-1":  # -1 = desktop/panel
                continue
            wid = int(parts[0], 16)
            x, y, w, h = (int(v) for v in parts[3:7])
            if w < 16 or h < 16:
                continue
            out.append(WindowInfo(wid, parts[8], "", x, y, w, h, False, active.isdigit() and int(active) == wid))
        return out

    def get(self, wid) -> WindowInfo | None:
        return next((w for w in self.list_windows() if w.id == wid), None)

    def focus(self, w: WindowInfo) -> None:
        r = subprocess.run(["wmctrl", "-ia", hex(w.id)], capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            raise WindowError(r.stderr.strip() or "wmctrl 失败")


class LinuxComputer(DesktopComputer):
    """Linux X11 Computer: mss capture + pyautogui input (NOT VERIFIED).

    Works on X11 and (through XWayland) on Wayland sessions that expose
    ``DISPLAY``.  Native Wayland is **not implemented**; the capability is
    advertised as unsupported and a warning is logged on connect.
    """

    platform_name = "linux"
    verification_status = VERIFICATION_STATUS
    verification_reason = VERIFICATION_REASON
    capture_backend = "mss (X11) + PIL.ImageGrab fallback"
    input_backend = "pyautogui (Xlib XTEST)"
    default_scroll_unit = 1
    default_paste_hotkey = "ctrl"

    def __init__(self, *, window_backend_factory=LinuxBackend, **kwargs):
        self._window_backend_factory = window_backend_factory
        super().__init__(**kwargs)

    @staticmethod
    def session_is_wayland() -> bool:
        """Whether the current session reports Wayland (native input unsupported)."""
        return (os.environ.get("XDG_SESSION_TYPE", "").strip().lower() == "wayland"
                or bool(os.environ.get("WAYLAND_DISPLAY")))

    @staticmethod
    def session_is_x11() -> bool:
        """Whether an X11/XWayland display is reachable (``DISPLAY`` set)."""
        return bool(os.environ.get("DISPLAY"))

    @classmethod
    def wayland_status(cls) -> dict:
        """Explicit Wayland capability/limitation record (NOT IMPLEMENTED)."""
        return {
            "implemented": False,
            "status": "NOT IMPLEMENTED",
            "reason": "native Wayland input/capture is NOT IMPLEMENTED; "
                      "X11/XWayland only",
            "session_is_wayland": cls.session_is_wayland(),
            "display_set": bool(os.environ.get("DISPLAY")),
            "limitations": dict(WAYLAND_LIMITATIONS),
        }

    @staticmethod
    def x11_status() -> dict:
        """Real X11 tool/display availability (NOT VERIFIED without hardware)."""
        return {
            "session_is_x11": bool(os.environ.get("DISPLAY")),
            "display": os.environ.get("DISPLAY") or None,
            "wmctrl": shutil.which("wmctrl"),
            "xdotool": shutil.which("xdotool"),
            "requirements": dict(X11_REQUIREMENTS),
        }

    def _connect_impl(self) -> None:
        if sys.platform != "linux":
            self._logger.warning(
                "LinuxComputer is running on %s; Linux/X11 behavior (mss X11 "
                "capture, XTEST input, wmctrl) is NOT VERIFIED on this host",
                sys.platform)
        super()._connect_impl()
        if self.session_is_wayland():
            self._logger.warning(
                "Wayland session detected: native Wayland input/capture is NOT "
                "IMPLEMENTED (no global screenshot API; no synthetic input "
                "without compositor permission); only X11/XWayland is attempted"
            )

    def _build_capabilities(self) -> list[Capability]:
        caps = super()._build_capabilities()
        wmctrl_available = shutil.which("wmctrl") is not None
        caps.append(Capability(
            CapabilityName.WINDOW,
            self._window_backend_factory is not None and wmctrl_available,
            {"backend": "linux-x11", "requires": "wmctrl",
             "wmctrl_installed": wmctrl_available},
        ))
        caps.append(Capability(
            CapabilityName.WAYLAND, False,
            {"reason": "native Wayland backend NOT IMPLEMENTED; X11/XWayland only",
             "status": "NOT IMPLEMENTED",
             "session_is_wayland": self.session_is_wayland(),
             "limitations": dict(WAYLAND_LIMITATIONS)},
        ))
        return caps

    # ---- ComputerInterface (explicit Linux/X11 implementations) --------
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None):
        """Capture the primary X11 display with mss."""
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
        """ASCII via pyautogui.write; non-ASCII via pyperclip + Ctrl+V."""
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
    "LinuxBackend", "LinuxComputer", "WindowInfo", "WindowError",
    "VERIFICATION_STATUS", "VERIFICATION_REASON", "WAYLAND_LIMITATIONS",
    "X11_REQUIREMENTS",
]
