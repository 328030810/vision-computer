#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""computer.desktop â€”â€” PyAutoGUI/mss desktop adapter (moved from computer_core).

This is the default desktop adapter for Windows, macOS and Linux/X11.  It owns
all platform-sensitive primitives (DPI setup, scroll units, modifier key names,
clipboard paste hotkey).  Platform modules (``windows.py``/``macos.py``/
``linux.py``) subclass :class:`DesktopComputer` and add their window backends.

``computer_core.py`` re-exports the legacy names (:class:`PyAutoGUIScreen` as
``Screen`` and :class:`PyAutoGUIExecutor` as ``Executor``) unchanged.
"""
from __future__ import annotations

import base64
import ctypes
import io
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from vision_computer.computer.motion import bezier_path, even_timing
from vision_computer.core.errors import ComputerError
from vision_computer.core.events import EventBus
from vision_computer.core.models import (
    Action,
    ActionResult,
    BBox,
    Capability,
    CapabilityName,
    Device,
    Screenshot,
)
from vision_computer.computer.base import BaseComputer

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")

if IS_WIN:  # make Windows return real pixel coordinates instead of scaled ones
    try:
        import ctypes

        # The in-process Rust capture engine captures physical pixels and
        # requires Per-Monitor-V2 awareness.  PMv2 can only be selected before
        # the process creates its first window, so this must run at import.
        if not ctypes.windll.user32.SetProcessDpiAwarenessContext(
                ctypes.c_void_p(-4)):
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    try:
        # Import the Rust .pyd early, before any VC window exists, so its
        # module initializer can also claim Per-Monitor-V2 (Phase 2 note).
        # An import failure is recorded in the adapter and reported as a
        # structured capture error on first use - there is no Python fallback.
        from vision_computer.computer import vc_screenshot_capture as _vc_capture  # noqa: F401
    except Exception:  # noqa: BLE001 - surfaced by the adapter on first capture
        pass

try:
    import mss
    import pyautogui
    import pyperclip
    from PIL import Image
except ImportError as e:
    # Never call sys.exit() at import time: this module is a library and may
    # be imported by a host process (or collected by pytest).
    raise ImportError(
        f"Missing dependency: {e.name or e}. Install the runtime dependencies with "
        "'pip install -r requirements.txt' (or 'pip install vision-computer')."
    ) from e

# Actions that only "look" and never move the mouse/keyboard.
READ_ONLY = {"screenshot", "zoom", "wait", "mouse_move", "cursor_position"}
SCROLL_UNIT = 5 if IS_MAC else 1  # macOS scroll units are "lines"; enlarge a bit
SUPER = "command" if IS_MAC else "win"
KEY_ALIASES = {
    "return": "enter", "kp_enter": "enter", "escape": "esc",
    "page_up": "pageup", "prior": "pageup", "page_down": "pagedown", "next": "pagedown",
    "caps_lock": "capslock", "print": "printscreen", "menu": "apps",
    "control": "ctrl", "control_l": "ctrl", "control_r": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrl",
    "alt_l": "alt", "alt_r": "alt", "option": "alt",
    "shift_l": "shift", "shift_r": "shift",
    "super": SUPER, "super_l": SUPER, "super_r": SUPER, "meta": SUPER,
    "cmd": SUPER, "command": SUPER, "windows": SUPER, "win": SUPER,
    "minus": "-", "plus": "+", "equal": "=", "comma": ",", "period": ".",
    "slash": "/", "backslash": "\\", "semicolon": ";", "apostrophe": "'",
    "grave": "`", "bracketleft": "[", "bracketright": "]",
}


def normalize_combo(text: str) -> list[str]:
    """Turn "ctrl+s" / "Return" / "alt+Tab" into pyautogui key names."""
    text = (text or "").strip()
    if text == "+":
        parts = ["+"]
    elif text.endswith("++") and len(text) > 2:
        parts = [p for p in text[:-2].split("+") if p.strip()] + ["+"]
    else:
        parts = [p for p in text.split("+") if p.strip()]
    keys: list[str] = []
    for p in parts:
        k = p.strip()
        low = k.lower()
        if len(k) == 1:
            k = low if k.isalpha() else k
        else:
            k = KEY_ALIASES.get(low, low)
        if k not in pyautogui.KEYBOARD_KEYS:
            raise ValueError(f"ä¸è®¤è¯†çš„æŒ‰é”®: {p!r}")
        keys.append(k)
    if not keys:
        raise ValueError("ç¼ºå°‘æŒ‰é”®")
    return keys


def configure_pyautogui(*, failsafe: bool = True, pause: float = 0.0) -> None:
    """Global pyautogui settings used by the legacy tool layer."""
    pyautogui.FAILSAFE = bool(failsafe)
    pyautogui.PAUSE = float(pause)


_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_ABSOLUTE = 0x8000


def send_mouse_move(x: float, y: float, width: int, height: int) -> None:
    """Deliver an absolute mouse-move *input event* (Windows).

    pyautogui moves the pointer with ``SetCursorPos``, which WinUI/pointer-based
    surfaces (notably the new Paint ink canvas) can ignore during a drag: the
    button press lands, but the stroke never follows.  ``mouse_event`` with
    ``MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE`` produces a real pointer move.
    This is the same Win32 API pyautogui itself uses for mouse buttons; input
    stays in Python (no Rust).
    """
    nx = 65536 * int(x) // max(1, int(width)) + 1
    ny = 65536 * int(y) // max(1, int(height)) + 1
    ctypes.windll.user32.mouse_event(
        _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE,
        ctypes.c_long(nx), ctypes.c_long(ny), 0, 0)


def new_mss_session():
    """Create an mss capture session (``mss.MSS`` on modern versions).

    ``mss.mss`` is deprecated in mss 10.x and emits a ``DeprecationWarning``
    on every capture; prefer the class when it exists and fall back to the
    legacy factory for older releases.
    """
    factory = getattr(mss, "MSS", None)
    if factory is None:
        factory = mss.mss
    return factory()


# ----------------------------------------------------------------------------
# Screen: capture + coordinate mapping (legacy Screen implementation)
# ----------------------------------------------------------------------------

class PyAutoGUIScreen:
    """Capture the primary display, resize it, and map screenshot coordinates.

    The public attributes and methods are identical to the legacy
    ``computer_core.Screen``.  ``version`` is a new additive counter used by the
    Locator interface; legacy callers can ignore it.
    """

    def __init__(self, max_edge: int = 1280, jpeg_quality: int = 85, save_dir: Path | None = None):
        self.max_edge = max_edge
        self.quality = jpeg_quality
        self.save_dir = save_dir
        self.shot_count = 0
        self.geo: tuple[int, int, int, int, int, int] | None = None  # pw,ph,lw,lh,ow,oh
        self.last_img = None  # most recent screenshot (screenshot coordinates, PIL image)
        self.fresh = False  # no screen-changing action since the last capture
        self.region: tuple[int, int, int, int] | None = None  # pyautogui-coordinate rectangle
        self.version = 0  # number of captures; used as screenshot_version

    # ---- capture a single window/region ----
    @staticmethod
    def clip(rect) -> tuple[int, int, int, int]:
        """Clamp a rectangle to the primary display; raise if < 16x16 after clipping."""
        lw, lh = pyautogui.size()
        x0, y0, x1, y1 = (int(round(v)) for v in rect)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(lw, x1), min(lh, y1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            raise ValueError(f"ç›®æ ‡åŒºåŸŸä¸åœ¨ä¸»æ˜¾ç¤ºå™¨èŒƒå›´å†…,æˆ–å¤ªå°(è£å‰ªåŽ {max(0, x1 - x0)}x{max(0, y1 - y0)};å±å¹• {lw}x{lh})")
        return x0, y0, x1, y1

    def set_region(self, rect) -> None:
        """rect=(x0,y0,x1,y1) in pyautogui coordinates; subsequent captures use it."""
        self.region = self.clip(rect)
        self.geo = None

    def clear_region(self) -> None:
        self.region = None
        self.geo = None

    def _view(self) -> "Image.Image":
        img = self._grab()
        if self.region is None:
            return img
        lw, lh = pyautogui.size()
        fx, fy = img.width / lw, img.height / lh
        x0, y0, x1, y1 = self.region
        return img.crop((round(x0 * fx), round(y0 * fy), round(x1 * fx), round(y1 * fy)))

    @staticmethod
    def _grab() -> "Image.Image":
        if IS_WIN:
            # Windows screen capture is served only by the in-process Rust
            # engine (PyO3 ``vc_screenshot`` extension).  The legacy ctypes
            # DLL is no longer used by the runtime path.
            from vision_computer.computer.vc_screenshot_capture import get_backend

            backend = get_backend()
            monitor = backend.primary_monitor()
            return DesktopComputer._rust_frame_to_image(
                backend.capture(monitor.index))
        with mss.mss() as sct:
            raw = sct.grab(sct.monitors[1])  # primary display
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def _geometry(self, img: "Image.Image"):
        pw, ph = img.size  # physical pixels (2x logical on Retina)
        if self.region is not None:
            lw, lh = self.region[2] - self.region[0], self.region[3] - self.region[1]
        else:
            lw, lh = pyautogui.size()
        s = min(1.0, self.max_edge / max(pw, ph))
        return pw, ph, lw, lh, max(1, round(pw * s)), max(1, round(ph * s))

    def encode_b64(self, img: "Image.Image") -> tuple[str, str]:
        """Image -> (base64 text, mime); model-neutral."""
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=self.quality)
        return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"

    def _encode(self, img: "Image.Image") -> dict:
        data, mime = self.encode_b64(img)
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}

    def grab_resized(self) -> "Image.Image":
        """Capture and resize to the model-facing size, updating geometry."""
        img = self._view()
        self.geo = self._geometry(img)
        ow, oh = self.geo[4], self.geo[5]
        if (ow, oh) != img.size:
            img = img.resize((ow, oh), Image.LANCZOS)
        self.last_img = img
        self.version += 1
        return img

    def adopt_captured_image(self, img: "Image.Image") -> "Image.Image":
        """Adopt an already-captured full-view image as the current frame.

        Used for the Rust post-action frame: the frame was captured by the
        engine *after* the action completed and must become the coordinate
        basis for the Agent's next call.  Applies the same window-region crop
        and ``max_edge`` resize as :meth:`grab_resized`, but never captures
        again (that would risk returning a different frame than the one Rust
        proved post-action).
        """
        if self.region is not None:
            lw, lh = pyautogui.size()
            fx, fy = img.width / lw, img.height / lh
            x0, y0, x1, y1 = self.region
            img = img.crop((round(x0 * fx), round(y0 * fy),
                            round(x1 * fx), round(y1 * fy)))
        self.geo = self._geometry(img)
        ow, oh = self.geo[4], self.geo[5]
        if (ow, oh) != img.size:
            img = img.resize((ow, oh), Image.LANCZOS)
        self.last_img = img
        self.version += 1
        self.fresh = True
        return img

    def capture_image(self) -> "Image.Image":
        """Capture and return a PIL image in screenshot coordinates."""
        img = self.grab_resized()
        self.fresh = True
        if self.save_dir:
            self.shot_count += 1
            img.save(self.save_dir / f"shot_{self.shot_count:03d}.png")
        return img

    def capture(self) -> dict:
        return self._encode(self.capture_image())

    def zoom(self, region) -> dict:
        return self._encode(self.zoom_image(region))

    def zoom_image(self, region) -> "Image.Image":
        img = self._view()
        geo = self._geometry(img)
        self.geo = geo
        pw, ph, _, _, ow, oh = geo
        x0, y0, x1, y1 = [float(v) for v in region]
        x0, x1 = sorted((max(0.0, x0), min(float(ow), x1)))
        y0, y1 = sorted((max(0.0, y0), min(float(oh), y1)))
        if x1 - x0 < 2 or y1 - y0 < 2:
            raise ValueError(f"zoom åŒºåŸŸæ— æ•ˆ: {region}(æˆªå›¾å¤§å° {ow}x{oh})")
        fx, fy = pw / ow, ph / oh
        crop = img.crop((round(x0 * fx), round(y0 * fy), round(x1 * fx), round(y1 * fy)))
        s = min(ow / crop.width, oh / crop.height)
        return crop.resize((max(1, round(crop.width * s)), max(1, round(crop.height * s))), Image.LANCZOS)

    def to_logical(self, coord) -> tuple[int, int]:
        """Screenshot coordinates -> pyautogui screen coordinates."""
        if self.geo is None:
            self.capture()
        _, _, lw, lh, ow, oh = self.geo
        x, y = float(coord[0]), float(coord[1])
        if not (0 <= x <= ow and 0 <= y <= oh):
            raise ValueError(f"åæ ‡ ({x:.0f}, {y:.0f}) è¶…å‡ºæˆªå›¾èŒƒå›´ {ow}x{oh}")
        ox, oy = (self.region[0], self.region[1]) if self.region else (0, 0)
        return ox + min(lw - 1, round(x * lw / ow)), oy + min(lh - 1, round(y * lh / oh))

    def cursor_in_shot_space(self) -> tuple[int, int]:
        if self.geo is None:
            self.capture()
        _, _, lw, lh, ow, oh = self.geo
        x, y = pyautogui.position()
        ox, oy = (self.region[0], self.region[1]) if self.region else (0, 0)
        return round((x - ox) * ow / lw), round((y - oy) * oh / lh)


# ----------------------------------------------------------------------------
# Executor: the legacy 17 actions (moved unchanged)
# ----------------------------------------------------------------------------

class PyAutoGUIExecutor:
    NAMES = {
        "screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click",
        "triple_click", "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up",
        "cursor_position", "scroll", "type", "key", "hold_key", "wait", "path",
    }

    def __init__(self, screen: PyAutoGUIScreen, delay: float = 0.5, dry_run: bool = False, *,
                 scroll_unit: int | None = None, paste_hotkey: str | None = None):
        self.screen = screen
        self.delay = delay
        self.dry_run = dry_run
        self.recorder = None  # set to a Recorder to record successful actions
        self.move_duration = 0.12
        self.drag_duration = 0.5
        self.type_interval = 0.01
        self.scroll_unit = SCROLL_UNIT if scroll_unit is None else int(scroll_unit)
        self.paste_hotkey = ("command" if IS_MAC else "ctrl") if paste_hotkey is None else str(paste_hotkey)

    def run(self, name: str, inp: dict):
        if name not in self.NAMES:
            raise ValueError(f"æœªå®žçŽ°çš„åŠ¨ä½œ: {name}")
        if self.dry_run and name not in ("screenshot", "zoom", "cursor_position"):
            return "OK (dry run: not executed)"
        out = getattr(self, f"do_{name}")(inp)
        if name not in ("screenshot", "zoom", "cursor_position", "wait"):
            self.screen.fresh = False
        if name not in READ_ONLY:
            time.sleep(self.delay)
        return out

    # ---- helpers ----
    @staticmethod
    def _mods(inp: dict) -> list[str]:
        raw = inp.get("text")
        return normalize_combo(raw) if raw else []

    @staticmethod
    @contextmanager
    def _held(keys: list[str]):
        for k in keys:
            pyautogui.keyDown(k)
        try:
            yield
        finally:
            for k in reversed(keys):
                pyautogui.keyUp(k)

    def _move(self, coord, duration: float | None = None):
        if coord is None:
            return
        x, y = self.screen.to_logical(coord)
        self._move_curve(x, y, self.move_duration if duration is None else duration)

    @staticmethod
    def _move_absolute(x: float, y: float) -> None:
        """Move the pointer to one logical-screen point.

        On Windows this is a real mouse-move input event so pointer-based
        applications (WinUI, the new Paint) track the sampled curve; elsewhere
        pyautogui.moveTo remains the backend.  The pyautogui fail-safe is
        checked on every step, exactly like pyautogui.moveTo does.
        """
        check = getattr(pyautogui, "failSafeCheck", None)
        if check is not None and (int(x), int(y)) not in pyautogui.FAILSAFE_POINTS:
            check()
        if IS_WIN:
            width, height = pyautogui.size()
            send_mouse_move(x, y, width, height)
        else:
            pyautogui.moveTo(x, y)

    def _move_curve(self, x: float, y: float, duration: float) -> None:
        """Move to (x, y) along a human-like cubic Bezier curve.

        The total move time is unchanged from the straight-line behaviour; the
        sampled points are fed as pointer moves one by one on an absolute
        schedule, so per-call overhead does not stretch the duration.
        """
        duration = max(0.0, float(duration or 0.0))
        if duration <= 0.0:
            self._move_absolute(x, y)
            return
        try:
            width, height = pyautogui.size()
            bounds = (0.0, 0.0, float(max(0, width - 1)), float(max(0, height - 1)))
        except Exception:  # noqa: BLE001 - an unknown screen size only drops the clamp
            bounds = None
        current = pyautogui.position()
        points = bezier_path((current[0], current[1]), (x, y), bounds=bounds)
        started = time.perf_counter()
        last = len(points) - 1
        for index, (px, py) in enumerate(points[1:], 1):
            remaining = started + duration * index / last - time.perf_counter()
            if remaining > 0:
                time.sleep(remaining)
            self._move_absolute(px, py)

    def _click(self, inp: dict, button: str, clicks: int):
        self._move(inp.get("coordinate"))
        with self._held(self._mods(inp)):
            pyautogui.click(button=button, clicks=clicks, interval=0.08)
        return "OK"

    def _paste(self, text: str):
        """Non-ASCII text (Chinese etc.) is pasted via the clipboard."""
        try:
            old = pyperclip.paste()
        except Exception:
            old = None
        pyperclip.copy(text)
        time.sleep(0.1)
        pyautogui.hotkey(self.paste_hotkey, "v")
        time.sleep(0.3)
        if old is not None:
            try:
                pyperclip.copy(old)
            except Exception:
                pass

    # ---- legacy actions (17) + the additive path action ----
    def do_screenshot(self, inp):
        return [self.screen.capture()]

    def do_zoom(self, inp):
        return [self.screen.zoom(inp["region"])]

    def do_left_click(self, inp):
        return self._click(inp, "left", 1)

    def do_right_click(self, inp):
        return self._click(inp, "right", 1)

    def do_middle_click(self, inp):
        return self._click(inp, "middle", 1)

    def do_double_click(self, inp):
        return self._click(inp, "left", 2)

    def do_triple_click(self, inp):
        return self._click(inp, "left", 3)

    def do_left_click_drag(self, inp):
        self._move(inp["start_coordinate"])
        x, y = self.screen.to_logical(inp["coordinate"])
        with self._held(self._mods(inp)):
            pyautogui.mouseDown(button="left")
            try:
                self._move_curve(x, y, self.drag_duration)
            finally:
                pyautogui.mouseUp(button="left")
        return "OK"

    def do_path(self, inp):
        """DD-style ``/path``: down at the first point, walk all points, up."""
        points = inp.get("points")
        if not points or len(points) < 2:
            raise ValueError("path needs at least two points")
        moved = []
        for point in points:
            try:
                px, py = point
            except (TypeError, ValueError):
                raise ValueError("every path point must be an [x, y] pair") from None
            moved.append(self.screen.to_logical((px, py)))
        _, dues = even_timing(len(moved), inp.get("duration_ms"))
        self._move_absolute(moved[0][0], moved[0][1])
        time.sleep(0.015)
        pyautogui.mouseDown(button="left")
        try:
            started = time.perf_counter()
            for due, (x, y) in zip(dues, moved[1:]):
                remaining = started + due - time.perf_counter()
                if remaining > 0:
                    time.sleep(remaining)
                self._move_absolute(x, y)
        finally:
            pyautogui.mouseUp(button="left")
        return "OK"

    def do_mouse_move(self, inp):
        self._move(inp["coordinate"])
        return "OK"

    def do_left_mouse_down(self, inp):
        pyautogui.mouseDown(button="left")
        return "OK"

    def do_left_mouse_up(self, inp):
        pyautogui.mouseUp(button="left")
        return "OK"

    def do_cursor_position(self, inp):
        x, y = self.screen.cursor_in_shot_space()
        return f"X={x}, Y={y}"

    def do_scroll(self, inp):
        self._move(inp.get("coordinate"))
        direction = inp["scroll_direction"]
        n = max(1, int(inp.get("scroll_amount", 3))) * self.scroll_unit
        with self._held(self._mods(inp)):
            if direction == "up":
                pyautogui.scroll(n)
            elif direction == "down":
                pyautogui.scroll(-n)
            elif direction == "left":
                pyautogui.hscroll(-n)
            elif direction == "right":
                pyautogui.hscroll(n)
            else:
                raise ValueError(f"æœªçŸ¥æ»šåŠ¨æ–¹å‘: {direction}")
        return "OK"

    def do_type(self, inp):
        text = inp["text"]
        if text.isascii():
            pyautogui.write(text, interval=self.type_interval)
        else:
            self._paste(text)
        return "OK"

    def do_key(self, inp):
        keys = normalize_combo(inp["text"])
        repeat = max(1, min(100, int(inp.get("repeat", 1))))
        for _ in range(repeat):
            if len(keys) == 1:
                pyautogui.press(keys[0])
            else:
                pyautogui.hotkey(*keys)
            time.sleep(0.05)
        return "OK"

    def do_hold_key(self, inp):
        keys = normalize_combo(inp["text"])
        duration = max(0.0, min(300.0, float(inp["duration"])))
        for k in keys:
            pyautogui.keyDown(k)
        try:
            time.sleep(duration)
        finally:
            for k in reversed(keys):
                pyautogui.keyUp(k)
        return "OK"

    def do_wait(self, inp):
        time.sleep(max(0.0, min(300.0, float(inp["duration"]))))
        return "OK"


# ----------------------------------------------------------------------------
# ComputerInterface adapter
# ----------------------------------------------------------------------------

class DesktopComputer(BaseComputer):
    """ComputerInterface implementation backed by PyAutoGUIScreen/Executor."""

    platform_name = "desktop"
    verification_status = "NOT_VERIFIED"
    default_scroll_unit = SCROLL_UNIT
    default_paste_hotkey = "command" if IS_MAC else "ctrl"

    def __init__(self, *, max_edge: int = 1280, jpeg_quality: int = 85,
                 save_dir: Path | None = None, delay: float = 0.5, dry_run: bool = False,
                 screen: PyAutoGUIScreen | None = None, executor: PyAutoGUIExecutor | None = None,
                 event_bus: EventBus | None = None, device_id: str | None = None,
                 device_name: str | None = None, scroll_unit: int | None = None,
                 paste_hotkey: str | None = None):
        self.screen = screen if screen is not None else PyAutoGUIScreen(
            max_edge=max_edge, jpeg_quality=jpeg_quality, save_dir=save_dir)
        self._scroll_unit = int(self.default_scroll_unit if scroll_unit is None else scroll_unit)
        self._paste_hotkey = str(self.default_paste_hotkey if paste_hotkey is None else paste_hotkey)
        self.executor = executor if executor is not None else PyAutoGUIExecutor(
            self.screen, delay=delay, dry_run=dry_run,
            scroll_unit=self._scroll_unit, paste_hotkey=self._paste_hotkey)
        capabilities = self._build_capabilities()
        device = Device(
            id=device_id or f"{self.platform_name}:primary",
            name=device_name or f"{self.platform_name} desktop",
            platform=self.platform_name,
            kind="desktop",
            capabilities=capabilities,
            metadata={
                "scroll_unit": self._scroll_unit,
                "paste_hotkey": self._paste_hotkey,
                "backend": type(self).__name__,
                "verification_status": self.verification_status,
                "verification_reason": str(getattr(self, "verification_reason", "") or ""),
                "capture_backend": str(getattr(
                    self, "capture_backend",
                    "rust-screenshot (in-process PyO3 vc_screenshot .pyd)" if IS_WIN else "mss")),
                "input_backend": str(getattr(self, "input_backend", "pyautogui")),
            },
        )
        super().__init__(device, capabilities, event_bus=event_bus)

    # ---- capabilities --------------------------------------------------
    def _build_capabilities(self) -> list[Capability]:
        return [
            Capability(CapabilityName.SCREENSHOT, True,
                       {"backend": "rust-screenshot (in-process PyO3 vc_screenshot .pyd)",
                        "fallback": None, "region": True}),
            Capability(CapabilityName.POINTER, True, {"backend": "pyautogui"}),
            Capability(CapabilityName.KEYBOARD, True, {"backend": "pyautogui"}),
            Capability(CapabilityName.CLIPBOARD, True, {"backend": "pyperclip"}),
            # The legacy capability stays False until a multi-monitor host is
            # available (Phase 5 only had a single monitor).  Per-monitor
            # capture itself is implemented and advertised separately.
            Capability(CapabilityName.MULTI_MONITOR, False,
                       {"capture": "primary-monitor", "coordinate_offsets": True,
                        "per_monitor_capture": True,
                        "verified_on_multi_monitor_host": False}),
            Capability("monitor_capture", True,
                       {"backend": "rust-screenshot (in-process PyO3 vc_screenshot .pyd)",
                        "capture": "per-monitor",
                        "verified_on_multi_monitor_host": False}),
            Capability("dpi_scaling", True, {"mechanism": "coordinate_transform"}),
            Capability("rotation", True, {"angles": [0, 90, 180, 270],
                                          "auto_detect": False,
                                          "mechanism": "coordinate_transform"}),
            Capability("timeout", True, {"scope": "action"}),
            Capability("cancellation", True, {"mechanism": "token"}),
        ]

    # ---- lifecycle hooks ----------------------------------------------
    def _connect_impl(self) -> None:
        configure_pyautogui(failsafe=True, pause=0.0)

    def _disconnect_impl(self) -> None:
        pass

    def create_executor(self, *, delay: float = 0.0, dry_run: bool | None = None) -> PyAutoGUIExecutor:
        """Create another executor over the same screen (used by the rule engine)."""
        if dry_run is None:
            dry_run = bool(self.executor.dry_run)
        return PyAutoGUIExecutor(self.screen, delay=delay, dry_run=dry_run,
                                 scroll_unit=self._scroll_unit, paste_hotkey=self._paste_hotkey)

    # ---- capture -------------------------------------------------------
    def get_screenshot(self, *, region: tuple[float, float, float, float] | None = None,
                       save_path: str | None = None,
                       monitor: int | None = None) -> Screenshot:
        """Capture the primary display (or a screen-space region) with Rust.

        Screen capture is performed in-process by the Rust screenshot engine
        (the PyO3 ``vc_screenshot`` extension loaded through
        :mod:`vision_computer.computer.vc_screenshot_capture`).  Python
        capture backends are disabled, so a Rust failure is reported as a
        structured ``ComputerError`` with no fallback.  The returned frame is
        resized to ``max_edge`` and carries the coordinate transform needed to
        map screenshot pixels back to the input space pyautogui uses (DPI
        scaling, monitor origin, rotation).

        ``monitor`` is an additive Phase 5 extension: ``None`` captures the
        primary monitor; an integer ``N >= 1`` captures the N-th Rust monitor
        (see :meth:`list_monitors`).  ``region`` is then relative to the
        selected monitor's input coordinate space.
        """
        return self._take_screenshot(region=region, save_path=save_path,
                                     monitor=monitor)

    # ---- monitor enumeration ------------------------------------------
    def list_monitors(self) -> list[dict[str, Any]]:
        """Enumerate monitors through the in-process Rust capture engine.

        Returns one dictionary per physical monitor with the 1-based
        ``index`` accepted by :meth:`get_screenshot` (``monitor=``), physical
        ``left/top/width/height``, input-space ``input_left/input_top/
        input_width/input_height``, ``scale`` and ``is_primary``.
        """
        from vision_computer.computer.vc_screenshot_capture import (
            RustBackendUnavailable, RustCaptureError, get_backend,
        )

        try:
            backend = get_backend()
            rust_monitors = backend.monitors()
        except RustBackendUnavailable as exc:
            raise ComputerError(
                f"Rust screenshot backend is unavailable: {exc}",
                details={"backend": "rust", "kind": "unavailable"}) from exc
        except RustCaptureError as exc:
            raise ComputerError(
                str(exc), details={"backend": "rust", "code": exc.code}) from exc

        monitors: list[dict[str, Any]] = []
        for monitor in rust_monitors:
            phys_w, phys_h = int(monitor.width), int(monitor.height)
            if phys_w <= 0 or phys_h <= 0:
                continue
            input_w, input_h = self._monitor_input_size_from(monitor)
            scale_x = phys_w / float(input_w) if input_w else 1.0
            scale_y = phys_h / float(input_h) if input_h else 1.0
            monitors.append({
                "index": monitor.index + 1,
                "left": int(monitor.origin_x),
                "top": int(monitor.origin_y),
                "width": phys_w,
                "height": phys_h,
                "input_left": int(round(int(monitor.origin_x) / scale_x)),
                "input_top": int(round(int(monitor.origin_y) / scale_y)),
                "input_width": int(input_w),
                "input_height": int(input_h),
                "scale": [float(scale_x), float(scale_y)],
                "is_primary": bool(monitor.is_primary),
            })
        if not monitors:
            raise ComputerError(
                "Rust screenshot engine reported monitors with invalid geometry")
        return monitors

    def _monitor_input_size_from(self, monitor) -> tuple[int, int]:
        """Input-space size of a Rust ``Monitor``.

        The primary monitor's input size comes from pyautogui (physical
        pixels because the process is Per-Monitor-V2 aware); other monitors
        are assumed to share the primary's input space, which is true for a
        per-monitor aware process.
        """
        if bool(getattr(monitor, "is_primary", False)):
            input_w, input_h = self._input_size()
            if input_w > 0 and input_h > 0:
                return input_w, input_h
        return int(monitor.width), int(monitor.height)

    def _monitor_input_size(self, monitor: dict[str, Any], index: int) -> tuple[int, int]:
        """Input-space size of monitor ``index`` (1-based).

        The primary monitor's size comes from pyautogui (logical or physical
        depending on process DPI awareness); other monitors are assumed to be
        in the same input space as their physical capture size (true when the
        process is per-monitor DPI aware).
        """
        if index == 1:
            input_w, input_h = self._input_size()
            if input_w > 0 and input_h > 0:
                return input_w, input_h
        return int(monitor.get("width", 0)), int(monitor.get("height", 0))

    def capture_monitor(self, index: int = 0, *, save_path: str | None = None) -> Screenshot:
        """Capture one physical monitor by 0-based index (additive Phase 5 API).

        Uses :meth:`list_monitors` (backed by the Rust engine) to translate
        the 0-based index into the 1-based index accepted by
        :meth:`get_screenshot`.
        """
        monitors = self.list_monitors()
        try:
            position = int(index)
        except (TypeError, ValueError) as exc:
            raise ComputerError(f"monitor index must be an integer, got {index!r}") from exc
        if position < 0 or position >= len(monitors):
            raise ComputerError(
                f"monitor index {position} out of range (detected {len(monitors)} monitor(s))"
            )
        monitor = monitors[position]
        return self.get_screenshot(monitor=int(monitor["index"]), save_path=save_path)

    def _take_screenshot(self, *, region=None, save_path=None,
                         monitor: int | None = None) -> Screenshot:
        self._ensure_connected()
        self._check_cancelled("get_screenshot")
        raw, info = self._capture_primary(region, monitor)

        width, height = raw.size
        max_edge = int(getattr(self.screen, "max_edge", 1280) or 0)
        if max_edge > 0 and max(width, height) > max_edge:
            factor = max_edge / float(max(width, height))
            out_size = (max(1, int(round(width * factor))),
                        max(1, int(round(height * factor))))
            image = raw.resize(out_size, Image.LANCZOS)
        else:
            image = raw

        region_box = None
        if region is not None:
            ox, oy = info["origin"]
            rw, rh = info["screen_size"]
            region_box = BBox(float(ox), float(oy), float(rw), float(rh))

        metadata = {
            "capture_backend": info["capture_backend"],
            "raw_size": [int(info["raw_size"][0]), int(info["raw_size"][1])],
            "screen_size": [float(info["screen_size"][0]), float(info["screen_size"][1])],
            "monitor": info.get("monitor"),
            "monitor_index": int(monitor) if monitor is not None else None,
            "monitor_count": int(info.get("monitor_count", 1)),
            "dpi_scale": float(info.get("dpi_scale", 1.0)),
            "rotation": int(info.get("rotation", 0)),
            "max_edge": max_edge or None,
        }
        shot = self._publish_screenshot(
            image,
            screen_size=info["screen_size"],
            screen_origin=info["origin"],
            screen_id="primary" if monitor is None else f"monitor-{int(monitor)}",
            rotation=int(info.get("rotation", 0)),
            dpi_scale=float(info.get("dpi_scale", 1.0)),
            save_path=save_path,
            metadata=metadata,
            region=region_box,
        )
        # Keep the legacy PyAutoGUIScreen geometry coherent, so code that mixes
        # the Computer port with the legacy Screen/Executor sees one geometry.
        try:
            self.screen.geo = (
                int(info["raw_size"][0]), int(info["raw_size"][1]),
                int(round(info["screen_size"][0])), int(round(info["screen_size"][1])),
                int(image.width), int(image.height),
            )
            self.screen.last_img = image
            self.screen.fresh = True
            self.screen.region = (
                (int(round(region_box.x0)), int(round(region_box.y0)),
                 int(round(region_box.x1)), int(round(region_box.y1)))
                if region_box is not None else None
            )
        except Exception:  # noqa: BLE001 - legacy bookkeeping is best effort
            pass
        return shot

    # ---- capture backends ---------------------------------------------
    def _input_size(self) -> tuple[int, int]:
        try:
            size = pyautogui.size()
            return int(size[0]), int(size[1])
        except Exception:  # noqa: BLE001 - fall back to the physical capture size
            return 0, 0

    @staticmethod
    def _clamp_region(region, input_w: int, input_h: int):
        x0, y0, x1, y1 = (float(v) for v in region)
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        x0 = max(0.0, min(float(input_w) - 1.0, x0))
        x1 = max(0.0, min(float(input_w), x1))
        y0 = max(0.0, min(float(input_h) - 1.0, y0))
        y1 = max(0.0, min(float(input_h), y1))
        if x1 - x0 < 1.0 or y1 - y0 < 1.0:
            raise ComputerError(
                f"invalid screenshot region {region!r} after clipping to "
                f"{input_w}x{input_h}: {x1 - x0:g}x{y1 - y0:g}"
            )
        return x0, y0, x1, y1

    def _select_monitor(self, monitors: list[dict[str, Any]],
                        monitor_index: int | None) -> tuple[int, dict[str, Any]]:
        """Resolve the 1-based mss monitor index (``None`` = primary)."""
        if len(monitors) < 2:
            raise ComputerError("mss did not report a primary monitor")
        if monitor_index is None:
            return 1, dict(monitors[1])
        try:
            index = int(monitor_index)
        except (TypeError, ValueError) as exc:
            raise ComputerError(
                f"monitor index must be an integer, got {monitor_index!r}"
            ) from exc
        if index < 1 or index >= len(monitors):
            raise ComputerError(
                f"monitor index {index} out of range (valid 1..{len(monitors) - 1})"
            )
        return index, dict(monitors[index])

    # ---- capture backends ---------------------------------------------
    def _capture_with_rust(self, region, monitor_index: int | None = None):
        """Capture through the in-process Rust screenshot engine (PyO3 .pyd).

        ``monitor_index`` follows the public 1-based ``get_screenshot``
        convention; ``None`` selects the primary monitor.  ``region`` is in
        the selected monitor's input coordinate space and is converted to the
        engine's monitor-local physical-pixel rectangle.
        """
        from vision_computer.computer.vc_screenshot_capture import (
            RustBackendUnavailable, RustCaptureError, get_backend,
        )

        try:
            backend = get_backend()
            rust_monitors = backend.monitors()
        except RustBackendUnavailable as exc:
            raise ComputerError(
                f"Rust screenshot backend is unavailable: {exc}",
                details={"backend": "rust", "kind": "unavailable"}) from exc
        except RustCaptureError as exc:
            raise ComputerError(
                f"Rust screenshot backend failed: {exc}",
                details={"backend": "rust", "code": exc.code}) from exc

        if not rust_monitors:
            raise ComputerError("Rust screenshot backend reported no monitors")

        if monitor_index is None:
            monitor = next(
                (item for item in rust_monitors if item.is_primary),
                rust_monitors[0])
        else:
            try:
                position = int(monitor_index)
            except (TypeError, ValueError) as exc:
                raise ComputerError(
                    f"monitor index must be an integer, got {monitor_index!r}"
                ) from exc
            if position < 1 or position > len(rust_monitors):
                raise ComputerError(
                    f"monitor index {position} out of range "
                    f"(valid 1..{len(rust_monitors)})")
            monitor = rust_monitors[position - 1]

        input_w, input_h = self._monitor_input_size_from(monitor)
        if input_w <= 0 or input_h <= 0:
            input_w, input_h = int(monitor.width), int(monitor.height)
        scale_x = float(monitor.width) / float(input_w)
        scale_y = float(monitor.height) / float(input_h)
        input_left = int(round(int(monitor.origin_x) / scale_x))
        input_top = int(round(int(monitor.origin_y) / scale_y))

        physical_region = None
        if region is not None:
            x0, y0, x1, y1 = self._clamp_region(region, input_w, input_h)
            physical_region = (
                int(round(x0 * scale_x)),
                int(round(y0 * scale_y)),
                max(1, int(round((x1 - x0) * scale_x))),
                max(1, int(round((y1 - y0) * scale_y))),
            )
            origin = (input_left + x0, input_top + y0)
            screen_size = (x1 - x0, y1 - y0)
        else:
            origin = (float(input_left), float(input_top))
            screen_size = (float(input_w), float(input_h))

        try:
            frame = backend.capture(int(monitor.index), physical_region)
        except RustCaptureError as exc:
            raise ComputerError(
                f"Rust screenshot capture failed: {exc}",
                details={
                    "backend": "rust",
                    "engine_backend": backend.backend_name,
                    "monitor": int(monitor_index) if monitor_index is not None else None,
                    "region": list(region) if region is not None else None,
                    "code": exc.code,
                }) from exc

        image = self._rust_frame_to_image(frame)
        return image, {
            "capture_backend": f"rust-{backend.backend_name or 'engine'}",
            "raw_size": (int(frame.width), int(frame.height)),
            "screen_size": screen_size,
            "origin": origin,
            "dpi_scale": float((scale_x + scale_y) / 2.0),
            "scale_xy": (float(scale_x), float(scale_y)),
            "monitor": {
                "index": int(monitor.index) + 1,
                "left": int(monitor.origin_x),
                "top": int(monitor.origin_y),
                "width": int(monitor.width),
                "height": int(monitor.height),
            },
            "monitor_count": len(rust_monitors),
            "rotation": 0,
            "frame_id": int(frame.frame_id),
            "timestamp_ns": int(frame.timestamp_ns),
            "pixel_format": int(frame.pixel_format),
        }

    @staticmethod
    def _rust_frame_to_image(frame) -> "Image.Image":
        """Convert a Rust ``Frame`` (BGRA/RGBA/BGR/RGB) to a PIL RGB image."""
        raw_modes = {0: "BGRX", 1: "RGBX", 2: "BGR", 3: "RGB"}
        raw_mode = raw_modes.get(int(frame.pixel_format))
        if raw_mode is None:
            raise ComputerError(
                "Rust screenshot engine returned an unsupported pixel format "
                f"(code {frame.pixel_format}); expected 8-bit BGRA/RGBA/BGR/RGB")
        try:
            return Image.frombuffer(
                "RGB", (int(frame.width), int(frame.height)), frame.data,
                "raw", raw_mode, int(frame.stride), 1)
        except Exception as exc:  # noqa: BLE001 - surface a structured error
            raise ComputerError(
                f"could not decode the Rust screenshot frame: {exc}"
            ) from exc

    def _capture_with_mss(self, region, monitor_index: int | None = None):
        """Capture a monitor (or a clipped region of it) through Python mss.

        This is the macOS/Linux capture path; Windows capture is served only
        by the in-process Rust engine.  ``monitor_index`` is 1-based into
        ``mss.monitors``; ``None`` means the primary monitor.  ``region`` is
        relative to the selected monitor's input coordinate space.
        """
        with new_mss_session() as sct:
            monitors = list(getattr(sct, "monitors", []) or [])
            index, monitor = self._select_monitor(monitors, monitor_index)
            phys_w = int(monitor.get("width", 0))
            phys_h = int(monitor.get("height", 0))
            if phys_w <= 0 or phys_h <= 0:
                raise ComputerError(f"invalid monitor geometry: {monitor!r}")
            input_w, input_h = self._monitor_input_size(monitor, index)
            if input_w <= 0 or input_h <= 0:
                input_w, input_h = phys_w, phys_h
            scale_x = phys_w / float(input_w)
            scale_y = phys_h / float(input_h)
            input_left = int(round(int(monitor.get("left", 0)) / scale_x))
            input_top = int(round(int(monitor.get("top", 0)) / scale_y))

            if region is not None:
                x0, y0, x1, y1 = self._clamp_region(region, input_w, input_h)
                box = {
                    "left": int(round(int(monitor.get("left", 0)) + x0 * scale_x)),
                    "top": int(round(int(monitor.get("top", 0)) + y0 * scale_y)),
                    "width": max(1, int(round((x1 - x0) * scale_x))),
                    "height": max(1, int(round((y1 - y0) * scale_y))),
                }
                origin = (input_left + x0, input_top + y0)
                screen_size = (x1 - x0, y1 - y0)
            else:
                box = {
                    "left": int(monitor.get("left", 0)),
                    "top": int(monitor.get("top", 0)),
                    "width": phys_w,
                    "height": phys_h,
                }
                origin = (float(input_left), float(input_top))
                screen_size = (float(input_w), float(input_h))

            raw = sct.grab(box)
            image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            return image, {
                "capture_backend": "mss",
                "raw_size": (int(raw.size[0]), int(raw.size[1])),
                "screen_size": screen_size,
                "origin": origin,
                "dpi_scale": float((scale_x + scale_y) / 2.0),
                "scale_xy": (float(scale_x), float(scale_y)),
                "monitor": {
                    "index": index,
                    "left": int(monitor.get("left", 0)),
                    "top": int(monitor.get("top", 0)),
                    "width": phys_w,
                    "height": phys_h,
                },
                "monitor_count": max(0, len(monitors) - 1),
                "rotation": 0,
            }

    def _capture_with_imagegrab(self, region, monitor_index: int | None = None):
        """Disabled: Windows screen capture is provided only by Rust."""
        raise NotImplementedError(
            "the PIL.ImageGrab capture backend is disabled; screen capture is "
            "provided only by the in-process Rust engine (rust_capture.py)")

    def _capture_with_dxgi(self, region, monitor_index: int | None = None):
        """Disabled: Windows screen capture is provided only by Rust."""
        raise NotImplementedError(
            "the Python DXGI capture backend is disabled; screen capture is "
            "provided only by the in-process Rust engine (rust_capture.py)")

    def _capture_with_dxcam(self, region, monitor_index: int | None = None):
        """Disabled: Windows screen capture is provided only by Rust."""
        raise NotImplementedError(
            "the dxcam capture backend is disabled; screen capture is provided "
            "only by the in-process Rust engine (rust_capture.py)")

    def _capture_primary(self, region, monitor: int | None = None):
        """Capture through the platform's screenshot backend.

        Windows uses only the in-process Rust engine: if it fails, the error
        is returned to the caller and no Python fallback is attempted.
        macOS/Linux have no Rust engine and use the Python mss backend.
        """
        if IS_WIN:
            return self._capture_with_rust(region, monitor)
        return self._capture_with_mss(region, monitor)

    # ---- action helpers ------------------------------------------------
    def _action(self, name: str, *, timeout: float | None = None,
                cancel_token: Any = None, **arguments: Any) -> ActionResult:
        """Build and execute one ComputerInterface action."""
        return self._execute(Action(name=name, arguments=arguments,
                                    timeout=timeout, cancel_token=cancel_token))

    def _dry_run(self) -> bool:
        return bool(getattr(self.executor, "dry_run", False))

    def _resolve_point(self, x: float, y: float) -> tuple[int, int]:
        if self._coord_mapper is None:
            # Coordinates are defined against the latest screenshot.  Taking
            # one on demand preserves the legacy executor behaviour.
            self.get_screenshot()
        return self._ensure_coordinate_mapping().screenshot_to_screen_int(
            float(x), float(y))

    @staticmethod
    def _validate_button(button: str, count: int) -> tuple[str, int]:
        button = str(button or "left").strip().lower()
        if button not in ("left", "right", "middle"):
            raise ValueError(f"unsupported mouse button: {button!r}")
        try:
            count = int(count)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"click count must be an integer, got {count!r}") from exc
        if count not in (1, 2, 3):
            raise ValueError(f"unsupported click count: {count} (expected 1, 2 or 3)")
        if button != "left" and count != 1:
            raise ValueError("right/middle buttons only support count=1")
        return button, count

    @contextmanager
    def _held_keys(self, hold_keys: str | None):
        pressed: list[str] = []
        keys = normalize_combo(hold_keys) if hold_keys else []
        try:
            for key in keys:
                pyautogui.keyDown(key)
                pressed.append(key)
            yield keys
        finally:
            for key in reversed(pressed):
                try:
                    pyautogui.keyUp(key)
                except Exception:  # noqa: BLE001 - never leave a key stuck
                    pass

    def _move_pointer(self, x, y) -> tuple[int, int]:
        sx, sy = self._resolve_point(x, y)
        self._check_cancelled("move")
        duration = float(getattr(self.executor, "move_duration", 0.12) or 0.0)
        if duration > 0:
            pyautogui.moveTo(sx, sy, duration=duration)
        else:
            pyautogui.moveTo(sx, sy)
        return sx, sy

    def _click_impl(self, x, y, *, button="left", count=1, hold_keys=None) -> str:
        button, count = self._validate_button(button, count)
        if self._dry_run():
            return f"OK (dry run: {button} click x{count})"
        sx, sy = self._resolve_point(x, y)
        self._check_cancelled("click")
        duration = float(getattr(self.executor, "move_duration", 0.12) or 0.0)
        if duration > 0:
            pyautogui.moveTo(sx, sy, duration=duration)
        else:
            pyautogui.moveTo(sx, sy)
        self._check_cancelled("click")
        with self._held_keys(hold_keys):
            if count == 1:
                pyautogui.click(button=button)
            else:
                pyautogui.click(button=button, clicks=count, interval=0.08)
        return f"{button}_click x{count} at ({sx}, {sy}) done."

    def _double_click_impl(self, x, y, *, button="left", hold_keys=None) -> str:
        if str(button or "left").strip().lower() != "left":
            raise ValueError("double_click supports the left button only")
        return self._click_impl(x, y, button="left", count=2, hold_keys=hold_keys)

    def _move_impl(self, x, y) -> str:
        if self._dry_run():
            return "OK (dry run: move)"
        sx, sy = self._move_pointer(x, y)
        return f"move to ({sx}, {sy}) done."

    def _drag_impl(self, start, end, *, button="left", hold_keys=None) -> str:
        button, _ = self._validate_button(button, 1)
        if self._dry_run():
            return f"OK (dry run: drag {button})"
        sx0, sy0 = self._resolve_point(start[0], start[1])
        sx1, sy1 = self._resolve_point(end[0], end[1])
        self._check_cancelled("drag")
        duration = float(getattr(self.executor, "move_duration", 0.12) or 0.0)
        if duration > 0:
            pyautogui.moveTo(sx0, sy0, duration=duration)
        else:
            pyautogui.moveTo(sx0, sy0)
        with self._held_keys(hold_keys):
            self._check_cancelled("drag")
            pyautogui.mouseDown(button=button)
            try:
                drag_duration = float(getattr(self.executor, "drag_duration", 0.5) or 0.0)
                if drag_duration > 0:
                    pyautogui.moveTo(sx1, sy1, duration=drag_duration)
                else:
                    pyautogui.moveTo(sx1, sy1)
            finally:
                pyautogui.mouseUp(button=button)
        self._check_cancelled("drag")
        return f"drag {button} ({sx0}, {sy0}) -> ({sx1}, {sy1}) done."

    def _write_ascii(self, text: str, interval: float) -> None:
        chunk: list[str] = []

        def flush() -> None:
            if chunk:
                pyautogui.write("".join(chunk), interval=interval)
                chunk.clear()

        for char in text:
            self._check_cancelled("type_text")
            if char == "\n":
                flush()
                pyautogui.press("enter")
            elif char == "\t":
                flush()
                pyautogui.press("tab")
            elif char == "\r":
                continue
            else:
                chunk.append(char)
        flush()

    def _paste_text(self, text: str) -> None:
        """Non-ASCII text is put on the clipboard and pasted with the hotkey."""
        try:
            previous = pyperclip.paste()
        except Exception:  # noqa: BLE001 - clipboard may hold non-text data
            previous = None
        pyperclip.copy(text)
        try:
            self._check_cancelled("type_text")
            time.sleep(0.05)  # let the clipboard owner settle
            pyautogui.hotkey(self._paste_hotkey, "v")
            time.sleep(0.15)
        finally:
            if previous is not None:
                try:
                    pyperclip.copy(previous)
                except Exception:  # noqa: BLE001 - best effort restore
                    pass

    def _type_text_impl(self, text: str) -> str:
        text = "" if text is None else str(text)
        if self._dry_run():
            return f"OK (dry run: type {len(text)} chars)"
        if not text:
            return "OK (no text)"
        self._check_cancelled("type_text")
        interval = float(getattr(self.executor, "type_interval", 0.01) or 0.0)
        if text.isascii():
            self._write_ascii(text, interval)
        else:
            self._paste_text(text)
        return f"typed {len(text)} characters."

    def _press_key_impl(self, keys: str, repeat: int = 1) -> str:
        combo = normalize_combo(keys)
        try:
            repeat = int(repeat)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"repeat must be an integer, got {repeat!r}") from exc
        repeat = max(1, min(100, repeat))
        if self._dry_run():
            return f"OK (dry run: press {keys} x{repeat})"
        for index in range(repeat):
            self._check_cancelled("press_key")
            if len(combo) == 1:
                pyautogui.press(combo[0])
            else:
                pyautogui.hotkey(*combo)
            if index + 1 < repeat:
                time.sleep(0.05)
        return f"pressed {keys} x{repeat}."

    def _scroll_impl(self, direction: str, amount: int = 3, *,
                     x: float | None = None, y: float | None = None,
                     hold_keys: str | None = None) -> str:
        direction = str(direction or "").strip().lower()
        if direction not in ("up", "down", "left", "right"):
            raise ValueError(f"unknown scroll direction: {direction!r}")
        try:
            amount = max(1, int(amount))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"scroll amount must be an integer, got {amount!r}") from exc
        if self._dry_run():
            return f"OK (dry run: scroll {direction} x{amount})"
        if x is not None and y is not None:
            self._move_pointer(x, y)
        unit = max(1, int(getattr(self.executor, "scroll_unit", 1) or 1))
        clicks = amount * unit
        self._check_cancelled("scroll")
        with self._held_keys(hold_keys):
            if direction == "up":
                pyautogui.scroll(clicks)
            elif direction == "down":
                pyautogui.scroll(-clicks)
            elif direction == "left":
                pyautogui.hscroll(-clicks)
            else:
                pyautogui.hscroll(clicks)
        return f"scrolled {direction} x{amount}."

    # ---- action dispatch -----------------------------------------------
    def _perform(self, action: Action) -> Any:
        name = action.name
        a = action.arguments
        self._check_cancelled(name)
        if name == "click":
            return self._click_impl(
                a["x"], a["y"],
                button=a.get("button", "left"),
                count=a.get("count", 1),
                hold_keys=a.get("hold_keys"),
            )
        if name == "double_click":
            return self._double_click_impl(
                a["x"], a["y"],
                button=a.get("button", "left"),
                hold_keys=a.get("hold_keys"),
            )
        if name == "move":
            return self._move_impl(a["x"], a["y"])
        if name == "drag":
            start = tuple(a["start"])
            end = tuple(a["end"])
            if len(start) != 2 or len(end) != 2:
                raise ValueError("drag start/end must be (x, y) pairs")
            return self._drag_impl(
                start, end,
                button=a.get("button", "left"),
                hold_keys=a.get("hold_keys"),
            )
        if name == "type_text":
            return self._type_text_impl(a.get("text", ""))
        if name == "press_key":
            return self._press_key_impl(a.get("keys", ""), a.get("repeat", 1))
        if name == "scroll":
            return self._scroll_impl(
                a.get("direction", ""),
                a.get("amount", 3),
                x=a.get("x"),
                y=a.get("y"),
                hold_keys=a.get("hold_keys"),
            )
        raise ValueError(f"unsupported action: {name}")


# Legacy aliases used by computer_core.py and external scripts.
Screen = PyAutoGUIScreen
Executor = PyAutoGUIExecutor


def __getattr__(name: str):
    """Lazy compatibility re-export.

    ``WindowsComputer`` is defined in :mod:`vision_computer.computer.windows`;
    importing it lazily here keeps ``desktop`` importable on every platform
    (``windows`` imports ``desktop``) while preserving the convenience import
    ``from vision_computer.computer.desktop import WindowsComputer``.
    """
    if name == "WindowsComputer":
        from vision_computer.computer.windows import WindowsComputer

        return WindowsComputer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "IS_MAC", "IS_WIN", "READ_ONLY", "SCROLL_UNIT", "SUPER", "KEY_ALIASES",
    "normalize_combo", "configure_pyautogui",
    "mss", "pyautogui", "pyperclip", "Image",
    "PyAutoGUIScreen", "PyAutoGUIExecutor", "Screen", "Executor",
    "DesktopComputer", "WindowsComputer",
]



