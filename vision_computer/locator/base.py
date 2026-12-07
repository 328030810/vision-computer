#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""locator.base —— shared Locator helpers.

This module is deliberately free of Pillow/numpy/OpenCV imports so it can be
imported on any machine.  Concrete adapters live in ``image_locator.py``,
``ocr_locator.py``, ``model_locator.py`` and ``region_locator.py``.

Besides common bookkeeping it owns three pieces of behaviour that every
Locator shares:

* :class:`LocatorResult` — the structured result contract with the required
  fields ``target``, ``bbox``, ``center``, ``confidence``, ``method``,
  ``screenshot_version``, ``timestamp``, ``success`` and ``error``.
  It extends :class:`core.models.LocateResult` so existing consumers keep
  working while gaining the extra fields and validation.
* :meth:`BaseLocator.wait_until` — poll a capture callable until a target
  appears/disappears, with timeout, poll interval and cancellation support.
* :meth:`BaseLocator.verify` / :meth:`BaseLocator.verify_result` — re-check a
  template in a new screenshot, optionally only around a previously reported
  location.

Locators never import a Computer backend.  Their lifecycle is independent.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from vision_computer.core.errors import LocatorError
from vision_computer.core.lifecycle import Lifecycle, LifecycleState
from vision_computer.core.models import BBox, Capability, CapabilityName, LocateResult, Screenshot, VerifyResult, WaitResult
from vision_computer.interfaces.locator import LocatorInterface

#: The fields every serialized Locator result must expose.
REQUIRED_RESULT_FIELDS = (
    "target",
    "bbox",
    "center",
    "confidence",
    "method",
    "screenshot_version",
    "timestamp",
    "success",
    "error",
)


# ---------------------------------------------------------------------------
# Structured result
# ---------------------------------------------------------------------------

