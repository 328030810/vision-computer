#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""In-process Rust screenshot component for Vision Computer.

This module is the VC-side adapter over the Phase 2 PyO3 extension
``vc_screenshot`` (``vc_screenshot/_native.pyd``, abi3-py312).  It is the only
screenshot path; the legacy ctypes DLL binding was removed:

* one :class:`vc_screenshot.Engine` per VC process;
* one resident desktop :class:`vc_screenshot.CaptureSession` (primary monitor)
  reused for every screenshot, zoom, template match and rule-engine poll;
* one resident window session for explicit window-surface captures;
* the post-action flow required by the v1.3 plan:

  ``notify_action_completed(unique action_id)``
  ``-> wait_action_frame(action_id)``
  ``-> ActionFrame`` carrying ``action_id``, ``frame_id``, baseline id,
  capture/receive timestamps and a frame that Rust proved was captured after
  the action completion barrier.

No Python capture backend is used and no fallback exists: if the extension is
missing or the engine rejects a capture, :class:`RustBackendUnavailable` /
:class:`RustCaptureError` is raised and the caller reports a structured error.

The :mod:`vision_computer.computer.rust_capture` module now holds only the
shared ``Frame``/``Monitor`` types and error classes used here.
"""
from __future__ import annotations

import atexit
import itertools
import sys
import threading
from dataclasses import dataclass
from typing import Any

from PIL import Image

from vision_computer.computer.rust_capture import (
    Frame,
    Monitor,
    RustBackendUnavailable,
    RustCaptureError,
)

# ---------------------------------------------------------------------------
# Extension import (early, before VC creates any window)
# ---------------------------------------------------------------------------

_VC_IMPORT_ERROR: BaseException | None = None
try:
    import vc_screenshot as _vc  # noqa: F401  (import claims Per-Monitor-V2)
except BaseException as _exc:  # noqa: BLE001 - surfaced on first use
    _vc = None  # type: ignore[assignment]
    _VC_IMPORT_ERROR = _exc

BACKEND_NAME = "vc-screenshot"

# vc_screenshot.Frame.pixel_format is a stable string; the rest of VC (and
# rust_capture.Frame) uses the numeric codes 0..3.
_PIXEL_FORMAT_CODES = {"bgra8": 0, "rgba8": 1, "bgr8": 2, "rgb8": 3, "r16g16b16a16_float": 4}
_PIXEL_FORMAT_NAMES = {code: name for name, code in _PIXEL_FORMAT_CODES.items()}
_CAPTURE_SOURCE_CODES = {
    "monitor_output": 0,
    "desktop_region": 1,
    "window_surface": 2,
    "virtual_desktop_composite": 3,
}

# Default session options. 30 fps mirrors the Phase 2 contract; the mailbox is
# bounded inside the engine and the feedback timeout never fabricates a frame.
DEFAULT_CAPTURE_OPTIONS: dict[str, Any] = {
    "target_fps": 30,
    "frame_wait_ms": 5,
    "mailbox_max_frames": 3,
    "feedback_timeout_ms": 2000,
    "first_frame_timeout_ms": 3000,
    "freshness": "post_action_capture",
}


def vc_screenshot_available() -> bool:
    """True when the ``vc_screenshot`` extension can be imported."""
    return _vc is not None


def vc_screenshot_import_error() -> BaseException | None:
    """The exception raised while importing ``vc_screenshot``, if any."""
    return _VC_IMPORT_ERROR


MIN_WINDOWS_PYTHON = (3, 12)


def _check_windows_python(platform: str | None = None, version_info=None) -> None:
    """Raise a plain error on Windows when Python is older than 3.12.

    The vc_screenshot extension is built for abi3-py312, so it cannot be
    installed or imported by older interpreters. Other platforms and
    Python >= 3.12 are unaffected.
    """
    platform = sys.platform if platform is None else platform
    version_info = sys.version_info if version_info is None else version_info
    if platform.startswith("win") and tuple(version_info[:2]) < MIN_WINDOWS_PYTHON:
        running = ".".join(str(part) for part in tuple(version_info)[:3])
        raise RustBackendUnavailable(
            "Windows screen capture requires Python 3.12 or newer; "
            f"this interpreter is Python {running}. "
            "Install Python 3.12+ and reinstall with: "
            "pip install vision-computer --find-links dist"
        )


def _require_vc():
    _check_windows_python()
    if _vc is None:
        raise RustBackendUnavailable(
            "the vc_screenshot PyO3 extension is not importable: "
            f"{type(_VC_IMPORT_ERROR).__name__}: {_VC_IMPORT_ERROR}. "
            "Install the Phase 2 wheel (vc_screenshot-0.1.0-cp312-abi3-win_amd64.whl) "
            "into the Python 3.12 environment used by VC. From a source checkout, "
            "run build_windows.ps1 and then "
            "pip install vision-computer --find-links dist."
        )
    return _vc


# ---------------------------------------------------------------------------
# Frame conversion
# ---------------------------------------------------------------------------

def frame_from_native(native_frame: Any) -> Frame:
    """Convert a ``vc_screenshot.Frame`` into the VC-compatible Frame record."""
    format_name = str(native_frame.pixel_format)
    code = _PIXEL_FORMAT_CODES.get(format_name)
    if code is None:
        raise RustCaptureError(
            f"the Rust screenshot engine returned an unsupported pixel format "
            f"{format_name!r}; expected one of {sorted(_PIXEL_FORMAT_CODES)}",
            code=3,
            backend=BACKEND_NAME,
        )
    source = _CAPTURE_SOURCE_CODES.get(str(native_frame.capture_source), 255)
    data = native_frame.to_bytes()
    return Frame(
        width=int(native_frame.width),
        height=int(native_frame.height),
        stride=int(native_frame.stride),
        pixel_format=code,
        origin_x=int(native_frame.origin_x),
        origin_y=int(native_frame.origin_y),
        frame_id=int(native_frame.frame_id),
        timestamp_ns=int(native_frame.timestamp_ns),
        capture_source=source,
        data=data,
    )


def frame_to_image(frame: Frame) -> Image.Image:
    """Decode a VC-compatible Frame (BGRA/RGBA/BGR/RGB) into a PIL RGB image."""
    raw_modes = {0: "BGRX", 1: "RGBX", 2: "BGR", 3: "RGB"}
    raw_mode = raw_modes.get(int(frame.pixel_format))
    if raw_mode is None:
        raise RustCaptureError(
            "the Rust screenshot engine returned an unsupported pixel format "
            f"(code {frame.pixel_format}); expected 8-bit BGRA/RGBA/BGR/RGB",
            code=3,
            backend=BACKEND_NAME,
        )
    try:
        return Image.frombuffer(
            "RGB", (int(frame.width), int(frame.height)), frame.data,
            "raw", raw_mode, int(frame.stride), 1)
    except Exception as exc:  # noqa: BLE001 - surface a structured error
        raise RustCaptureError(
            f"could not decode the Rust screenshot frame: {exc}",
            code=1,
            backend=BACKEND_NAME,
        ) from exc


def crop_frame(frame: Frame, region: tuple[int, int, int, int]) -> Frame:
    """Crop a VC-compatible Frame to a monitor-local physical rectangle."""
    x, y, width, height = (int(value) for value in region)
    if width <= 0 or height <= 0:
        raise RustCaptureError(
            f"capture region must have a non-zero size, got {width}x{height}",
            code=3,
            backend=BACKEND_NAME,
        )
    if x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
        raise RustCaptureError(
            f"capture region ({x},{y} {width}x{height}) lies outside the "
            f"{frame.width}x{frame.height} Rust frame",
            code=3,
            backend=BACKEND_NAME,
        )
    if int(frame.pixel_format) in (0, 1):
        bpp = 4
    elif int(frame.pixel_format) in (2, 3):
        bpp = 3
    else:
        raise RustCaptureError(
            f"cannot crop pixel format {frame.pixel_format}",
            code=3,
            backend=BACKEND_NAME,
        )
    stride = int(frame.stride)
    data = frame.data
    rows = [
        data[(y + row) * stride + x * bpp: (y + row) * stride + (x + width) * bpp]
        for row in range(height)
    ]
    return Frame(
        width=width,
        height=height,
        stride=width * bpp,
        pixel_format=int(frame.pixel_format),
        origin_x=int(frame.origin_x) + x,
        origin_y=int(frame.origin_y) + y,
        frame_id=int(frame.frame_id),
        timestamp_ns=int(frame.timestamp_ns),
        capture_source=1,  # desktop_region
        data=b"".join(rows),
    )


# ---------------------------------------------------------------------------
# Result records
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PostActionFrame:
    """A verified post-action frame plus its action/frame correlation data."""

    action_id: int
    action_type: str
    frame_id: int
    baseline_frame_id: int | None
    frame_captured_at_ns: int
    frame_received_at_ns: int
    latency_ms: float
    wait_duration_ms: float
    capture_source: str | None
    window_id: int | None
    region: tuple[int, int, int, int]
    frame: Frame
    image: Image.Image

    def correlation(self) -> dict[str, Any]:
        """The action/frame correlation fields VC returns to the Agent."""
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "frame_id": self.frame_id,
            "baseline_frame_id": self.baseline_frame_id,
            "frame_captured_at_ns": self.frame_captured_at_ns,
            "frame_received_at_ns": self.frame_received_at_ns,
            "latency_ms": round(self.latency_ms, 3),
            "wait_duration_ms": round(self.wait_duration_ms, 3),
            "capture_source": self.capture_source,
            "window_id": self.window_id,
            "region": list(self.region),
        }


@dataclass(frozen=True)
class WindowCapture:
    """A window-surface screenshot returned by the Rust engine."""

    hwnd: int
    mode: str
    frame: Frame
    image: Image.Image
    window_id: int | None
    capture_source: str

    def metadata(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "mode": self.mode,
            "frame_id": self.frame.frame_id,
            "width": self.frame.width,
            "height": self.frame.height,
            "origin": [self.frame.origin_x, self.frame.origin_y],
            "window_id": self.window_id,
            "capture_source": self.capture_source,
        }


# ---------------------------------------------------------------------------
# Backend
# ---------------------------------------------------------------------------

class VcScreenshotBackend:
    """One in-process Rust capture backend, shared by the whole VC process.

    The backend exposes exactly the duck-typed surface that
    :mod:`vision_computer.computer.desktop` used from the old ctypes module
    (``monitors()``, ``primary_monitor()``, ``capture(monitor, region)``,
    ``backend_name``) plus the post-action and window-capture APIs.

    Session creation and stop are serialized; frame reads use the engine's
    bounded, thread-safe mailbox and may run concurrently.  Every blocking
    wait releases the GIL inside the native extension.
    """

    def __init__(self, options: dict[str, Any] | None = None, *,
                 engine_options: dict[str, Any] | None = None):
        self._vc = _require_vc()
        self._options = dict(DEFAULT_CAPTURE_OPTIONS)
        if options:
            self._options.update(options)
        self._engine_options = dict(engine_options or {})
        self._lock = threading.RLock()
        self._engine = None
        self._desktop = None
        self._window = None
        self._window_key: tuple[int, str] | None = None
        self._monitors: list[Monitor] | None = None
        self._action_ids = itertools.count(1)
        self._closed = False

    # ---- lifecycle -----------------------------------------------------
    @property
    def backend_name(self) -> str:
        return BACKEND_NAME

    def _ensure_engine(self):
        if self._closed:
            raise RustBackendUnavailable("the VC screenshot backend is closed")
        if self._engine is None:
            try:
                self._engine = self._vc.create_engine(self._engine_options or None)
            except Exception as exc:  # noqa: BLE001 - structured backend error
                raise RustBackendUnavailable(
                    f"could not create the vc_screenshot engine: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
        return self._engine

    def _ensure_desktop(self):
        with self._lock:
            if self._closed:
                raise RustBackendUnavailable("the VC screenshot backend is closed")
            if self._desktop is not None:
                return self._desktop
            engine = self._ensure_engine()
            try:
                self._desktop = engine.start_desktop_capture(dict(self._options))
            except Exception as exc:  # noqa: BLE001 - structured backend error
                raise RustCaptureError(
                    f"Rust screenshot desktop capture is unavailable: {exc}",
                    code=1,
                    backend=BACKEND_NAME,
                ) from exc
            return self._desktop

    def _drop_desktop(self, session) -> None:
        with self._lock:
            if self._desktop is session:
                self._desktop = None
        try:
            session.stop()
        except Exception:  # noqa: BLE001 - teardown is best effort
            pass

    def _latest_native(self, session):
        try:
            native = session.get_latest_frame()
        except Exception as exc:  # noqa: BLE001 - structured backend error
            self._drop_desktop(session)
            raise self._map_error(exc, "Rust screenshot capture failed") from exc
        if native is None:
            self._drop_desktop(session)
            raise RustCaptureError(
                "Rust screenshot capture failed: no frame was published by the "
                "capture session",
                code=5,
                backend=BACKEND_NAME,
            )
        return native

    def _map_error(self, exc: BaseException, operation: str) -> RustCaptureError:
        vc = self._vc
        if isinstance(exc, getattr(vc, "FrameTimeoutError", ())):
            code = 5
        elif isinstance(exc, getattr(vc, "WindowError", ())):
            code = 8
        elif isinstance(exc, getattr(vc, "CaptureError", ())):
            code = 1
        else:
            code = 1
        return RustCaptureError(
            f"{operation}: {type(exc).__name__}: {exc}",
            code=code,
            backend=BACKEND_NAME,
        )

    def close(self) -> None:
        """Stop every session and close the engine. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            desktop, self._desktop = self._desktop, None
            window, self._window = self._window, None
            self._window_key = None
            engine, self._engine = self._engine, None
            self._monitors = None
        for session in (window, desktop):
            if session is not None:
                try:
                    session.stop()
                except Exception:  # noqa: BLE001 - teardown is best effort
                    pass
        if engine is not None:
            try:
                engine.close()
            except Exception:  # noqa: BLE001 - teardown is best effort
                pass

    shutdown = close

    # ---- desktop/monitor queries --------------------------------------
    def monitors(self) -> list[Monitor]:
        """Enumerate the monitor served by the resident desktop session.

        The Phase 2 extension starts a desktop session for one monitor
        (primary by default) and does not expose monitor enumeration, so VC
        reports that monitor.  Native Win32 enumeration remains available in
        ``WindowsComputer.list_monitors`` for the full topology.
        """
        with self._lock:
            if self._monitors is not None:
                return list(self._monitors)
        session = self._ensure_desktop()
        native = self._latest_native(session)
        monitor = Monitor(
            index=0,
            id=int(native.monitor_id),
            origin_x=int(native.origin_x),
            origin_y=int(native.origin_y),
            width=int(native.width),
            height=int(native.height),
            dpi_x=96,
            dpi_y=96,
            is_primary=True,
        )
        with self._lock:
            if self._monitors is None:
                self._monitors = [monitor]
            return list(self._monitors)

    def primary_monitor(self) -> Monitor:
        monitors = self.monitors()
        if not monitors:
            raise RustCaptureError(
                "the Rust screenshot engine reported no monitors",
                code=1,
                backend=BACKEND_NAME,
            )
        return monitors[0]

    def capture(self, monitor_index: int = 0,
                region: tuple[int, int, int, int] | None = None) -> Frame:
        """Capture the primary monitor, or a monitor-local physical region.

        ``region`` is ``(x, y, width, height)`` relative to the monitor's
        top-left corner in physical pixels.  The returned Frame carries the
        same numeric pixel-format/source codes as the old ctypes binding so
        ``DesktopComputer._rust_frame_to_image`` keeps working unchanged.
        """
        try:
            index = int(monitor_index)
        except (TypeError, ValueError) as exc:
            raise RustCaptureError(
                f"monitor index must be an integer, got {monitor_index!r}",
                code=3,
                backend=BACKEND_NAME,
            ) from exc
        if index != 0:
            raise RustCaptureError(
                f"monitor index {index} is out of range: the vc_screenshot "
                "desktop session serves the primary monitor only",
                code=3,
                backend=BACKEND_NAME,
            )
        session = self._ensure_desktop()
        frame = frame_from_native(self._latest_native(session))
        if region is not None:
            frame = crop_frame(frame, region)
        return frame

    def capture_image(self, monitor_index: int = 0,
                      region: tuple[int, int, int, int] | None = None) -> Image.Image:
        return frame_to_image(self.capture(monitor_index, region))

    # ---- window capture ------------------------------------------------
    def capture_window(self, hwnd: int, mode: str = "client_area",
                       timeout_ms: int | None = None) -> WindowCapture:
        """Capture one window through the Rust engine (window surface).

        ``mode`` is ``"client_area"`` or ``"full_window"``.  The frame's
        ``origin_x``/``origin_y`` are the captured rectangle's screen-space
        physical origin, so callers can map pixels back to screen input
        coordinates.  ``timeout_ms`` bounds the first-frame wait.
        """
        key = (int(hwnd), str(mode))
        with self._lock:
            if self._closed:
                raise RustBackendUnavailable("the VC screenshot backend is closed")
            if self._window is not None and self._window_key != key:
                old, self._window = self._window, None
                self._window_key = None
                try:
                    old.stop()
                except Exception:  # noqa: BLE001 - teardown is best effort
                    pass
            if self._window is None:
                engine = self._ensure_engine()
                options = dict(self._options)
                if timeout_ms is not None:
                    options["first_frame_timeout_ms"] = int(timeout_ms)
                try:
                    self._window = engine.start_window_capture(
                        int(hwnd), str(mode), options)
                    self._window_key = key
                except Exception as exc:  # noqa: BLE001 - structured backend error
                    raise self._map_error(
                        exc, f"Rust window capture failed (hwnd={int(hwnd)}, mode={mode})"
                    ) from exc
            session = self._window
        native = self._latest_native_window(session, key)
        frame = frame_from_native(native)
        return WindowCapture(
            hwnd=int(hwnd),
            mode=str(mode),
            frame=frame,
            image=frame_to_image(frame),
            window_id=(int(native.window_id) if native.window_id is not None else None),
            capture_source=str(native.capture_source),
        )

    def _latest_native_window(self, session, key: tuple[int, str]):
        try:
            native = session.get_latest_frame()
        except Exception as exc:  # noqa: BLE001 - structured backend error
            with self._lock:
                if self._window is session:
                    self._window = None
                    self._window_key = None
            try:
                session.stop()
            except Exception:  # noqa: BLE001
                pass
            raise self._map_error(
                exc,
                f"Rust window capture failed (hwnd={key[0]}, mode={key[1]})",
            ) from exc
        if native is None:
            raise RustCaptureError(
                f"Rust window capture failed: no frame was published for "
                f"hwnd={key[0]} (mode={key[1]})",
                code=5,
                backend=BACKEND_NAME,
            )
        return native

    # ---- post-action feedback -----------------------------------------
    def next_action_id(self) -> int:
        """Return a process-unique action id for the next VC action."""
        return int(next(self._action_ids))

    def notify_action_completed(self, action_id: int | None = None,
                                target_id: int | None = None) -> int:
        """Tell Rust that one VC action completed; returns the action id.

        The completion timestamp is stamped inside Rust at this call (Python
        never supplies wall-clock time).  The matching
        :meth:`wait_action_frame` must follow exactly once for the same id.
        """
        if action_id is None:
            action_id = self.next_action_id()
        action_id = int(action_id)
        session = self._ensure_desktop()
        try:
            session.notify_action_completed(action_id, target_id)
        except Exception as exc:  # noqa: BLE001 - structured backend error
            raise self._map_error(
                exc, f"could not notify action {action_id} completion") from exc
        return action_id

    def wait_action_frame(self, action_id: int,
                          timeout_ms: int | None = None) -> PostActionFrame:
        """Wait for the verified post-action frame for ``action_id``."""
        action_id = int(action_id)
        session = self._ensure_desktop()
        try:
            result = session.wait_action_frame(action_id, timeout_ms)
        except Exception as exc:  # noqa: BLE001 - structured backend error
            message = f"post-action frame for action {action_id} failed"
            if isinstance(exc, getattr(self._vc, "FrameTimeoutError", ())):
                message = f"post-action frame for action {action_id} timed out"
            raise self._map_error(exc, message) from exc
        frame = frame_from_native(result.frame)
        return PostActionFrame(
            action_id=int(result.action_id),
            action_type=str(result.action_type),
            frame_id=int(result.frame_id),
            baseline_frame_id=(
                int(result.baseline_frame_id)
                if result.baseline_frame_id is not None else None),
            frame_captured_at_ns=int(result.frame_captured_at_ns),
            frame_received_at_ns=int(result.frame_received_at_ns),
            latency_ms=float(result.latency_ms),
            wait_duration_ms=float(result.wait_duration_ms),
            capture_source=(
                str(result.capture_source)
                if result.capture_source is not None else None),
            window_id=(int(result.window_id) if result.window_id is not None else None),
            region=tuple(int(v) for v in result.region),
            frame=frame,
            image=frame_to_image(frame),
        )

    def capture_after_action(self, action_id: int | None = None,
                             timeout_ms: int | None = None) -> PostActionFrame:
        """Notify Rust of a completed action and return the new post-action frame.

        This is the single VC entry point for the v1.3 requirement: the
        returned frame is proved by the Rust engine to have been captured
        after the completion barrier (``frame_captured_at_ns`` >= barrier,
        newer ``frame_id``/mailbox sequence).  Unchanged pixels are allowed;
        a pre-action cached frame is rejected by the engine.
        """
        action_id = self.notify_action_completed(action_id)
        return self.wait_action_frame(action_id, timeout_ms)


