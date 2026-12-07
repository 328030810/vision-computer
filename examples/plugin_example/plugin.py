#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""example_plugin — a complete, minimal Vision Computer plugin.

Tools
-----
``text_stats``
    Count characters, words and lines. Pure function; read-only.

``screen_region_mean_color``
    Capture the screen through the injected ``ComputerInterface`` and return
    the mean RGB color of a region. Demonstrates the port-based plugin model.

Verification
------------
``text_stats`` is exercised by the plugin tests (VERIFIED). The screen tool is
real code but is **NOT VERIFIED** in the build environment because it has no
interactive desktop; it returns the real backend error instead of fabricating
a color.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageStat

from vision_computer.core.errors import PluginError
from vision_computer.plugins.base import BasePlugin, PluginTool
from vision_computer.plugins.manifest import Manifest

_SCHEMA_TEXT_STATS = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "ignore_empty_lines": {"type": "boolean"},
    },
    "required": ["text"],
    "additionalProperties": False,
}

_SCHEMA_REGION_COLOR = {
    "type": "object",
    "properties": {
        "x0": {"type": "number", "minimum": 0},
        "y0": {"type": "number", "minimum": 0},
        "x1": {"type": "number", "minimum": 0},
        "y1": {"type": "number", "minimum": 0},
    },
    "required": ["x0", "y0", "x1", "y1"],
    "additionalProperties": False,
}


class ExamplePlugin(BasePlugin):
    """Reference implementation of the Vision Computer plugin contract."""

    verification_status = (
        "PARTIALLY VERIFIED: text_stats is unit-tested; "
        "screen_region_mean_color NOT VERIFIED without an interactive desktop"
    )

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self.add_tool(PluginTool(
            name="text_stats",
            description="Count characters, words and lines in a string.",
            parameters=_SCHEMA_TEXT_STATS,
            handler=self.text_stats,
            read_only=True,
        ))
        self.add_tool(PluginTool(
            name="screen_region_mean_color",
            description=(
                "Capture the screen and return the mean RGB color of a "
                "rectangular region (screenshot pixels)."
            ),
            parameters=_SCHEMA_REGION_COLOR,
            handler=self.screen_region_mean_color,
            read_only=True,
        ))

    # ---- tools ---------------------------------------------------------
    def text_stats(self, text: str, ignore_empty_lines: bool = False) -> dict:
        """Return deterministic text statistics."""
        lines = str(text).splitlines()
        if ignore_empty_lines:
            lines = [line for line in lines if line.strip()]
        words = str(text).split()
        return {
            "characters": len(str(text)),
            "characters_no_spaces": len("".join(str(text).split())),
            "words": len(words),
            "lines": len(lines),
            "longest_word": max(words, key=len) if words else "",
        }

    def screen_region_mean_color(self, x0: float, y0: float,
                                 x1: float, y1: float) -> dict:
        """Mean RGB of a region of the current screenshot."""
        computer = self.require_computer()
        shot = computer.get_screenshot()
        image = getattr(shot, "image", None)
        if not isinstance(image, Image.Image):
            raise PluginError("the Computer did not return a PIL screenshot")

        left, right = sorted((float(x0), float(x1)))
        top, bottom = sorted((float(y0), float(y1)))
        width, height = image.size
        box = (
            max(0, min(width, int(round(left)))),
            max(0, min(height, int(round(top)))),
            max(0, min(width, int(round(right)))),
            max(0, min(height, int(round(bottom)))),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            raise PluginError(f"empty capture region after clamping: {box}")

        crop = image.crop(box).convert("RGB")
        mean = ImageStat.Stat(crop).mean
        rgb = [int(round(channel)) for channel in mean[:3]]
        return {
            "region": list(box),
            "rgb": rgb,
            "hex": "#{:02x}{:02x}{:02x}".format(*rgb),
            "pixels": crop.width * crop.height,
            "screenshot_version": getattr(shot, "version", None),
        }


PLUGIN = ExamplePlugin
