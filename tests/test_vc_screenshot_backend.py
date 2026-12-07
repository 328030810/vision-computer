#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the VC-side PyO3 screenshot adapter.

These tests use a fake ``vc_screenshot`` module (not a fake engine): the
adapter logic - frame conversion, region cropping, resident-session reuse,
action/frame correlation, explicit errors and the post-action attachment into
the existing Agent tool result - is exercised without needing an interactive
desktop.  Real-engine capture is covered by ``tools/verify_phase3_integration.py``
under the interactive scheduled task and by the real tests in
``test_rust_backend.py`` when an interactive session is available.
"""
from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image

import vision_computer.computer.vc_screenshot_capture as vc
from vision_computer.computer.rust_capture import (
    Frame,
    RustBackendUnavailable,
    RustCaptureError,
)
from vision_computer.core.models import ToolResult


# ---------------------------------------------------------------------------
# Fake vc_screenshot module
# ---------------------------------------------------------------------------

class FakeScreenshotError(Exception):
    pass


class FakeCaptureError(FakeScreenshotError):
    pass


class FakeWindowError(FakeScreenshotError):
    pass


class FakeFrameTimeoutError(FakeScreenshotError):
    pass


def _bgra_rows(width: int = 4, height: int = 2) -> bytes:
    pixels = [(0, 0, 255, 255), (0, 255, 0, 255), (255, 0, 0, 255), (255, 255, 255, 255)]
    row = b"".join(bytes(pixels[i % 4]) for i in range(width))
    return row * height


class FakeNativeFrame:
    def __init__(self, *, width=4, height=2, stride=None, origin=(0, 0),
                 frame_id=7, timestamp_ns=123, monitor_id=42,
                 pixel_format="bgra8", capture_source="monitor_output",
                 window_id=None):
        self.width = width
        self.height = height
        self.stride = stride if stride is not None else width * 4
        self.origin_x, self.origin_y = origin
        self.frame_id = frame_id
        self.timestamp_ns = timestamp_ns
        self.monitor_id = monitor_id
        self.pixel_format = pixel_format
        self.capture_source = capture_source
        self.window_id = window_id
        self._data = _bgra_rows(width, height)

    def to_bytes(self):
        return self._data


class FakeActionFrame:
    def __init__(self, action_id, frame_id=9, baseline_frame_id=3):
        self.frame = FakeNativeFrame(frame_id=frame_id)
        self.action_id = action_id
        self.action_type = "left_click"
        self.baseline_frame_id = baseline_frame_id
        self.frame_id = frame_id
        self.frame_captured_at_ns = 2_000_000
        self.frame_received_at_ns = 2_100_000
        self.latency_ms = 12.5
        self.wait_duration_ms = 4.5
        self.capture_source = "monitor_output"
        self.window_id = None
        self.region = (0, 0, 4, 2)


class FakeSession:
    def __init__(self, *, action_frame=None, wait_error=None, latest=None):
        self.notified: list[tuple[int, int | None]] = []
        self.waited: list[tuple[int, int | None]] = []
        self.stopped = False
        self._action_frame = action_frame
        self._wait_error = wait_error
        self._latest = latest or FakeNativeFrame()

    def get_latest_frame(self):
        return self._latest

    def notify_action_completed(self, action_id, target_id=None):
        self.notified.append((int(action_id), target_id))

    def wait_action_frame(self, action_id, timeout_ms=None):
        self.waited.append((int(action_id), timeout_ms))
        if self._wait_error is not None:
            raise self._wait_error
        return self._action_frame or FakeActionFrame(action_id)

    def stop(self):
        self.stopped = True


class FakeEngine:
    def __init__(self):
        self.desktop_calls: list[dict] = []
        self.window_calls: list[tuple[int, str, dict]] = []
        self.desktop_session = FakeSession()
        self.window_session = FakeSession(
            latest=FakeNativeFrame(capture_source="window_surface", window_id=77,
                                   width=8, height=6, origin=(100, 200)))
        self.closed = False

    def start_desktop_capture(self, options=None):
        self.desktop_calls.append(dict(options or {}))
        return self.desktop_session

    def start_window_capture(self, hwnd, mode, options=None):
        self.window_calls.append((int(hwnd), str(mode), dict(options or {})))
        return self.window_session

    def close(self):
        self.closed = True


def fake_vc_module(engine):
    return SimpleNamespace(
        create_engine=lambda options=None: engine,
        ScreenshotError=FakeScreenshotError,
        CaptureError=FakeCaptureError,
        WindowError=FakeWindowError,
        FrameTimeoutError=FakeFrameTimeoutError,
    )


class AdapterTestBase(unittest.TestCase):
    def setUp(self):
        vc.reset_backend()
        self.engine = FakeEngine()
        self._patch = mock.patch.object(
            vc, "_vc", fake_vc_module(self.engine), create=True)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(vc.reset_backend)

    def make_backend(self, **kwargs):
        return vc.VcScreenshotBackend(**kwargs)


# ---------------------------------------------------------------------------
# Frame conversion / cropping
# ---------------------------------------------------------------------------

class FrameConversionTests(AdapterTestBase):
    def test_bgra_frame_converts_to_numeric_frame_and_rgb_image(self):
        frame = vc.frame_from_native(FakeNativeFrame())
        self.assertEqual(frame.width, 4)
        self.assertEqual(frame.height, 2)
        self.assertEqual(frame.stride, 16)
        self.assertEqual(frame.pixel_format, 0)
        self.assertEqual(frame.frame_id, 7)
        self.assertEqual(frame.capture_source, 0)
        image = vc.frame_to_image(frame)
        self.assertEqual(image.size, (4, 2))
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(image.getpixel((1, 0)), (0, 255, 0))

    def test_unsupported_pixel_format_is_a_structured_error(self):
        with self.assertRaises(RustCaptureError) as ctx:
            vc.frame_from_native(FakeNativeFrame(pixel_format="mono16"))
        self.assertIn("unsupported pixel format", str(ctx.exception))
        # A known-but-not-decodable engine format is rejected at decode time.
        float_frame = vc.frame_from_native(
            FakeNativeFrame(pixel_format="r16g16b16a16_float"))
        with self.assertRaises(RustCaptureError):
            vc.frame_to_image(float_frame)

    def test_crop_frame_keeps_exact_pixels_and_metadata(self):
        frame = vc.frame_from_native(FakeNativeFrame())
        cropped = vc.crop_frame(frame, (1, 0, 2, 2))
        self.assertEqual((cropped.width, cropped.height), (2, 2))
        self.assertEqual(cropped.stride, 8)
        self.assertEqual(cropped.pixel_format, 0)
        self.assertEqual((cropped.origin_x, cropped.origin_y), (1, 0))
        self.assertEqual(cropped.frame_id, frame.frame_id)
        image = vc.frame_to_image(cropped)
        self.assertEqual(image.size, (2, 2))
        self.assertEqual(image.getpixel((0, 0)), (0, 255, 0))
        self.assertEqual(image.getpixel((1, 0)), (0, 0, 255))

    def test_crop_outside_frame_is_rejected(self):
        frame = vc.frame_from_native(FakeNativeFrame())
        with self.assertRaises(RustCaptureError):
            vc.crop_frame(frame, (3, 1, 4, 4))


# ---------------------------------------------------------------------------
# Resident session / capture
# ---------------------------------------------------------------------------

class CaptureSessionTests(AdapterTestBase):
    def test_one_desktop_session_is_reused(self):
        backend = self.make_backend()
        first = backend.capture(0)
        second = backend.capture(0, region=(0, 0, 2, 2))
        self.assertEqual(first.width, 4)
        self.assertEqual(second.width, 2)
        self.assertEqual(len(self.engine.desktop_calls), 1)
        options = self.engine.desktop_calls[0]
        self.assertEqual(options["freshness"], "post_action_capture")
        self.assertEqual(options["target_fps"], 30)

    def test_monitors_are_derived_from_the_resident_frame(self):
        backend = self.make_backend()
        monitors = backend.monitors()
        self.assertEqual(len(monitors), 1)
        monitor = monitors[0]
        self.assertEqual(monitor.index, 0)
        self.assertEqual(monitor.id, 42)
        self.assertEqual((monitor.width, monitor.height), (4, 2))
        self.assertTrue(monitor.is_primary)
        self.assertEqual(backend.primary_monitor(), monitor)
        self.assertEqual(len(self.engine.desktop_calls), 1)

    def test_non_primary_monitor_index_is_rejected(self):
        backend = self.make_backend()
        with self.assertRaises(RustCaptureError) as ctx:
            backend.capture(1)
        self.assertIn("out of range", str(ctx.exception))

    def test_close_stops_sessions_and_rejects_later_capture(self):
        backend = self.make_backend()
        backend.capture(0)
        backend.close()
        self.assertTrue(self.engine.desktop_session.stopped)
        self.assertTrue(self.engine.closed)
        with self.assertRaises(RustBackendUnavailable):
            backend.capture(0)
        backend.close()  # idempotent


# ---------------------------------------------------------------------------
# Post-action correlation
# ---------------------------------------------------------------------------

class PostActionTests(AdapterTestBase):
    def test_action_ids_are_unique_and_paired_with_waits(self):
        backend = self.make_backend()
        first = backend.capture_after_action()
        second = backend.capture_after_action()
        self.assertEqual(first.action_id, 1)
        self.assertEqual(second.action_id, 2)
        self.assertEqual(self.engine.desktop_session.notified, [(1, None), (2, None)])
        self.assertEqual(self.engine.desktop_session.waited, [(1, None), (2, None)])
        self.assertEqual(first.frame_id, 9)
        self.assertEqual(first.baseline_frame_id, 3)
        self.assertEqual(first.correlation()["action_id"], 1)
        self.assertEqual(first.correlation()["frame_id"], 9)
        self.assertIsInstance(first.image, Image.Image)
        self.assertEqual(first.image.size, (4, 2))

    def test_explicit_action_id_is_honoured(self):
        backend = self.make_backend()
        result = backend.capture_after_action(action_id=500)
        self.assertEqual(result.action_id, 500)
        self.assertEqual(self.engine.desktop_session.notified, [(500, None)])

    def test_timeout_is_reported_explicitly_and_keeps_the_ticket_consumed(self):
        self.engine.desktop_session = FakeSession(
            wait_error=FakeFrameTimeoutError("no post-action frame within 2000 ms"))
        backend = self.make_backend()
        with self.assertRaises(RustCaptureError) as ctx:
            backend.capture_after_action(timeout_ms=2000)
        self.assertEqual(ctx.exception.code, 5)
        self.assertIn("timed out", str(ctx.exception))
        self.assertIn("no post-action frame", str(ctx.exception))
        self.assertEqual(self.engine.desktop_session.notified, [(1, None)])
        self.assertEqual(self.engine.desktop_session.waited, [(1, 2000)])

    def test_window_capture_uses_hwnd_and_mode(self):
        backend = self.make_backend()
        result = backend.capture_window(1234, "full_window")
        self.assertEqual(self.engine.window_calls[0][:2], (1234, "full_window"))
        self.assertEqual(result.capture_source, "window_surface")
        self.assertEqual(result.window_id, 77)
        self.assertEqual(result.frame.width, 8)
        self.assertEqual(result.metadata()["hwnd"], 1234)
        self.assertEqual(self.engine.window_calls[0][2]["freshness"],
                         "post_action_capture")
        # Same target reuses the session; a different target replaces it.
        backend.capture_window(1234, "full_window")
        self.assertEqual(len(self.engine.window_calls), 1)
        backend.capture_window(4321, "client_area")
        self.assertTrue(self.engine.window_session.stopped)
        self.assertEqual(len(self.engine.window_calls), 2)


# ---------------------------------------------------------------------------
# Import failure
# ---------------------------------------------------------------------------

class ImportFailureTests(unittest.TestCase):
    def test_missing_extension_is_a_structured_unavailable_error(self):
        with mock.patch.object(vc, "_vc", None, create=True), \
                mock.patch.object(vc, "_VC_IMPORT_ERROR",
                                  ImportError("No module named 'vc_screenshot'"),
                                  create=True):
            with self.assertRaises(RustBackendUnavailable) as ctx:
                vc.VcScreenshotBackend()
        message = str(ctx.exception)
        self.assertIn("vc_screenshot PyO3 extension is not importable", message)
        self.assertIn("Install the Phase 2 wheel", message)


class WindowsPythonVersionGuardTests(unittest.TestCase):
    """Python < 3.12 on Windows must fail with a plain, actionable message."""

    def test_windows_below_3_12_raises_clear_error(self):
        with self.assertRaises(RustBackendUnavailable) as ctx:
            vc._check_windows_python("win32", (3, 11, 9, "final", 0))
        self.assertEqual(
            str(ctx.exception),
            "Windows screen capture requires Python 3.12 or newer; "
            "this interpreter is Python 3.11.9. "
            "Install Python 3.12+ and reinstall with: "
            "pip install vision-computer --find-links dist",
        )

    def test_windows_3_12_and_newer_is_allowed(self):
        vc._check_windows_python("win32", (3, 12, 0, "final", 0))
        vc._check_windows_python("win32", (3, 13, 1, "final", 0))

    def test_other_platforms_are_unaffected_on_old_python(self):
        vc._check_windows_python("linux", (3, 9, 18, "final", 0))
        vc._check_windows_python("darwin", (3, 10, 0, "final", 0))


# ---------------------------------------------------------------------------
# Agent tool result attachment
# ---------------------------------------------------------------------------

class _FakeScreen:
    def __init__(self):
        self.version = 4
        self.adopted = None

    def adopt_captured_image(self, image):
        self.adopted = image
        self.version += 1
        return image

    @staticmethod
    def encode_b64(image):
        return "ZmFrZQ==", "image/jpeg"


def _bare_tools(screen):
    from computer_tools import ComputerTools

    tools = object.__new__(ComputerTools)
    tools.screen = screen
    tools.ex = SimpleNamespace(dry_run=False)
    tools._computer = object()
    tools._seen = None
    return tools


@unittest.skipUnless(sys.platform.startswith("win"), "Windows-only integration")
class ToolAttachmentTests(AdapterTestBase):
    def test_post_action_frame_is_attached_to_the_existing_tool_result(self):
        screen = _FakeScreen()
        tools = _bare_tools(screen)
        with mock.patch.object(vc, "get_backend",
                               return_value=self.make_backend()) as backend:
            result = ToolResult("click at (10,10) done.")
            tools._attach_post_action_frame("click", result)
        backend.assert_called_once()
        self.assertEqual(len(result.images), 1)
        self.assertEqual(result.images[0], ("ZmFrZQ==", "image/jpeg"))
        self.assertIn("Post-action screenshot attached", result.text)
        self.assertIn("action_id=1", result.text)
        self.assertIn("frame_id=9", result.text)
        self.assertEqual(result.data["screenshot"]["action_id"], 1)
        self.assertEqual(result.data["screenshot"]["frame_id"], 9)
        self.assertEqual(result.data["screenshot"]["tool"], "click")
        self.assertEqual(screen.version, 5)
        self.assertIs(tools._seen, screen.adopted)

    def test_screenshot_failure_keeps_the_action_result_and_is_explicit(self):
        screen = _FakeScreen()
        tools = _bare_tools(screen)
        failure = RustCaptureError("post-action frame timed out", code=5)
        with mock.patch.object(vc, "get_backend", side_effect=failure):
            result = ToolResult("click at (10,10) done.")
            tools._attach_post_action_frame("click", result)
        self.assertFalse(result.is_error)
        self.assertEqual(result.images, [])
        self.assertIn("Post-action screenshot unavailable", result.text)
        self.assertIn("timed out", result.text)
        self.assertEqual(result.data["screenshot_error"],
                         f"RustCaptureError: {failure}")
        self.assertEqual(screen.version, 4)

    def test_run_rules_with_an_existing_image_is_not_double_attached(self):
        screen = _FakeScreen()
        tools = _bare_tools(screen)
        result = ToolResult("run_rules finished.", [("x", "image/jpeg")])
        with mock.patch.object(vc, "get_backend") as backend:
            tools._attach_post_action_frame("run_rules", result)
        backend.assert_not_called()
        self.assertEqual(len(result.images), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
