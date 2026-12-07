#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Platform routing tests for the screenshot capture seam.

``DesktopComputer._capture_primary`` must send Windows captures to the
in-process Rust engine only, and macOS/Linux captures to the Python mss
backend (there is no Rust engine on those platforms).
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_computer.computer.windows import WindowsComputer  # noqa: E402

DESKTOP = "vision_computer.computer.desktop"


class FakeMssShot:
    """Minimal ``mss.screenshot.ScreenShot`` stand-in: size + BGRA bytes."""

    def __init__(self, width: int, height: int):
        self.size = (width, height)
        pixels = [(0, 0, 255, 255), (0, 255, 0, 255),
                  (255, 0, 0, 255), (255, 255, 255, 255)]
        row = b"".join(bytes(pixels[i % 4]) for i in range(width))
        self.bgra = row * height


class FakeMssSession:
    """Test double for an mss capture session (context manager + grab)."""

    def __init__(self, monitors):
        self.monitors = list(monitors)
        self.grabbed: list[dict[str, int]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def grab(self, box):
        self.grabbed.append(dict(box))
        return FakeMssShot(int(box["width"]), int(box["height"]))


class CapturePlatformRoutingTests(unittest.TestCase):
    def setUp(self):
        self.computer = WindowsComputer(dry_run=True)

    def test_capture_primary_uses_rust_on_windows(self):
        expected = (mock.sentinel.image, {"capture_backend": "rust"})
        with mock.patch(f"{DESKTOP}.IS_WIN", True), \
                mock.patch.object(self.computer, "_capture_with_rust",
                                  return_value=expected) as rust, \
                mock.patch.object(self.computer, "_capture_with_mss") as mss:
            result = self.computer._capture_primary(None)
        self.assertIs(result, expected)
        rust.assert_called_once_with(None, None)
        mss.assert_not_called()

    def test_capture_primary_uses_mss_on_non_windows(self):
        expected = (mock.sentinel.image, {"capture_backend": "mss"})
        with mock.patch(f"{DESKTOP}.IS_WIN", False), \
                mock.patch.object(self.computer, "_capture_with_rust") as rust, \
                mock.patch.object(self.computer, "_capture_with_mss",
                                  return_value=expected) as mss:
            result = self.computer._capture_primary((1, 2, 3, 4), 2)
        self.assertIs(result, expected)
        mss.assert_called_once_with((1, 2, 3, 4), 2)
        rust.assert_not_called()


class MssCaptureTests(unittest.TestCase):
    def setUp(self):
        self.computer = WindowsComputer(dry_run=True)

    def test_capture_with_mss_returns_image_and_geometry(self):
        monitors = [
            {"left": 0, "top": 0, "width": 1, "height": 1},  # mss virtual screen
            {"left": 0, "top": 0, "width": 4, "height": 2},
        ]
        session = FakeMssSession(monitors)
        with mock.patch(f"{DESKTOP}.new_mss_session", return_value=session), \
                mock.patch.object(self.computer, "_input_size",
                                  return_value=(4, 2)):
            image, info = self.computer._capture_with_mss(None)

        self.assertEqual(image.size, (4, 2))
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(session.grabbed,
                         [{"left": 0, "top": 0, "width": 4, "height": 2}])
        self.assertEqual(info["capture_backend"], "mss")
        self.assertEqual(info["raw_size"], (4, 2))
        self.assertEqual(info["screen_size"], (4.0, 2.0))
        self.assertEqual(info["origin"], (0.0, 0.0))
        self.assertEqual(info["monitor"]["index"], 1)
        self.assertEqual(info["monitor_count"], 1)
        self.assertEqual(info["rotation"], 0)

    def test_capture_with_mss_region_scales_to_physical_pixels(self):
        # 3840x2160 physical monitor exposed as a 1920x1080 input space.
        monitors = [
            {"left": 0, "top": 0, "width": 1, "height": 1},
            {"left": 0, "top": 0, "width": 3840, "height": 2160},
        ]
        session = FakeMssSession(monitors)
        with mock.patch(f"{DESKTOP}.new_mss_session", return_value=session), \
                mock.patch.object(self.computer, "_input_size",
                                  return_value=(1920, 1080)):
            image, info = self.computer._capture_with_mss((10, 20, 110, 70))

        self.assertEqual(image.size, (200, 100))
        self.assertEqual(session.grabbed,
                         [{"left": 20, "top": 40, "width": 200, "height": 100}])
        self.assertEqual(info["origin"], (10.0, 20.0))
        self.assertEqual(info["screen_size"], (100.0, 50.0))
        self.assertEqual(info["dpi_scale"], 2.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