@dataclass
class LocatorResult(LocateResult):
    """A :class:`core.models.LocateResult` with the full Locator contract.

    ``success`` is an alias of ``found`` (kept for the Phase 3 contract);
    ``center`` is inherited as a property; ``target`` and ``timestamp`` record
    what was searched for and when the result was produced.  ``error`` is
    populated for unsuccessful lookups (and stays ``None`` on success).
    """

    target: str | None = None
    timestamp: float = field(default_factory=time.time)
    error: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        self.target = None if self.target is None else str(self.target)
        self.timestamp = float(self.timestamp)
        self.error = None if self.error is None else str(self.error)

    # ---- required-field aliases ---------------------------------------
    @property
    def success(self) -> bool:
        """Alias of :attr:`found` (Phase 3 result contract)."""
        return self.found

    @success.setter
    def success(self, value: Any) -> None:
        self.found = bool(value)

    @property
    def error_message(self) -> str | None:
        """Alias of :attr:`error` (read-only convenience)."""
        return self.error

    # ---- factories -----------------------------------------------------
    @classmethod
    def failure(cls, target: Any, method: str, *, confidence: float = -1.0,
                screenshot_version: int | None = None, error: str = "target not found",
                details: Mapping[str, Any] | None = None,
                template_size: tuple[int, int] = (0, 0),
                scale: tuple[float, float] = (1.0, 1.0)) -> "LocatorResult":
        """Build an unsuccessful result with a zero-sized bbox."""
        return cls(
            found=False,
            bbox=BBox(0.0, 0.0, 0.0, 0.0),
            confidence=float(confidence),
            method=str(method),
            screenshot_version=None if screenshot_version is None else int(screenshot_version),
            template_size=template_size,
            scale=scale,
            details=dict(details or {}),
            target=None if target is None else str(target),
            error=str(error or "target not found"),
        )

    @classmethod
    def from_result(cls, result: LocateResult, *, target: Any = None,
                    error: str | None = None, timestamp: float | None = None) -> "LocatorResult":
        """Copy an existing :class:`LocateResult` into the richer type."""
        return cls(
            found=result.found,
            bbox=result.bbox,
            confidence=result.confidence,
            method=result.method,
            screenshot_version=result.screenshot_version,
            template_size=result.template_size,
            scale=result.scale,
            details=dict(result.details),
            target=None if target is None else str(target),
            timestamp=time.time() if timestamp is None else float(timestamp),
            error=error,
        )

    # ---- validation / serialization ------------------------------------
    def validate(self, *, image_size: tuple[int, int] | None = None) -> list[str]:
        return validate_locator_result(self, image_size=image_size)

    def ensure_valid(self, *, image_size: tuple[int, int] | None = None) -> "LocatorResult":
        return ensure_valid_locator_result(self, image_size=image_size)

    def to_dict(self) -> dict[str, Any]:
        """Serialize including every required Phase 3 field."""
        out = super().to_dict()
        out.update({
            "target": self.target,
            "center": [round(self.center[0], 4), round(self.center[1], 4)],
            "timestamp": round(self.timestamp, 6),
            "success": bool(self.success),
            "error": self.error,
        })
        return out


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def validate_locator_result(result: Any, *, image_size: tuple[int, int] | None = None) -> list[str]:
    """Return a list of contract violations for ``result`` (empty = valid).

    The check is intentionally backend-neutral: any object exposing the
    required attributes can be validated, not only :class:`LocatorResult`.
    ``image_size`` enables an optional bounds check on the bbox.
    """
    problems: list[str] = []

    for name in ("bbox", "confidence", "method", "timestamp", "found"):
        if not hasattr(result, name):
            problems.append(f"missing required field: {name}")

    target = getattr(result, "target", None)
    if target is None or not str(target).strip():
        problems.append("target must be a non-empty string")

    method = getattr(result, "method", None)
    if not isinstance(method, str) or not method.strip():
        problems.append("method must be a non-empty string")

    bbox = getattr(result, "bbox", None)
    if not isinstance(bbox, BBox):
        problems.append(f"bbox must be a core.models.BBox, got {type(bbox).__name__}")
    else:
        for axis in ("x", "y", "width", "height"):
            if not _finite(getattr(bbox, axis)):
                problems.append(f"bbox.{axis} must be finite")
        if bbox.width < 0 or bbox.height < 0:
            problems.append("bbox width/height must be >= 0")
        if image_size is not None:
            width, height = int(image_size[0]), int(image_size[1])
            if width > 0 and height > 0:
                if (bbox.x0 < -1.0 or bbox.y0 < -1.0
                        or bbox.x1 > width + 1.0 or bbox.y1 > height + 1.0):
                    problems.append(
                        f"bbox {bbox.as_xyxy()!r} lies outside image {width}x{height}"
                    )

    confidence = getattr(result, "confidence", None)
    if not _finite(confidence):
        problems.append("confidence must be a finite number")
    elif not (-1.000001 <= float(confidence) <= 1.000001):
        problems.append(f"confidence must be within [-1, 1], got {confidence!r}")

    timestamp = getattr(result, "timestamp", None)
    if not _finite(timestamp) or float(timestamp) <= 0:
        problems.append("timestamp must be a positive wall-clock value")

    version = getattr(result, "screenshot_version", None)
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, int) or version < 0:
            problems.append("screenshot_version must be a non-negative int or None")

    success = getattr(result, "success", None)
    found = getattr(result, "found", None)
    if not isinstance(success, bool):
        problems.append("success must be a bool")
    if not isinstance(found, bool):
        problems.append("found must be a bool")
    elif isinstance(success, bool) and success != found:
        problems.append("success and found must agree")

    error = getattr(result, "error", None)
    if found is True and error not in (None, ""):
        problems.append("successful results must not carry an error")
    if found is False and not (isinstance(error, str) and error.strip()):
        problems.append("unsuccessful results must explain the failure in error")

    center = getattr(result, "center", None)
    if center is None or len(center) != 2 or not all(_finite(v) for v in center):
        problems.append("center must be a finite (x, y) pair")

    return problems


def ensure_valid_locator_result(result: Any, *,
                                image_size: tuple[int, int] | None = None) -> LocatorResult:
    """Validate ``result`` and raise :class:`LocatorError` when invalid."""
    problems = validate_locator_result(result, image_size=image_size)
    if problems:
        raise LocatorError(
            "invalid locator result: " + "; ".join(problems),
            details={"problems": problems, "result": _safe_result_dict(result)},
        )
    if not isinstance(result, LocatorResult):
        result = LocatorResult.from_result(result)
    return result


def _safe_result_dict(result: Any) -> dict[str, Any]:
    try:
        return result.to_dict()
    except Exception:  # noqa: BLE001 - diagnostics must never mask validation
        return {"repr": repr(result)}