# ---------------------------------------------------------------------------
# Process-wide singleton
# ---------------------------------------------------------------------------

_backend: VcScreenshotBackend | None = None
_backend_lock = threading.Lock()


def get_backend(*, options: dict[str, Any] | None = None,
                engine_options: dict[str, Any] | None = None,
                timeout: float | None = None,  # accepted for API compatibility
                dll_path: Any = None) -> VcScreenshotBackend:  # noqa: ARG001
    """Return the process-wide VC screenshot backend, creating it on first use."""
    del timeout, dll_path  # the PyO3 extension owns its own timeouts
    global _backend
    with _backend_lock:
        if _backend is None:
            _backend = VcScreenshotBackend(options, engine_options=engine_options)
        return _backend


def reset_backend() -> None:
    """Close and forget the process-wide backend (used by tests/teardown)."""
    global _backend
    with _backend_lock:
        backend = _backend
        _backend = None
    if backend is not None:
        try:
            backend.close()
        except Exception:  # noqa: BLE001 - teardown is best effort
            pass


def _shutdown_at_exit() -> None:
    try:
        reset_backend()
    except Exception:  # noqa: BLE001 - interpreter teardown
        pass


if sys.platform.startswith("win"):
    atexit.register(_shutdown_at_exit)


__all__ = [
    "BACKEND_NAME",
    "DEFAULT_CAPTURE_OPTIONS",
    "PostActionFrame",
    "VcScreenshotBackend",
    "WindowCapture",
    "crop_frame",
    "frame_from_native",
    "frame_to_image",
    "get_backend",
    "reset_backend",
    "vc_screenshot_available",
    "vc_screenshot_import_error",
]
