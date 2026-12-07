#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared types for the Rust screenshot backend.

The legacy ctypes DLL loader that used to live here was removed together with
its ``native`` build tree.  The only runtime capture path is the in-process
PyO3 extension ``vc_screenshot`` wrapped by
:mod:`vision_computer.computer.vc_screenshot_capture`.

This module is kept because several modules and tests share these plain
dataclasses and error classes.  Do not add loader code back here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class RustBackendUnavailable(RuntimeError):
    """The Rust screenshot backend is missing or cannot be used."""


class RustCaptureError(RuntimeError):
    """A call into the Rust screenshot engine failed."""

    def __init__(self, message: str, *, code: int = 1, backend: str = ""):
        self.code = int(code)
        self.backend = backend
        suffix = f" (backend {backend})" if backend else ""
        super().__init__(f"{message}{suffix}")


@dataclass(frozen=True)
class Monitor:
    """One physical monitor reported by the Rust engine."""

    index: int  # 0-based
    id: int
    origin_x: int
    origin_y: int
    width: int
    height: int
    dpi_x: int
    dpi_y: int
    is_primary: bool

    @property
    def scale_x(self) -> float:
        return float(self.dpi_x) / 96.0 if self.dpi_x else 1.0

    @property
    def scale_y(self) -> float:
        return float(self.dpi_y) / 96.0 if self.dpi_y else 1.0

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return (self.origin_x, self.origin_y, self.width, self.height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "id": self.id,
            "left": self.origin_x,
            "top": self.origin_y,
            "width": self.width,
            "height": self.height,
            "dpi_x": self.dpi_x,
            "dpi_y": self.dpi_y,
            "scale": [self.scale_x, self.scale_y],
            "is_primary": self.is_primary,
        }


@dataclass(frozen=True)
class Frame:
    """Pixel data and metadata returned by the Rust engine."""

    width: int
    height: int
    stride: int
    pixel_format: int  # 0 BGRA8, 1 RGBA8, 2 BGR8, 3 RGB8, 4 RGBA16F
    origin_x: int
    origin_y: int
    frame_id: int
    timestamp_ns: int
    capture_source: int
    data: bytes

    @property
    def size(self) -> tuple[int, int]:
        return (self.width, self.height)


__all__ = [
    "Frame", "Monitor", "RustBackendUnavailable", "RustCaptureError",
]