def result_to_dict(result: Any) -> dict[str, Any]:
    """Serialize any LocateResult-like object with the required fields."""
    if hasattr(result, "to_dict"):
        payload = dict(result.to_dict())
    else:
        bbox = getattr(result, "bbox", BBox(0.0, 0.0, 0.0, 0.0))
        center = getattr(result, "center", bbox.center)
        payload = {
            "found": bool(getattr(result, "found", False)),
            "bbox": bbox.to_dict(),
            "confidence": float(getattr(result, "confidence", 0.0)),
            "method": str(getattr(result, "method", "unknown")),
            "screenshot_version": getattr(result, "screenshot_version", None),
            "center": list(center),
        }
    for name in REQUIRED_RESULT_FIELDS:
        payload.setdefault(name, None)
    payload["success"] = bool(payload.get("success", payload.get("found", False)))
    return payload


# ---------------------------------------------------------------------------
# Geometry helpers shared by locators
# ---------------------------------------------------------------------------

def image_size(image: Any) -> tuple[int, int] | None:
    """Best-effort ``(width, height)`` for a Screenshot/PIL/numpy-like image."""
    if isinstance(image, Screenshot):
        return int(image.width), int(image.height)
    width = getattr(image, "width", None)
    height = getattr(image, "height", None)
    if isinstance(width, (int, float)) and isinstance(height, (int, float)):
        if width > 0 and height > 0:
            return int(width), int(height)
    size = getattr(image, "size", None)
    if isinstance(size, (tuple, list)) and len(size) == 2:
        try:
            return int(size[0]), int(size[1])
        except (TypeError, ValueError):
            return None
    shape = getattr(image, "shape", None)  # numpy (H, W, ...)
    if isinstance(shape, (tuple, list)) and len(shape) >= 2:
        return int(shape[1]), int(shape[0])
    return None


def _bbox_from_mapping(region: Mapping[str, Any]) -> tuple[float, float, float, float]:
    if "box" in region:
        box = region["box"]
        if isinstance(box, (tuple, list)) and len(box) == 4:
            return tuple(float(v) for v in box)  # type: ignore[return-value]
        raise LocatorError(f"region.box must be a 4-item sequence, got {box!r}")
    if all(k in region for k in ("x0", "y0", "x1", "y1")):
        return (float(region["x0"]), float(region["y0"]),
                float(region["x1"]), float(region["y1"]))
    if all(k in region for k in ("x", "y", "width", "height")):
        x, y = float(region["x"]), float(region["y"])
        return x, y, x + float(region["width"]), y + float(region["height"])
    raise LocatorError(
        "region mapping must contain x0/y0/x1/y1 or x/y/width/height (or a 'box' list)"
    )


def parse_region(region: Any, size: tuple[int, int] | None,
                 *, relative: bool | None = None, clip: bool = True
                 ) -> tuple[float, float, float, float] | None:
    """Normalize a region specification to absolute pixel ``(x0, y0, x1, y1)``.

    Accepted forms:

    * ``(x0, y0, x1, y1)`` in pixels, or in 0..1 relative coordinates when
      ``relative=True`` or when ``relative is None`` and *all* values are in
      ``[0, 1]`` (so ``(0.1, 0.1, 0.9, 0.9)`` means 10%..90% of the image).
    * ``{"x0": ..., "y0": ..., "x1": ..., "y1": ...}``
    * ``{"x": ..., "y": ..., "width": ..., "height": ...}``
    * any of the above plus ``"relative": true/false`` and a ``"box"`` list.

    The result is sorted, clipped to the image when ``clip=True`` and validated.
    Raises :class:`LocatorError` for malformed/empty regions.
    """
    if region is None:
        return None
    spec_relative = relative
    if isinstance(region, Mapping):
        if "relative" in region and spec_relative is None:
            spec_relative = bool(region["relative"])
        values = _bbox_from_mapping(region)
    elif isinstance(region, (tuple, list)):
        if len(region) != 4:
            raise LocatorError(f"region must have 4 values (x0, y0, x1, y1), got {region!r}")
        try:
            values = tuple(float(v) for v in region)
        except (TypeError, ValueError) as exc:
            raise LocatorError(f"region values must be numbers, got {region!r}") from exc
    else:
        raise LocatorError(f"unsupported region type: {type(region).__name__}")

    if not all(_finite(v) for v in values):
        raise LocatorError(f"region values must be finite numbers, got {values!r}")

    if spec_relative is None:
        # Auto-detect the common normalized form.  Explicit `relative=False`
        # removes the ambiguity for pixel regions such as (0, 0, 1, 1).
        spec_relative = all(0.0 <= v <= 1.0 for v in values) and any(v != 0.0 for v in values)

    x0, y0, x1, y1 = values
    if spec_relative:
        if size is None:
            raise LocatorError("relative region requires an image with a known size")
        width, height = float(size[0]), float(size[1])
        x0, x1 = x0 * width, x1 * width
        y0, y1 = y0 * height, y1 * height

    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))

    if clip and size is not None:
        width, height = float(size[0]), float(size[1])
        x0, y0 = max(0.0, x0), max(0.0, y0)
        x1, y1 = min(width, x1), min(height, y1)

    if x1 - x0 < 1.0 or y1 - y0 < 1.0:
        raise LocatorError(
            f"search region is empty or outside the image: {region!r} -> {(x0, y0, x1, y1)!r}"
        )
    return x0, y0, x1, y1


