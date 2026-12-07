"""Real-desktop Python 3.12 tests.

These tests require an interactive logon token (console Session 1). Run them
through ``run_phase2_real_tests.ps1`` via the ScreenshotPhase2PythonTests
scheduled task, not from a Session-0 service shell: Windows screen-capture
APIs return E_ACCESSDENIED and the process DPI context cannot be upgraded
under a network logon token.
"""

import os
import threading
import time
import unittest

import vc_screenshot


def _window_title() -> str:
    return os.environ.get("VC_PHASE2_WINDOW_TITLE", "")


class RealCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = vc_screenshot.create_engine()

    @classmethod
    def tearDownClass(cls):
        cls.engine.close()

    def test_01_desktop_capture_returns_a_real_frame(self):
        session = self.engine.start_desktop_capture()
        try:
            frame = session.get_latest_frame()
            self.assertIsNotNone(frame, "desktop capture produced no first frame")
            self.assertGreater(frame.width, 0)
            self.assertGreater(frame.height, 0)
            self.assertEqual(frame.pixel_format, "bgra8")
            self.assertEqual(frame.capture_source, "monitor_output")
            self.assertGreaterEqual(frame.stride, frame.width * 4)
            self.assertEqual(frame.nbytes, frame.stride * frame.height)
            self.assertEqual(len(frame.to_bytes()), frame.nbytes)
            # The backend timestamp uses the process monotonic clock, whose
            # first call can legitimately return 0 ns. The frame id is the
            # engine-assigned invariant that must be positive.
            self.assertGreater(frame.frame_id, 0)
            self.assertGreaterEqual(frame.timestamp_ns, 0)

            newer = session.wait_next_frame(frame.frame_id, timeout_ms=2000)
            self.assertGreater(newer.frame_id, frame.frame_id)
            self.assertEqual(newer.width, frame.width)
            self.assertEqual(newer.height, frame.height)

            print(f"REAL_DESKTOP_FRAME {frame.width}x{frame.height} {frame.pixel_format}")
        finally:
            session.stop()
            # stop() is idempotent.
            session.stop()

    def test_02_post_action_frame_is_correlated_and_post_action(self):
        session = self.engine.start_desktop_capture()
        try:
            before = session.get_latest_frame()
            self.assertIsNotNone(before)
            action_id = 1001
            session.notify_action_completed(action_id)
            result = session.wait_action_frame(action_id, timeout_ms=3000)

            self.assertEqual(result.action_id, action_id)
            self.assertEqual(result.action_type, "other")
            self.assertIsNotNone(result.baseline_frame_id)
            self.assertGreater(result.frame_id, result.baseline_frame_id)
            self.assertGreater(result.frame_id, before.frame_id)
            self.assertGreater(result.frame_captured_at_ns, 0)
            self.assertGreaterEqual(result.frame_received_at_ns, result.frame_captured_at_ns)
            self.assertGreaterEqual(result.latency_ms, 0.0)
            self.assertGreaterEqual(result.wait_duration_ms, 0.0)
            self.assertEqual(result.frame.width, before.width)
            self.assertEqual(result.frame.height, before.height)
            self.assertEqual(len(result.frame.to_bytes()), result.frame.nbytes)
            self.assertEqual(result.capture_source, "monitor_output")
            print(
                "ACTION_FRAME "
                f"action={result.action_id} baseline={result.baseline_frame_id} "
                f"frame={result.frame_id} captured_at_ns={result.frame_captured_at_ns} "
                f"latency_ms={result.latency_ms:.2f}"
            )
        finally:
            session.stop()

    def test_03_action_ids_are_strictly_correlated(self):
        session = self.engine.start_desktop_capture()
        try:
            self.assertIsNotNone(session.get_latest_frame())

            with self.assertRaises(vc_screenshot.ScreenshotError):
                session.wait_action_frame(999_999, timeout_ms=50)

            session.notify_action_completed(2001)
            with self.assertRaises(vc_screenshot.ScreenshotError):
                session.notify_action_completed(2001)

            result = session.wait_action_frame(2001, timeout_ms=3000)
            self.assertEqual(result.action_id, 2001)

            # One completion is consumed exactly once.
            with self.assertRaises(vc_screenshot.ScreenshotError):
                session.wait_action_frame(2001, timeout_ms=50)
        finally:
            session.stop()

    def test_04_blocking_wait_releases_the_gil(self):
        session = self.engine.start_desktop_capture()
        try:
            latest = session.get_latest_frame()
            self.assertIsNotNone(latest)

            counter = [0]
            stop_spin = threading.Event()

            def spin():
                while not stop_spin.is_set():
                    counter[0] += 1

            spinner = threading.Thread(target=spin, name="gil-probe")
            spinner.start()
            started = time.monotonic()
            try:
                # No desktop frame can have an id this far ahead, so the call
                # blocks for the whole timeout. If the Rust wait held the GIL,
                # the spinner could not run at all.
                with self.assertRaises(vc_screenshot.FrameTimeoutError):
                    session.wait_next_frame(
                        latest.frame_id + 10_000_000, timeout_ms=400
                    )
                elapsed = time.monotonic() - started
            finally:
                stop_spin.set()
                spinner.join(timeout=5)

            self.assertFalse(spinner.is_alive())
            self.assertGreaterEqual(elapsed, 0.30)
            self.assertGreater(
                counter[0],
                1000,
                "the Python spinner made almost no progress: the blocking Rust "
                "wait most likely held the GIL",
            )
            print(f"GIL_RELEASE spinner_iters={counter[0]} elapsed_s={elapsed:.3f}")
        finally:
            session.stop()

    def test_05_window_capture_returns_target_window_frames(self):
        title = _window_title()
        if not title:
            self.skipTest("VC_PHASE2_WINDOW_TITLE is not set; no test window was launched")

        deadline = time.monotonic() + 10.0
        window = None
        while time.monotonic() < deadline and window is None:
            matches = self.engine.list_windows(title=title, visible_only=True)
            exact = [candidate for candidate in matches if candidate.title == title]
            window = (exact or matches or [None])[0]
            if window is None:
                time.sleep(0.2)
        self.assertIsNotNone(window, f"window {title!r} was not found")

        session = self.engine.start_window_capture(window.hwnd, "client_area")
        try:
            frame = session.get_latest_frame()
            self.assertIsNotNone(frame, "window capture produced no first frame")
            self.assertEqual(frame.window_id, window.id)
            self.assertEqual(frame.window_handle, window.hwnd)
            self.assertIn(frame.capture_source, ("window_surface", "desktop_region"))
            self.assertGreater(frame.width, 0)
            self.assertGreater(frame.height, 0)
            self.assertLessEqual(abs(frame.width - window.client_bounds.width), 2)
            self.assertLessEqual(abs(frame.height - window.client_bounds.height), 2)

            # The most important VC flow: a window-targeted post-action frame.
            # The window content is static, so this also proves the Phase 1
            # PostActionCapture policy through the PyO3 binding.
            action_id = 7001
            session.notify_action_completed(action_id, target_id=window.id)
            action_result = session.wait_action_frame(action_id, timeout_ms=3000)
            self.assertEqual(action_result.action_id, action_id)
            self.assertEqual(action_result.window_id, window.id)
            self.assertEqual(action_result.frame.window_id, window.id)
            self.assertGreater(action_result.frame_id, frame.frame_id)
            self.assertGreater(action_result.frame_captured_at_ns, 0)
            self.assertEqual(
                len(action_result.frame.to_bytes()), action_result.frame.nbytes
            )

            newer = session.wait_next_frame(frame.frame_id, timeout_ms=2000)
            self.assertGreater(newer.frame_id, frame.frame_id)
            self.assertEqual(newer.window_id, window.id)
            print(
                "REAL_WINDOW_FRAME "
                f"{frame.width}x{frame.height} source={frame.capture_source} "
                f"window_id={frame.window_id} action_frame={action_result.frame_id}"
            )
        finally:
            session.stop()

    def test_06_invalid_hwnd_maps_to_window_error(self):
        with self.assertRaises(vc_screenshot.WindowError):
            self.engine.start_window_capture(0xDEADBEEF)

    def test_07_engine_close_stops_its_sessions(self):
        engine = vc_screenshot.create_engine()
        session = engine.start_desktop_capture()
        latest = session.get_latest_frame()
        self.assertIsNotNone(latest)
        engine.close()
        with self.assertRaises(vc_screenshot.FrameTimeoutError):
            session.wait_next_frame(latest.frame_id + 10_000_000, timeout_ms=300)
        session.stop()
        engine.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
