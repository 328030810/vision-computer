#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""core.models —— platform-neutral data models (standard library only).

The models deliberately do **not** import Pillow, numpy, pyautogui or any
other third-party package.  Image payloads are carried as opaque objects in
``Screenshot.image``; only adapters know what they are.

Legacy tool models (:class:`ToolSpec`, :class:`ToolResult`) live here too so
that ``computer_tools`` can re-export them unchanged.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BBox:
    """Axis-aligned rectangle in a coordinate space (origin top-left)."""

    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        # Coerce numpy scalars (from template matching) to plain floats so
        # structured results are JSON serializable.
        object.__setattr__(self, "x", float(self.x))
        object.__setattr__(self, "y", float(self.y))
        object.__setattr__(self, "width", float(self.width))
        object.__setattr__(self, "height", float(self.height))
        if self.width < 0 or self.height < 0:
            raise ValueError(f"BBox width/height must be >= 0, got {self.width}x{self.height}")

    @classmethod
    def from_xyxy(cls, x0: float, y0: float, x1: float, y1: float) -> "BBox":
        x0, x1 = sorted((float(x0), float(x1)))
        y0, y1 = sorted((float(y0), float(y1)))
        return cls(x0, y0, x1 - x0, y1 - y0)

    @classmethod
    def from_size(cls, x: float, y: float, width: float, height: float) -> "BBox":
        return cls(float(x), float(y), float(width), float(height))

    @property
    def x0(self) -> float:
        return self.x

    @property
    def y0(self) -> float:
        return self.y

    @property
    def x1(self) -> float:
        return self.x + self.width

    @property
    def y1(self) -> float:
        return self.y + self.height

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.width / 2.0, self.y + self.height / 2.0

    @property
    def area(self) -> float:
        return self.width * self.height

    def as_xyxy(self) -> tuple[float, float, float, float]:
        return self.x0, self.y0, self.x1, self.y1

    def as_int_xyxy(self) -> tuple[int, int, int, int]:
        return tuple(int(round(v)) for v in self.as_xyxy())  # type: ignore[return-value]

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    def intersect(self, other: "BBox") -> "BBox | None":
        x0, y0 = max(self.x0, other.x0), max(self.y0, other.y0)
        x1, y1 = min(self.x1, other.x1), min(self.y1, other.y1)
        if x1 <= x0 or y1 <= y0:
            return None
        return BBox.from_xyxy(x0, y0, x1, y1)

    def to_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


# ---------------------------------------------------------------------------
# Coordinate spaces / capabilities
# ---------------------------------------------------------------------------

class CoordinateSpace(str, Enum):
    """Where coordinates are measured.

    ``SCREENSHOT_PIXEL`` is the legacy default: pixels in the latest
    (possibly scaled) screenshot.  ``SCREEN_PIXEL`` is the physical/logical
    desktop space.  ``NORMALIZED_1000`` is the 0..1000 convention used by
    Gemini-style models.
    """

    SCREENSHOT_PIXEL = "screenshot_pixel"
    SCREEN_PIXEL = "screen_pixel"
    NORMALIZED_1000 = "norm1000"

    @classmethod
    def from_value(cls, value: "str | CoordinateSpace | None") -> "CoordinateSpace":
        if isinstance(value, cls):
            return value
        text = str(value or "screenshot_pixel").strip().lower()
        aliases = {
            "pixel": cls.SCREENSHOT_PIXEL,
            "screenshot": cls.SCREENSHOT_PIXEL,
            "screenshot_pixel": cls.SCREENSHOT_PIXEL,
            "screen": cls.SCREEN_PIXEL,
            "screen_pixel": cls.SCREEN_PIXEL,
            "logical": cls.SCREEN_PIXEL,
            "norm1000": cls.NORMALIZED_1000,
            "normalized": cls.NORMALIZED_1000,
            "normalized_1000": cls.NORMALIZED_1000,
        }
        try:
            return aliases[text]
        except KeyError as exc:
            raise ValueError(f"unknown coordinate space: {value!r}") from exc


class CapabilityName(str, Enum):
    SCREENSHOT = "screenshot"
    POINTER = "pointer"
    KEYBOARD = "keyboard"
    CLIPBOARD = "clipboard"
    WINDOW = "window"
    MULTI_MONITOR = "multi_monitor"
    TEMPLATE_LOCATION = "template_location"
    PLUGINS = "plugins"
    STORAGE = "storage"
    WAYLAND = "wayland"


