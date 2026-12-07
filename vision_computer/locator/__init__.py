#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""locator —— Locator implementations (independent from Computer backends).

Built-in locators
-----------------
* :class:`locator.image_locator.ImageLocator` — template matching (OpenCV with
  a pure-NumPy fallback, multi-scale 0.5x–1.5x).
* :class:`locator.region_locator.RegionLocator` — restrict any locator to an
  absolute or relative rectangle.
* :class:`locator.ocr_locator.OCRLocator` — Windows.Media.Ocr / Tesseract text
  location.
* :class:`locator.model_locator.ModelVisionLocator` — optional multimodal model
  localization (lazy provider SDK import; no key required to import).

None of these modules imports a Computer backend.  Locator results are
:class:`locator.base.LocatorResult` objects carrying bbox, center, confidence,
method, screenshot_version, timestamp, success and error.
"""
from __future__ import annotations

from vision_computer.interfaces.locator import LocatorInterface
from vision_computer.locator.base import (
    REQUIRED_RESULT_FIELDS,
    BaseLocator,
    LocatorResult,
    ensure_valid_locator_result,
    result_to_dict,
    validate_locator_result,
)
from vision_computer.locator.image_locator import DEFAULT_MULTI_SCALES, ImageLocator, MatchError
from vision_computer.locator.model_locator import ModelVisionLocator
from vision_computer.locator.ocr_locator import OCRLocator
from vision_computer.locator.region_locator import RegionLocator


def register_backends(registry=None):
    """Register the built-in locators in a LocatorRegistry (idempotent)."""
    from vision_computer.runtime.locator_registry import LocatorBackend, locator_registry

    registry = registry if registry is not None else locator_registry
    entries = [
        LocatorBackend("image", ImageLocator, priority=100,
                       metadata={"method": "template_match"}),
        LocatorBackend("region", RegionLocator, priority=50,
                       metadata={"method": "region"}),
        LocatorBackend("ocr", OCRLocator, priority=40,
                       metadata={"method": "ocr"}),
        LocatorBackend("model", ModelVisionLocator, priority=30,
                       metadata={"method": "model_vision"}),
    ]
    for entry in entries:
        if not registry.contains(entry.name):
            registry.register(entry)
    return registry


__all__ = [
    "LocatorInterface",
    "BaseLocator",
    "LocatorResult",
    "REQUIRED_RESULT_FIELDS",
    "validate_locator_result",
    "ensure_valid_locator_result",
    "result_to_dict",
    "ImageLocator",
    "DEFAULT_MULTI_SCALES",
    "RegionLocator",
    "OCRLocator",
    "ModelVisionLocator",
    "MatchError",
    "register_backends",
]
