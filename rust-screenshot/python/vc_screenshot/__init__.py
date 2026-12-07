"""VC internal screenshot engine.

Thin Python adapter over the Rust capture engine. The native extension is
``vc_screenshot._native``; this module is the only supported public surface.

Lifecycle
---------
Create one :class:`Engine` per VC process (or per capture session group),
start a desktop or window session, keep it running, and call
:meth:`CaptureSession.stop` / :meth:`Engine.close` when done. The Rust
backend (WGC / DXGI / GDI) stays resident for the whole session; screenshots
are read from its bounded latest-frame mailbox and do not recreate the native
capture session.

The post-action flow is::

    session.notify_action_completed(action_id, target_id=None)
    result = session.wait_action_frame(action_id, timeout_ms=2000)
    result.frame.to_bytes()

``notify_action_completed`` is stamped with Rust's monotonic clock at call
time. The returned frame is proved to have been captured after that instant;
unchanged pixels are acceptable, but a pre-action cached frame is never
returned. A timeout raises :class:`FrameTimeoutError`.

All blocking waits release the Python GIL, so other Python threads keep
running while a frame or action feedback is awaited.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from . import _native

__all__ = [
    "ActionFrame",
    "CaptureError",
    "CaptureSession",
    "Engine",
    "Frame",
    "FrameTimeoutError",
    "Rect",
    "ScreenshotError",
    "WindowError",
    "WindowInfo",
    "create_engine",
]

__version__ = "0.1.0"

# Native exception classes. They are defined in Rust and raised directly by
# the extension, so callers can catch them without any translation layer.
ScreenshotError = _native.ScreenshotError
CaptureError = _native.CaptureError
WindowError = _native.WindowError
FrameTimeoutError = _native.FrameTimeoutError


@dataclass(frozen=True, slots=True)
class Rect:
    """A rectangle in virtual-desktop physical pixels."""

    x: int
    y: int
    width: int
    height: int

    def __iter__(self):
        yield self.x
        yield self.y
        yield self.width
        yield self.height


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Metadata for one top-level window.

    ``id`` is the opaque, never-reused window id used for action targets.
    ``hwnd`` is the native handle accepted by
    :meth:`Engine.start_window_capture`.
    """

    id: int
    hwnd: int
    process_id: int
    process_creation_time: int
    class_name: str
    title: str
    bounds: Rect
    client_bounds: Rect
    is_visible: bool
    is_minimized: bool
    monitor_id: Optional[int]


class Frame:
    """An immutable captured frame with owned pixel data inside Rust."""

    __slots__ = ("_native_frame",)

    def __init__(self, native_frame: Any) -> None:
        self._native_frame = native_frame

    @property
    def frame_id(self) -> int:
        """Backend frame id, monotonically increasing within a session."""
        return self._native_frame.frame_id

    @property
    def width(self) -> int:
        return self._native_frame.width

    @property
    def height(self) -> int:
        return self._native_frame.height

    @property
    def stride(self) -> int:
        """Bytes per row, including padding."""
        return self._native_frame.stride

    @property
    def row_bytes(self) -> int:
        """Bytes per row without padding (``width * bytes_per_pixel``)."""
        return self._native_frame.row_bytes

    @property
    def nbytes(self) -> int:
        """Size of the full buffer, including stride padding."""
        return self._native_frame.nbytes

    @property
    def pixel_format(self) -> str:
        """Pixel layout name, for example ``"bgra8"``."""
        return self._native_frame.pixel_format

    @property
    def timestamp_ns(self) -> int:
        """Backend monotonic capture timestamp in nanoseconds."""
        return self._native_frame.timestamp_ns

    @property
    def monitor_id(self) -> int:
        return self._native_frame.monitor_id

    @property
    def origin_x(self) -> int:
        return self._native_frame.origin_x

    @property
    def origin_y(self) -> int:
        return self._native_frame.origin_y

    @property
    def rect(self) -> Rect:
        x, y, width, height = self._native_frame.rect
        return Rect(x, y, width, height)

    @property
    def capture_source(self) -> str:
        """Provenance: ``monitor_output``, ``desktop_region``,
        ``window_surface``, or ``virtual_desktop_composite``."""
        return self._native_frame.capture_source

    @property
    def window_id(self) -> Optional[int]:
        return self._native_frame.window_id

    @property
    def window_handle(self) -> Optional[int]:
        return self._native_frame.window_handle

    def to_bytes(self) -> bytes:
        """Return a copy of the full pixel buffer (including stride padding)."""
        return self._native_frame.to_bytes()

    def __repr__(self) -> str:
        return repr(self._native_frame)


class ActionFrame:
    """The verified post-action frame and its correlation metadata."""

    __slots__ = ("_native_frame",)

    def __init__(self, native_frame: Any) -> None:
        self._native_frame = native_frame

    @property
    def frame(self) -> Frame:
        return Frame(self._native_frame.frame)

    @property
    def action_id(self) -> int:
        return self._native_frame.action_id

    @property
    def action_type(self) -> str:
        return self._native_frame.action_type

    @property
    def baseline_frame_id(self) -> Optional[int]:
        """Frame id that was current at action completion."""
        return self._native_frame.baseline_frame_id

    @property
    def frame_id(self) -> int:
        return self._native_frame.frame_id

    @property
    def frame_captured_at_ns(self) -> int:
        """Rust monotonic time at which this frame's capture started."""
        return self._native_frame.frame_captured_at_ns

    @property
    def frame_received_at_ns(self) -> int:
        return self._native_frame.frame_received_at_ns

    @property
    def latency_ms(self) -> float:
        return self._native_frame.latency_ms

    @property
    def wait_duration_ms(self) -> float:
        return self._native_frame.wait_duration_ms

    @property
    def capture_source(self) -> Optional[str]:
        return self._native_frame.capture_source

    @property
    def window_id(self) -> Optional[int]:
        return self._native_frame.window_id

    @property
    def region(self) -> Rect:
        x, y, width, height = self._native_frame.region
        return Rect(x, y, width, height)

    def __repr__(self) -> str:
        return repr(self._native_frame)