@dataclass(frozen=True)
class CoordinateTransform:
    """Serializable description of a screenshot <-> screen mapping.

    ``CoordinateSpace`` says *which* coordinate space a value belongs to
    (screenshot pixels, screen pixels, norm1000).  This model carries the
    numerical transform between the screenshot space and the screen space:

    ``origin``
        Screen-space position of the screenshot's top-left pixel.
        Multi-monitor captures use a non-zero origin.
    ``scale``
        Screen units per screenshot pixel, ``(sx, sy)``.  This absorbs model
        resizing *and* display DPI scaling (e.g. a 3840x2160 physical capture
        shown as a 1920x1080 logical screenshot has scale ``(2, 2)``).
    ``rotation``
        Clockwise rotation in degrees applied to the screen to produce the
        screenshot.  One of 0/90/180/270.
    ``dpi_scale``
        Physical pixels per logical pixel reported by the OS (1.0 = 96 DPI).
    """

    origin: tuple[float, float] = (0.0, 0.0)
    scale: tuple[float, float] = (1.0, 1.0)
    rotation: int = 0
    screenshot_size: tuple[int, int] = (0, 0)
    screen_size: tuple[float, float] = (0.0, 0.0)
    dpi_scale: float = 1.0

    def __post_init__(self) -> None:
        ox, oy = (float(v) for v in self.origin)
        sx, sy = (float(v) for v in self.scale)
        sw, sh = (int(v) for v in self.screenshot_size)
        ww, wh = (float(v) for v in self.screen_size)
        rotation = int(self.rotation)
        dpi_scale = float(self.dpi_scale)
        if sx <= 0 or sy <= 0:
            raise ValueError(f"CoordinateTransform.scale must be > 0, got {self.scale!r}")
        if sw < 0 or sh < 0:
            raise ValueError("CoordinateTransform.screenshot_size must be >= 0")
        if ww < 0 or wh < 0:
            raise ValueError("CoordinateTransform.screen_size must be >= 0")
        if rotation not in (0, 90, 180, 270):
            raise ValueError(f"CoordinateTransform.rotation must be 0/90/180/270, got {rotation}")
        if dpi_scale <= 0:
            raise ValueError("CoordinateTransform.dpi_scale must be > 0")
        object.__setattr__(self, "origin", (ox, oy))
        object.__setattr__(self, "scale", (sx, sy))
        object.__setattr__(self, "screenshot_size", (sw, sh))
        object.__setattr__(self, "screen_size", (ww, wh))
        object.__setattr__(self, "rotation", rotation)
        object.__setattr__(self, "dpi_scale", dpi_scale)

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": [self.origin[0], self.origin[1]],
            "scale": [self.scale[0], self.scale[1]],
            "rotation": self.rotation,
            "screenshot_size": list(self.screenshot_size),
            "screen_size": [self.screen_size[0], self.screen_size[1]],
            "dpi_scale": self.dpi_scale,
        }


@dataclass
class Capability:
    """A capability advertised by a Computer/Locator/plugin."""

    name: str
    supported: bool = True
    details: dict[str, Any] = field(default_factory=dict)
    version: str = "1.0"

    def __post_init__(self) -> None:
        if isinstance(self.name, CapabilityName):
            self.name = self.name.value
        self.name = str(self.name)
        if not self.name:
            raise ValueError("Capability.name must not be empty")
        self.supported = bool(self.supported)
        self.details = dict(self.details or {})
        self.version = str(self.version or "1.0")
        if not self.version:
            raise ValueError("Capability.version must not be empty")

    @property
    def key(self) -> str:
        return self.name

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "supported": bool(self.supported),
            "version": self.version,
        }
        if self.details:
            out["details"] = dict(self.details)
        return out


# ---------------------------------------------------------------------------
# Device / Screen
# ---------------------------------------------------------------------------

