#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the in-process Rust screenshot backend.

The production path is:

    WindowsComputer.get_screenshot()
        -> DesktopComputer._capture_primary()
        -> DesktopComputer._capture_with_rust()   (Windows only)
        -> vision_computer.computer.vc_screenshot_capture
           (PyO3 vc_screenshot .pyd, Phase 2 extension)

On macOS/Linux the same ``_capture_primary`` seam routes to
``_capture_with_mss()`` (the Python mss backend). Windows keeps the Rust
engine as its only screenshot path. The legacy ctypes DLL binding was
removed; :mod:`vision_computer.computer.rust_capture` now holds only the
shared ``Frame``/``Monitor`` types and error classes.

When this test process has the interactive logon token and DPI awareness the
engine requires, the capture test asserts on a real frame; in a restricted
(network logon) session it asserts that the engine returns a clear structured
error instead of silently falling back to a Python backend.
"""
from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_computer.computer import rust_capture  # noqa: E402
from vision_computer.computer.desktop import DesktopComputer  # noqa: E402
from vision_computer.computer.windows import WindowsComputer  # noqa: E402
from vision_computer.core.errors import ComputerError  # noqa: E402
from vision_computer.core.models import Screenshot  # noqa: E402

GET_BACKEND = "vision_computer.computer.vc_screenshot_capture.get_backend"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_monitor(index: int = 0, *, width: int = 4, height: int = 2,
                 primary: bool = True, origin: tuple[int, int] = (0, 0),
                 dpi: int = 96) -> rust_capture.Monitor:
    return rust_capture.Monitor(
        index=index, id=index + 1, origin_x=origin[0], origin_y=origin[1],
        width=width, height=height, dpi_x=dpi, dpi_y=dpi, is_primary=primary)


def make_bgra_frame(width: int = 4, height: int = 2, *,
                    origin: tuple[int, int] = (0, 0),
                    pixel_format: int = 0, stride: int | None = None) -> rust_capture.Frame:
    """A deterministic BGRA frame: red, green / blue, white in the corners."""
    pixels = [
        (0, 0, 255, 255),      # red   (B,G,R,A)
        (0, 255, 0, 255),      # green
        (255, 0, 0, 255),      # blue
        (255, 255, 255, 255),  # white
    ]
    row = b"".join(bytes(pixels[i % 4]) for i in range(width))
    data = row * height
    return rust_capture.Frame(
        width=width, height=height,
        stride=stride if stride is not None else width * 4,
        pixel_format=pixel_format, origin_x=origin[0], origin_y=origin[1],
        frame_id=7, timestamp_ns=123456789, capture_source=0, data=data)


class FakeRustBackend:
    """Test double for the Rust capture backend, not for engine logic."""

    def __init__(self, monitors, frame=None):
        self._monitors = list(monitors)
        self._frame = frame or make_bgra_frame()
        self.calls: list[tuple[int, tuple[int, int, int, int] | None]] = []
        self.backend_name = "fake"
        self.shutdown_called = False

    def monitors(self):
        return list(self._monitors)

    def capture(self, monitor_index, region=None):
        self.calls.append((int(monitor_index), region))
        frame = self._frame
        if region is not None:
            x, y, width, height = region
            row = b"\x00\x00\x00\x00" * width
            frame = rust_capture.Frame(
                width=width, height=height, stride=width * 4,
                pixel_format=frame.pixel_format, origin_x=x, origin_y=y,
                frame_id=frame.frame_id, timestamp_ns=frame.timestamp_ns,
                capture_source=1, data=row * height)
        return frame

    def shutdown(self):
        self.shutdown_called = True


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------

class RustFrameConversionTests(unittest.TestCase):
    def test_bgra_frame_converts_to_rgb_image(self):
        frame = make_bgra_frame()
        image = DesktopComputer._rust_frame_to_image(frame)
        self.assertEqual(image.size, (4, 2))
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(image.getpixel((1, 0)), (0, 255, 0))
        self.assertEqual(image.getpixel((2, 0)), (0, 0, 255))
        self.assertEqual(image.getpixel((3, 0)), (255, 255, 255))

    def test_strided_frame_is_decoded_correctly(self):
        # 2x1 image with one padding pixel of junk at the end of the row.
        data = bytes([0, 0, 255, 255]) * 2 + b"\xde\xad\xbe\xef"
        frame = rust_capture.Frame(
            width=2, height=1, stride=12, pixel_format=0,
            origin_x=0, origin_y=0, frame_id=1, timestamp_ns=1,
            capture_source=0, data=data)
        image = DesktopComputer._rust_frame_to_image(frame)
        self.assertEqual(image.size, (2, 1))
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))

    def test_unsupported_pixel_format_raises_computer_error(self):
        frame = make_bgra_frame()
        frame = rust_capture.Frame(
            width=frame.width, height=frame.height, stride=frame.stride,
            pixel_format=4, origin_x=0, origin_y=0, frame_id=frame.frame_id,
            timestamp_ns=frame.timestamp_ns, capture_source=0, data=frame.data)
        with self.assertRaises(ComputerError):
            DesktopComputer._rust_frame_to_image(frame)


# ---------------------------------------------------------------------------
# Capture chain
# ---------------------------------------------------------------------------

class RustCaptureChainTests(unittest.TestCase):
    def test_capture_with_rust_returns_image_and_geometry(self):
        monitor = make_monitor(width=4, height=2)
        backend = FakeRustBackend([monitor])
        computer = WindowsComputer(dry_run=True)
        with mock.patch.object(computer, "_input_size", return_value=(4, 2)), \
                mock.patch(GET_BACKEND, return_value=backend):
            image, info = computer._capture_with_rust(None)
        self.assertEqual(image.size, (4, 2))
        self.assertEqual(backend.calls, [(0, None)])
        self.assertEqual(info["capture_backend"], "rust-fake")
        self.assertEqual(info["raw_size"], (4, 2))
        self.assertEqual(info["screen_size"], (4.0, 2.0))
        self.assertEqual(info["origin"], (0.0, 0.0))
        self.assertEqual(info["monitor"]["index"], 1)

    def test_region_is_scaled_to_monitor_physical_pixels(self):
        # 3840x2160 physical monitor reported as a 1920x1080 input space.
        monitor = make_monitor(width=3840, height=2160)
        backend = FakeRustBackend([monitor])
        computer = WindowsComputer(dry_run=True)
        with mock.patch.object(computer, "_input_size", return_value=(1920, 1080)), \
                mock.patch(GET_BACKEND, return_value=backend):
            image, info = computer._capture_with_rust((10, 20, 110, 70))
        self.assertEqual(image.size, (200, 100))
        self.assertEqual(backend.calls, [(0, (20, 40, 200, 100))])
        self.assertEqual(info["origin"], (10.0, 20.0))
        self.assertEqual(info["screen_size"], (100.0, 50.0))
        self.assertEqual(info["dpi_scale"], 2.0)

    def test_get_screenshot_returns_screenshot_from_rust_path(self):
        monitor = make_monitor(width=4, height=2)
        backend = FakeRustBackend([monitor])
        computer = WindowsComputer(dry_run=True)
        with mock.patch.object(computer, "_input_size", return_value=(4, 2)), \
                mock.patch(GET_BACKEND, return_value=backend):
            shot = computer.get_screenshot()
        self.assertIsInstance(shot, Screenshot)
        self.assertEqual((shot.width, shot.height), (4, 2))
        self.assertEqual(shot.metadata["capture_backend"], "rust-fake")
        self.assertEqual(shot.metadata["raw_size"], [4, 2])

    def test_capture_primary_on_windows_never_falls_back_to_python(self):
        computer = WindowsComputer(dry_run=True)
        backend = FakeRustBackend([make_monitor()])
        with mock.patch("vision_computer.computer.desktop.IS_WIN", True), \
                mock.patch(GET_BACKEND, return_value=backend), \
                mock.patch.object(computer, "_input_size", return_value=(4, 2)):
            image, _ = computer._capture_primary(None)
        self.assertEqual(image.size, (4, 2))

        # A Rust failure propagates; no Python backend is invoked on Windows.
        with mock.patch("vision_computer.computer.desktop.IS_WIN", True), \
                mock.patch.object(computer, "_capture_with_rust",
                                  side_effect=ComputerError("rust down")) as rust, \
                mock.patch.object(computer, "_capture_with_mss") as mss, \
                mock.patch.object(computer, "_capture_with_imagegrab") as grab:
            with self.assertRaises(ComputerError):
                computer._capture_primary(None)
        rust.assert_called_once()
        mss.assert_not_called()
        grab.assert_not_called()


# ---------------------------------------------------------------------------
# Disabled Python backends
# ---------------------------------------------------------------------------

class PythonBackendsDisabledTests(unittest.TestCase):
    def setUp(self):
        self.computer = WindowsComputer(dry_run=True)

    def test_python_capture_methods_raise_not_implemented(self):
        for name in ("_capture_with_imagegrab", "_capture_with_dxcam",
                     "_capture_with_dxgi"):
            with self.subTest(backend=name):
                method = getattr(self.computer, name)
                with self.assertRaises(NotImplementedError):
                    method(None)

    def test_capture_primary_source_branches_on_platform(self):
        source = inspect.getsource(DesktopComputer._capture_primary)
        self.assertIn("IS_WIN", source)
        self.assertIn("_capture_with_rust", source)
        self.assertIn("_capture_with_mss", source)
        for disabled in ("_capture_with_imagegrab", "_capture_with_dxcam",
                         "_capture_with_dxgi"):
            self.assertNotIn(disabled, source)
        self.assertNotIn("for name, capture", source)


# ---------------------------------------------------------------------------
# Real engine (environment dependent)
# ---------------------------------------------------------------------------

class RealRustEngineTests(unittest.TestCase):
    def test_real_capture_or_clear_engine_error(self):
        """Session 1: returns a real frame. Restricted session: clear error."""
        computer = WindowsComputer(dry_run=True)
        try:
            shot = computer.get_screenshot()
        except ComputerError as exc:
            message = str(exc)
            self.assertIn("Rust screenshot", message)
            self.assertNotIn("mss", message.lower())
            raise unittest.SkipTest(
                "Rust engine cannot capture in this non-interactive session: "
                + message.splitlines()[0][:300])
        self.assertIsInstance(shot, Screenshot)
        self.assertGreater(shot.width, 0)
        self.assertGreater(shot.height, 0)
        self.assertEqual(shot.metadata["capture_backend"].split("-")[0], "rust")
        self.assertIsNotNone(shot.image)

    def test_real_monitor_enumeration_or_clear_engine_error(self):
        computer = WindowsComputer(dry_run=True)
        try:
            # Call the base implementation directly: WindowsComputer overrides
            # list_monitors with native enumeration, which would not exercise
            # the Rust engine.
            monitors = DesktopComputer.list_monitors(computer)
        except ComputerError as exc:
            raise unittest.SkipTest(
                "Rust engine cannot enumerate monitors in this session: "
                + str(exc)[:300])
        self.assertTrue(monitors)
        self.assertTrue(any(monitor["is_primary"] for monitor in monitors))


if __name__ == "__main__":
    unittest.main(verbosity=2)