def expand_region(bbox: BBox, tolerance: float, size: tuple[int, int] | None
                  ) -> tuple[float, float, float, float]:
    """Expand ``bbox`` by ``tolerance`` pixels on each side, clipped to ``size``."""
    tol = max(0.0, float(tolerance))
    x0, y0 = bbox.x0 - tol, bbox.y0 - tol
    x1, y1 = bbox.x1 + tol, bbox.y1 + tol
    if size is not None:
        x0, y0 = max(0.0, x0), max(0.0, y0)
        x1, y1 = min(float(size[0]), x1), min(float(size[1]), y1)
    if x1 - x0 < 1.0 or y1 - y0 < 1.0:
        raise LocatorError(f"cannot build a verification region around bbox {bbox!r}")
    return x0, y0, x1, y1


def bbox_distance(first: BBox, second: BBox) -> float:
    """Euclidean centre distance between two bboxes."""
    ax, ay = first.center
    bx, by = second.center
    return math.hypot(ax - bx, ay - by)


# ---------------------------------------------------------------------------
# Base implementation
# ---------------------------------------------------------------------------

class BaseLocator(LocatorInterface):
    """Common bookkeeping + generic wait/verify behaviour for Locators."""

    def __init__(self, name: str = "locator", method: str = "base"):
        self._name = str(name)
        self._method = str(method)
        # Locators have their own lifecycle, independent from any Computer.
        # Most locators are ready as soon as they are constructed; stateful
        # backends can transition to STOPPED/FAILED and back.
        self._lifecycle = Lifecycle(f"locator:{self._name}")
        self._lifecycle.transition_to(LifecycleState.CONNECTING, reason="init")
        self._lifecycle.transition_to(LifecycleState.READY, reason="init")

    @property
    def name(self) -> str:
        return self._name

    @property
    def method(self) -> str:
        return self._method

    @property
    def lifecycle(self) -> Lifecycle:
        return self._lifecycle

    @property
    def available(self) -> bool:
        return self._lifecycle.state is LifecycleState.READY

    def deactivate(self) -> None:
        """Mark the locator unavailable (e.g. its backend disappeared)."""
        if self._lifecycle.state is LifecycleState.READY:
            self._lifecycle.transition_to(LifecycleState.DISCONNECTING, reason="deactivate")
            self._lifecycle.transition_to(LifecycleState.STOPPED, reason="deactivate")

    def activate(self) -> None:
        """Bring a stopped locator back to READY."""
        if self._lifecycle.state is LifecycleState.STOPPED:
            self._lifecycle.transition_to(LifecycleState.CONNECTING, reason="activate")
            self._lifecycle.transition_to(LifecycleState.READY, reason="activate")

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def split_image(image: Any, screenshot_version: int | None = None) -> tuple[Any, int | None]:
        """Return ``(raw_image, version)`` from an image or a Screenshot."""
        if isinstance(image, Screenshot):
            version = image.version if screenshot_version is None else screenshot_version
            return image.image, version
        return image, screenshot_version

    @staticmethod
    def normalize_scale(scale: tuple[float, float] | float | None) -> tuple[float, float] | None:
        if scale is None:
            return None
        if isinstance(scale, (int, float)):
            return float(scale), float(scale)
        sx, sy = scale
        return float(sx), float(sy)

    def _prepare_template(self, template: Any) -> Any:
        """Hook: normalize/load a template once before polling.

        The default returns the template unchanged.  Implementations that load
        files (e.g. :class:`ImageLocator`) override this so ``wait_until`` does
        not re-read the template on every poll.
        """
        return template

    def get_capabilities(self) -> list[Capability]:
        return [Capability(CapabilityName.TEMPLATE_LOCATION, True, {"method": self.method})]

    # ---- waiting -------------------------------------------------------
    def wait_until(self, capture: Callable[[], Any], template: Any, *, timeout: float = 10.0,
                   threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   present: bool = True, poll: float = 0.1,
                   screenshot_version: int | None = None,
                   should_stop: Callable[[], bool] | None = None) -> WaitResult:
        """Poll ``capture()`` until the template appears/disappears.

        At least one capture is always performed, even with ``timeout=0``.
        On timeout the last result is returned with ``matched=False``; its
        ``success``/``found`` remains honest about the final observation.
        """
        timeout = max(0.0, float(timeout))
        poll = max(0.0, float(poll))
        prepared = self._prepare_template(template)
        started = time.monotonic()
        deadline = started + timeout
        attempts = 0
        last: LocateResult | None = None
        want_present = bool(present)

        while True:
            frame = capture()
            last = self.locate(frame, prepared, threshold=threshold, region=region,
                               scale=scale, screenshot_version=screenshot_version)
            attempts += 1
            if bool(last.found) == want_present:
                return WaitResult(True, last, attempts, time.monotonic() - started, want_present)
            if should_stop is not None and should_stop():
                return WaitResult(False, last, attempts, time.monotonic() - started,
                                  want_present, stopped=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return WaitResult(False, last, attempts, time.monotonic() - started, want_present)
            time.sleep(min(poll, remaining))

    # ---- verification --------------------------------------------------
    def verify(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None,
               expected_present: bool = True) -> VerifyResult:
        """Assert that a template is present (or absent) in ``image``."""
        result = self.locate(image, template, threshold=threshold, region=region, scale=scale,
                             screenshot_version=screenshot_version)
        ok = bool(result.found) == bool(expected_present)
        if ok:
            message = ("target present" if expected_present else "target absent")
        else:
            message = (f"expected target to be {'present' if expected_present else 'absent'}, "
                       f"best confidence {result.confidence:.3f} (threshold {threshold})")
        return VerifyResult(ok=ok, result=result, expected_present=bool(expected_present),
                            threshold=float(threshold), message=message)

    def verify_result(self, image: Any, template: Any, expected: LocateResult, *,
                      threshold: float = 0.85, tolerance_px: float = 8.0,
                      scale: tuple[float, float] | float | None = None,
                      screenshot_version: int | None = None) -> VerifyResult:
        """Re-locate ``template`` around a previously reported location.

        The search region is ``expected.bbox`` expanded by ``tolerance_px``.
        Verification succeeds only when a match is found *and* its centre is
        within ``tolerance_px`` of the expected centre.  This catches both a
        vanished target and one that moved away.
        """
        if not isinstance(expected, LocateResult):
            raise LocatorError("verify_result expects a core.models.LocateResult")
        if not expected.found or expected.bbox.width <= 0 or expected.bbox.height <= 0:
            return VerifyResult(
                ok=False,
                result=LocatorResult.failure(
                    getattr(expected, "target", None) or "target", self.method,
                    screenshot_version=screenshot_version,
                    error="expected result has no valid bbox to verify",
                ),
                expected_present=True,
                threshold=float(threshold),
                message="expected result has no valid bbox to verify",
            )

        raw, _version = self.split_image(image, screenshot_version)
        size = image_size(raw)
        region = expand_region(expected.bbox, tolerance_px, size)
        fresh = self.locate(raw, template, threshold=threshold, region=region, scale=scale,
                            screenshot_version=_version)
        distance = bbox_distance(expected.bbox, fresh.bbox) if fresh.found else float("inf")
        ok = bool(fresh.found) and distance <= float(tolerance_px)
        fresh.details = dict(fresh.details)
        fresh.details.update({
            "verification": True,
            "expected_bbox": list(expected.bbox.as_xyxy()),
            "center_distance_px": None if not math.isfinite(distance) else round(distance, 3),
            "tolerance_px": float(tolerance_px),
        })
        if ok:
            message = f"target still at reported location (distance {distance:.1f}px <= {tolerance_px:g}px)"
        elif fresh.found:
            message = (f"target moved: distance {distance:.1f}px exceeds tolerance "
                       f"{tolerance_px:g}px")
        else:
            message = (f"target not found near reported location "
                       f"(best confidence {fresh.confidence:.3f}, threshold {threshold})")
        return VerifyResult(ok=ok, result=fresh, expected_present=True,
                            threshold=float(threshold), message=message)

    # Compatibility alias: `verify_at(image, template, expected, ...)`.
    verify_at = verify_result


__all__ = [
    "REQUIRED_RESULT_FIELDS",
    "LocatorResult",
    "validate_locator_result",
    "ensure_valid_locator_result",
    "result_to_dict",
    "image_size",
    "parse_region",
    "expand_region",
    "bbox_distance",
    "BaseLocator",
]