class CaptureSession:
    """A resident desktop or window capture session."""

    __slots__ = ("_native_session",)

    def __init__(self, native_session: Any) -> None:
        self._native_session = native_session

    def get_latest_frame(self) -> Optional[Frame]:
        """Return the newest retained frame.

        If the session just started and no frame has been published yet, this
        waits briefly (bounded by the session's ``first_frame_timeout_ms``).
        """
        native_frame = self._native_session.get_latest_frame()
        return None if native_frame is None else Frame(native_frame)

    def wait_next_frame(self, after_frame_id: int, timeout_ms: int = 2000) -> Frame:
        """Wait for a frame with ``frame_id > after_frame_id``.

        Releases the GIL while waiting. Raises :class:`FrameTimeoutError` on
        timeout and :class:`CaptureError` if the session failed.
        """
        return Frame(self._native_session.wait_next_frame(after_frame_id, timeout_ms))

    def notify_action_completed(
        self, action_id: int, target_id: Optional[int] = None
    ) -> None:
        """Record an action completion, stamped now with Rust's monotonic clock.

        Exactly one completion must be notified per action id, and it must be
        consumed by :meth:`wait_action_frame`. ``target_id`` is the opaque
        window id returned by :meth:`Engine.list_windows` when the action
        targeted a window.
        """
        self._native_session.notify_action_completed(action_id, target_id)

    def wait_action_frame(
        self, action_id: int, timeout_ms: Optional[int] = None
    ) -> ActionFrame:
        """Wait for the verified post-action frame for ``action_id``.

        Releases the GIL while waiting. ``timeout_ms=None`` uses the session's
        ``feedback_timeout_ms`` (2 seconds by default). Raises
        :class:`FrameTimeoutError` if no post-action frame arrives.
        """
        return ActionFrame(self._native_session.wait_action_frame(action_id, timeout_ms))

    def stop(self) -> None:
        """Stop capture and release the native backend. Idempotent."""
        self._native_session.stop()

    def __enter__(self) -> "CaptureSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


class Engine:
    """Owns the backend preference and the sessions started through it."""

    __slots__ = ("_native_engine", "_closed")

    def __init__(self, options: Optional[Mapping[str, Any]] = None) -> None:
        self._native_engine = _native.Engine(_as_options(options))
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def list_windows(
        self,
        pid: Optional[int] = None,
        title: Optional[str] = None,
        visible_only: bool = False,
    ) -> list[WindowInfo]:
        """Enumerate top-level windows.

        ``title`` is a case-insensitive substring filter.
        """
        rows = self._native_engine.list_windows(pid, title, visible_only)
        return [_window_info(row) for row in rows]

    def start_desktop_capture(
        self, options: Optional[Mapping[str, Any]] = None
    ) -> CaptureSession:
        """Start a resident desktop capture session.

        Supported options: ``target_fps`` (default 30), ``frame_wait_ms``
        (5), ``mailbox_max_frames`` (3), ``monitor_id`` (primary by default),
        ``feedback_timeout_ms`` (2000), ``freshness``
        (``"post_action_capture"`` or ``"new_content"``), and
        ``first_frame_timeout_ms`` (3000).
        """
        return CaptureSession(
            self._native_engine.start_desktop_capture(_as_options(options))
        )

    def start_window_capture(
        self,
        hwnd: int,
        mode: str = "client_area",
        options: Optional[Mapping[str, Any]] = None,
    ) -> CaptureSession:
        """Start a resident window capture session from a native HWND.

        ``mode`` is ``"client_area"`` (default) or ``"full_window"``. The
        additional option ``allow_desktop_fallback`` (default ``False``) must
        be explicitly enabled; fallback frames report
        ``capture_source == "desktop_region"``.
        """
        return CaptureSession(
            self._native_engine.start_window_capture(
                int(hwnd), mode, _as_options(options)
            )
        )

    def close(self) -> None:
        """Stop every session started by this engine and reject new sessions."""
        if not self._closed:
            self._closed = True
            self._native_engine.close()

    def __enter__(self) -> "Engine":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def create_engine(options: Optional[Mapping[str, Any]] = None) -> Engine:
    """Create a screenshot engine.

    ``options`` supports ``{"backend": "auto" | "wgc" | "dxgi" | "gdi"}``;
    the default is ``"auto"`` (WGC, then DXGI, then GDI).
    """
    return Engine(options)


def _as_options(options: Optional[Mapping[str, Any]]) -> Optional[dict]:
    if options is None:
        return None
    if isinstance(options, dict):
        return options
    return dict(options)


def _window_info(row: Mapping[str, Any]) -> WindowInfo:
    bx, by, bw, bh = row["bounds"]
    cx, cy, cw, ch = row["client_bounds"]
    return WindowInfo(
        id=row["id"],
        hwnd=row["hwnd"],
        process_id=row["process_id"],
        process_creation_time=row["process_creation_time"],
        class_name=row["class_name"],
        title=row["title"],
        bounds=Rect(bx, by, bw, bh),
        client_bounds=Rect(cx, cy, cw, ch),
        is_visible=row["is_visible"],
        is_minimized=row["is_minimized"],
        monitor_id=row["monitor_id"],
    )