@dataclass
class Screen:
    """A display exposed by a :class:`Device`.

    This is a *model*, not the legacy capture class.  The legacy class is
    available as ``computer_core.Screen`` / ``computer.desktop.PyAutoGUIScreen``.
    """

    id: str
    width: int = 0
    height: int = 0
    scale: float = 1.0
    bounds: BBox | None = None
    primary: bool = True
    coordinate_space: CoordinateSpace = CoordinateSpace.SCREENSHOT_PIXEL
    metadata: dict[str, Any] = field(default_factory=dict)
    # Additive Phase 2 fields.  They are intentionally declared *after*
    # ``metadata`` so existing positional construction keeps working.
    dpi: float = 0.0
    rotation: int = 0

    def __post_init__(self) -> None:
        self.id = str(self.id)
        if not self.id:
            raise ValueError("Screen.id must not be empty")
        self.width = int(self.width)
        self.height = int(self.height)
        if self.width < 0 or self.height < 0:
            raise ValueError(f"Screen.width/height must be >= 0, got {self.width}x{self.height}")
        # ``None`` means "not specified" (use 1.0); 0 is invalid and must not
        # silently become 1.0.
        self.scale = float(1.0 if self.scale is None else self.scale)
        if self.scale <= 0:
            raise ValueError(f"Screen.scale must be > 0, got {self.scale}")
        self.coordinate_space = CoordinateSpace.from_value(self.coordinate_space)
        self.metadata = dict(self.metadata or {})
        self.dpi = float(self.dpi)
        if self.dpi <= 0:
            # 96 CSS pixels per inch is the neutral baseline; ``scale`` is the
            # OS display scale (1.5 => 144 DPI).
            self.dpi = 96.0 * self.scale
        if self.dpi <= 0:
            raise ValueError("Screen.dpi must be > 0")
        self.rotation = int(self.rotation)
        if self.rotation not in (0, 90, 180, 270):
            raise ValueError(f"Screen.rotation must be 0/90/180/270, got {self.rotation}")

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def dpi_scale(self) -> float:
        """Physical pixels per 96-DPI logical pixel."""
        return self.dpi / 96.0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "width": self.width,
            "height": self.height,
            "scale": self.scale,
            "dpi": self.dpi,
            "rotation": self.rotation,
            "primary": bool(self.primary),
            "coordinate_space": self.coordinate_space.value,
        }
        if self.bounds is not None:
            out["bounds"] = self.bounds.to_dict()
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out


@dataclass
class Device:
    """A controllable device (desktop, Android device, ...)."""

    id: str
    name: str = ""
    platform: str = ""
    kind: str = "desktop"
    screens: list[Screen] = field(default_factory=list)
    capabilities: list[Capability] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.id = str(self.id)
        if not self.id:
            raise ValueError("Device.id must not be empty")
        self.name = str(self.name or self.id)
        self.platform = str(self.platform or "unknown")
        self.kind = str(self.kind or "desktop")
        self.screens = list(self.screens or [])
        self.capabilities = list(self.capabilities or [])
        self.metadata = dict(self.metadata or {})
        if any(not isinstance(screen, Screen) for screen in self.screens):
            raise TypeError("Device.screens must contain Screen instances")
        if any(not isinstance(cap, Capability) for cap in self.capabilities):
            raise TypeError("Device.capabilities must contain Capability instances")
        screen_ids = [screen.id for screen in self.screens]
        if len(screen_ids) != len(set(screen_ids)):
            raise ValueError(f"Device.screens contains duplicate ids: {screen_ids!r}")
        if sum(1 for screen in self.screens if screen.primary) > 1:
            raise ValueError("Device may have at most one primary screen")

    @property
    def primary_screen(self) -> Screen | None:
        return next((s for s in self.screens if s.primary), self.screens[0] if self.screens else None)

    def get_screen(self, screen_id: str) -> Screen | None:
        return next((s for s in self.screens if s.id == str(screen_id)), None)

    def has_capability(self, name: str) -> bool:
        wanted = str(name)
        return any(cap.name == wanted and cap.supported for cap in self.capabilities)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "platform": self.platform,
            "kind": self.kind,
            "screens": [s.to_dict() for s in self.screens],
            "capabilities": [c.to_dict() for c in self.capabilities],
        }
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out


# ---------------------------------------------------------------------------
# Screenshot
# ---------------------------------------------------------------------------

