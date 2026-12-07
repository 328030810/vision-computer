#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""locator.region_locator —— region-constrained Locator.

A RegionLocator wraps another Locator (template matching by default) and
restricts every lookup to a rectangle.  Regions can be expressed in absolute
screenshot pixels::

    RegionLocator(ImageLocator(), region=(140, 100, 220, 160))

or in relative coordinates (0.0–1.0)::

    RegionLocator(ImageLocator(), region=(0.25, 0.20, 0.75, 0.70))

A per-call region is intersected with the locator's default region.  Results
always use full-screenshot coordinates — the offset is handled by the inner
locator, and the wrapper never moves it.
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable

from vision_computer.core.errors import LocatorError
from vision_computer.core.models import BBox, LocateResult, VerifyResult, WaitResult
from vision_computer.interfaces.locator import LocatorInterface
from vision_computer.locator.base import BaseLocator, image_size, parse_region
from vision_computer.locator.image_locator import ImageLocator


class RegionLocator(BaseLocator):
    """Restrict an inner Locator to a default region.

    ``relative`` forces the interpretation of the default region: ``True``
    scales 0..1 values to the image; ``False`` treats them as pixels; ``None``
    (default) auto-detects relative regions when *all* values lie in 0..1.
    Per-call regions use the same auto-detection (a dict may carry an explicit
    ``"relative": true/false`` flag).
    """

    def __init__(self, locator: LocatorInterface | None = None,
                 region: Any = None, *,
                 relative: bool | None = None,
                 template_dir: str | os.PathLike[str] = "templates"):
        super().__init__("region", "region")
        self._inner = locator if locator is not None else ImageLocator(template_dir)
        self.region = region
        self.relative = None if relative is None else bool(relative)
        if region is not None and not isinstance(region, (tuple, list, dict)):
            raise LocatorError("region must be a 4-item sequence or a mapping")

    @property
    def inner(self) -> LocatorInterface:
        return self._inner

    @property
    def method(self) -> str:
        return f"region({self._inner.method})"

    @property
    def available(self) -> bool:
        return super().available and bool(getattr(self._inner, "available", True))

    # ---- region composition -------------------------------------------
    def resolve_region(self, image: Any, region: Any = None,
                       *, relative: bool | None = None) -> tuple[float, float, float, float]:
        """Resolve ``region`` (default: this locator's region) to absolute pixels."""
        raw, _version = self.split_image(image)
        size = image_size(raw)
        spec = self.region if region is None else region
        if spec is None:
            raise LocatorError("no region configured")
        resolved = parse_region(spec, size, relative=relative)
        assert resolved is not None
        return resolved

    def _combined(self, image: Any, region: Any = None
                  ) -> tuple[float, float, float, float] | None:
        raw, _version = self.split_image(image)
        size = image_size(raw)
        default = (parse_region(self.region, size, relative=self.relative)
                   if self.region is not None else None)
        extra = parse_region(region, size) if region is not None else None
        if default is None:
            return extra
        if extra is None:
            return default
        first = BBox.from_xyxy(*default)
        second = BBox.from_xyxy(*extra)
        overlap = first.intersect(second)
        if overlap is None or overlap.area <= 0:
            raise LocatorError(
                f"region {tuple(region)!r} does not overlap the locator region {self.region!r}"
            )
        return overlap.as_xyxy()

    # ---- LocatorInterface ---------------------------------------------
    def locate(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None,
               **kwargs: Any) -> LocateResult:
        combined = self._combined(image, region)
        return self._inner.locate(image, template, threshold=threshold, region=combined,
                                  scale=scale, screenshot_version=screenshot_version, **kwargs)

    def locate_all(self, image: Any, template: Any, *, threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   max_results: int = 10,
                   screenshot_version: int | None = None,
                   **kwargs: Any) -> list[LocateResult]:
        combined = self._combined(image, region)
        return self._inner.locate_all(image, template, threshold=threshold,
                                      region=combined, scale=scale,
                                      max_results=max_results,
                                      screenshot_version=screenshot_version, **kwargs)

    def wait_until(self, capture: Callable[[], Any], template: Any, *, timeout: float = 10.0,
                   threshold: float = 0.85,
                   region: tuple[float, float, float, float] | None = None,
                   scale: tuple[float, float] | float | None = None,
                   present: bool = True, poll: float = 0.1,
                   screenshot_version: int | None = None,
                   should_stop: Callable[[], bool] | None = None) -> WaitResult:
        """Like ``BaseLocator.wait_until`` but resolves relative regions per frame."""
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
            combined = self._combined(frame, region)
            last = self._inner.locate(frame, prepared, threshold=threshold, region=combined,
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

    def verify(self, image: Any, template: Any, *, threshold: float = 0.85,
               region: tuple[float, float, float, float] | None = None,
               scale: tuple[float, float] | float | None = None,
               screenshot_version: int | None = None,
               expected_present: bool = True) -> VerifyResult:
        combined = self._combined(image, region)
        return self._inner.verify(image, template, threshold=threshold, region=combined,
                                  scale=scale, screenshot_version=screenshot_version,
                                  expected_present=expected_present)

    def load_template(self, path: Any, default_recorded_size: Any = None) -> tuple[Any, Any]:
        return self._inner.load_template(path, default_recorded_size)

    def _prepare_template(self, template: Any) -> Any:
        prepare = getattr(self._inner, "_prepare_template", None)
        return prepare(template) if callable(prepare) else template


__all__ = ["RegionLocator"]