@dataclass
class Screenshot:
    """One captured frame plus the metadata needed to interpret coordinates."""

    image: Any = field(repr=False, default=None)
    width: int = 0
    height: int = 0
    version: int = 0
    captured_at: float = field(default_factory=time.time)
    coordinate_space: CoordinateSpace = CoordinateSpace.SCREENSHOT_PIXEL
    region: BBox | None = None
    device_id: str | None = None
    mime: str = "image/jpeg"
    metadata: dict[str, Any] = field(default_factory=dict)
    # Additive Phase 2 field; declared last to preserve positional use.
    screen_id: str | None = None

    def __post_init__(self) -> None:
        self.width = int(self.width)
        self.height = int(self.height)
        if self.width < 0 or self.height < 0:
            raise ValueError(f"Screenshot.width/height must be >= 0, got {self.width}x{self.height}")
        if (not self.width or not self.height) and self.image is not None:
            size = getattr(self.image, "size", None)
            if isinstance(size, (tuple, list)) and len(size) == 2:
                self.width, self.height = int(size[0]), int(size[1])
        self.version = int(self.version)
        if self.version < 0:
            raise ValueError("Screenshot.version must be >= 0")
        self.captured_at = float(self.captured_at)
        self.coordinate_space = CoordinateSpace.from_value(self.coordinate_space)
        self.metadata = dict(self.metadata or {})
        self.screen_id = None if self.screen_id is None else str(self.screen_id)

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height

    @property
    def timestamp(self) -> float:
        """Alias for :attr:`captured_at` (wall-clock seconds)."""
        return self.captured_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "version": self.version,
            "timestamp": self.timestamp,
            "captured_at": self.captured_at,
            "coordinate_space": self.coordinate_space.value,
            "region": self.region.to_dict() if self.region is not None else None,
            "device_id": self.device_id,
            "screen_id": self.screen_id,
            "mime": self.mime,
            "metadata": dict(self.metadata),
        }

    __repr__ = lambda self: (  # noqa: E731 - keep image out of logs
        f"Screenshot(width={self.width}, height={self.height}, version={self.version}, "
        f"coordinate_space={self.coordinate_space.value!r})"
    )


# ---------------------------------------------------------------------------
# Actions / results
# ---------------------------------------------------------------------------

# The 17 legacy Executor action names.  Kept here so the rule engine, tools and
# new Computer port share one canonical list.
LEGACY_ACTION_NAMES = frozenset({
    "screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click",
    "triple_click", "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up",
    "cursor_position", "scroll", "type", "key", "hold_key", "wait",
})

# The high-level ComputerInterface operations.
COMPUTER_ACTION_NAMES = frozenset({
    "click", "double_click", "move", "drag", "type_text", "press_key", "scroll",
})


@dataclass
class Action:
    """A requested action in a platform-neutral form."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    # ``timeout`` is wall-clock seconds for the whole action (None = no limit).
    # ``cancel_token`` is a CancellationToken/threading.Event carried with the
    # action; it is deliberately excluded from serialization.
    timeout: float | None = None
    cancel_token: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip()
        if not self.name:
            raise ValueError("Action.name must not be empty")
        self.arguments = dict(self.arguments or {})
        self.timestamp = float(self.timestamp)
        if self.timeout is not None:
            try:
                self.timeout = float(self.timeout)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Action.timeout must be a number or None, got {self.timeout!r}") from exc
            if self.timeout < 0:
                raise ValueError(f"Action.timeout must be >= 0, got {self.timeout}")

    @property
    def type(self) -> str:
        """Alias for :attr:`name` (the action type)."""
        return self.name

    @property
    def parameters(self) -> dict[str, Any]:
        """Alias for :attr:`arguments` (the action parameters)."""
        return self.arguments

    @classmethod
    def from_legacy(cls, name: str, inputs: dict[str, Any] | None = None) -> "Action":
        return cls(name=name, arguments=dict(inputs or {}))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "arguments": dict(self.arguments),
            "timestamp": self.timestamp,
        }
        if self.timeout is not None:
            out["timeout"] = self.timeout
        return out


@dataclass
class ActionResult:
    """Outcome of an :class:`Action` executed by a Computer."""

    action: Action
    ok: bool = True
    output: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    screenshot: Screenshot | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # Additive Phase 2 outcome flags.
    cancelled: bool = False
    timed_out: bool = False

    def __post_init__(self) -> None:
        self.ok = bool(self.ok)
        self.duration_ms = float(self.duration_ms)
        if self.duration_ms < 0:
            raise ValueError("ActionResult.duration_ms must be >= 0")
        self.metadata = dict(self.metadata or {})
        self.cancelled = bool(self.cancelled)
        self.timed_out = bool(self.timed_out)
        if self.cancelled or self.timed_out:
            self.ok = False

    @property
    def success(self) -> bool:
        """Alias for :attr:`ok`."""
        return self.ok

    @property
    def duration(self) -> float:
        """Alias for :attr:`duration_ms`."""
        return self.duration_ms

    @property
    def screenshot_version(self) -> int | None:
        """Version of the screenshot tied to this result, if any."""
        if self.screenshot is not None:
            return self.screenshot.version
        value = self.metadata.get("screenshot_version")
        return None if value is None else int(value)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": self.action.to_dict(),
            "ok": self.ok,
            "duration_ms": round(self.duration_ms, 3),
        }
        if self.output is not None:
            out["output"] = self.output if isinstance(self.output, (str, int, float, bool, list, dict, type(None))) else repr(self.output)
        if self.error is not None:
            out["error"] = self.error
        if self.screenshot is not None:
            out["screenshot"] = self.screenshot.to_dict()
        if self.cancelled:
            out["cancelled"] = True
        if self.timed_out:
            out["timed_out"] = True
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out


# ---------------------------------------------------------------------------
# Locator results
# ---------------------------------------------------------------------------

@dataclass
class LocateResult:
    """Structured result of a Locator lookup."""

    found: bool
    bbox: BBox
    confidence: float
    method: str
    screenshot_version: int | None = None
    template_size: tuple[int, int] = (0, 0)
    scale: tuple[float, float] = (1.0, 1.0)
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.found = bool(self.found)
        self.confidence = float(self.confidence)
        self.method = str(self.method or "unknown")
        self.template_size = (int(self.template_size[0]), int(self.template_size[1]))
        self.scale = (float(self.scale[0]), float(self.scale[1]))
        self.details = dict(self.details or {})

    @property
    def center(self) -> tuple[float, float]:
        return self.bbox.center

    @classmethod
    def empty(cls, method: str = "unknown", *, screenshot_version: int | None = None) -> "LocateResult":
        return cls(False, BBox(0.0, 0.0, 0.0, 0.0), -1.0, method, screenshot_version)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "found": self.found,
            "bbox": self.bbox.to_dict(),
            "confidence": round(self.confidence, 4),
            "method": self.method,
            "screenshot_version": self.screenshot_version,
            "template_size": list(self.template_size),
            "scale": [round(self.scale[0], 6), round(self.scale[1], 6)],
        }
        if self.details:
            out["details"] = dict(self.details)
        return out


@dataclass
class WaitResult:
    """Result of :meth:`LocatorInterface.wait_until`."""

    matched: bool
    result: LocateResult
    attempts: int = 0
    elapsed: float = 0.0
    present: bool = True
    stopped: bool = False

    def __post_init__(self) -> None:
        self.matched = bool(self.matched)
        self.attempts = int(self.attempts)
        self.elapsed = float(self.elapsed)
        self.present = bool(self.present)
        self.stopped = bool(self.stopped)

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched": self.matched,
            "result": self.result.to_dict(),
            "attempts": self.attempts,
            "elapsed": round(self.elapsed, 4),
            "present": self.present,
            "stopped": self.stopped,
        }


@dataclass
class VerifyResult:
    """Result of :meth:`LocatorInterface.verify`."""

    ok: bool
    result: LocateResult
    expected_present: bool = True
    threshold: float = 0.85
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "expected_present": self.expected_present,
            "threshold": self.threshold,
            "message": self.message,
            "result": self.result.to_dict(),
        }


# ---------------------------------------------------------------------------
# Legacy tool models (moved from computer_tools; re-exported there)
# ---------------------------------------------------------------------------

@dataclass
class ToolResult:
    text: str = ""
    images: list = field(default_factory=list)  # [(base64, mime)]
    is_error: bool = False
    data: dict | None = None  # structured result (optional)

    def to_dict(self) -> dict:
        d = {"ok": not self.is_error, "text": self.text,
             "images": [{"mime": m, "data": b} for b, m in self.images]}
        if self.data is not None:
            d["data"] = self.data
        return d


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON Schema (type=object)
    read_only: bool = False  # read-only tools never move the mouse/keyboard


__all__ = [
    "BBox",
    "CoordinateSpace",
    "CoordinateTransform",
    "CapabilityName",
    "Capability",
    "Screen",
    "Device",
    "Screenshot",
    "LEGACY_ACTION_NAMES",
    "COMPUTER_ACTION_NAMES",
    "Action",
    "ActionResult",
    "LocateResult",
    "WaitResult",
    "VerifyResult",
    "ToolResult",
    "ToolSpec",
]
