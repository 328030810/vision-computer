"""Build/import/API tests that do not require a desktop capture backend."""

import inspect
import unittest

import vc_screenshot


class ImportAndApiTests(unittest.TestCase):
    def test_import_and_engine_lifecycle(self):
        engine = vc_screenshot.create_engine()
        self.assertFalse(engine.closed)
        engine.close()
        self.assertTrue(engine.closed)
        # close() is idempotent.
        engine.close()

    def test_engine_rejects_new_sessions_after_close(self):
        engine = vc_screenshot.create_engine()
        engine.close()
        with self.assertRaises(vc_screenshot.ScreenshotError):
            engine.start_desktop_capture()

    def test_native_extension_is_a_built_pyd(self):
        import vc_screenshot._native as native

        self.assertTrue(
            native.__file__.lower().endswith(".pyd"),
            f"native extension is not a .pyd: {native.__file__}",
        )
        self.assertTrue(hasattr(native, "Engine"))
        self.assertEqual(vc_screenshot.__version__, "0.1.0")

    def test_exception_hierarchy(self):
        self.assertTrue(issubclass(vc_screenshot.ScreenshotError, Exception))
        for exception in (
            vc_screenshot.CaptureError,
            vc_screenshot.WindowError,
            vc_screenshot.FrameTimeoutError,
        ):
            self.assertTrue(issubclass(exception, vc_screenshot.ScreenshotError))

    def test_bad_engine_options_are_value_errors(self):
        with self.assertRaises(ValueError):
            vc_screenshot.create_engine({"backend": "vulkan"})
        with self.assertRaises(ValueError):
            vc_screenshot.create_engine({"nonsense": 1})

    def test_bad_capture_options_are_value_errors(self):
        engine = vc_screenshot.create_engine()
        try:
            with self.assertRaises(ValueError):
                engine.start_desktop_capture({"nonsense": 1})
            with self.assertRaises(ValueError):
                engine.start_desktop_capture({"target_fps": 0})
            with self.assertRaises(ValueError):
                engine.start_desktop_capture({"mailbox_max_frames": 0})
            with self.assertRaises(ValueError):
                engine.start_window_capture(0, "client_area")
            with self.assertRaises(ValueError):
                engine.start_window_capture(0x1234, "not-a-mode")
        finally:
            engine.close()

    def test_public_api_surface_is_small_and_stable(self):
        for name in (
            "create_engine",
            "Engine",
            "CaptureSession",
            "Frame",
            "ActionFrame",
            "WindowInfo",
            "Rect",
            "ScreenshotError",
            "CaptureError",
            "WindowError",
            "FrameTimeoutError",
        ):
            self.assertIn(name, vc_screenshot.__all__)
            self.assertTrue(hasattr(vc_screenshot, name), name)

        # The public surface must not leak native backend classes.
        for forbidden in ("WindowsCapture", "WgcBackend", "DxgiBackend", "GdiBackend"):
            self.assertFalse(hasattr(vc_screenshot, forbidden), forbidden)

    def test_required_method_signatures_exist(self):
        engine = vc_screenshot.create_engine()
        try:
            for method in (
                "list_windows",
                "start_desktop_capture",
                "start_window_capture",
                "close",
            ):
                self.assertTrue(callable(getattr(engine, method)), method)

            session_init = inspect.signature(vc_screenshot.CaptureSession.__init__)
            self.assertEqual(list(session_init.parameters), ["self", "native_session"])

            # The documented methods are all present on the adapter class.
            for method in (
                "get_latest_frame",
                "wait_next_frame",
                "notify_action_completed",
                "wait_action_frame",
                "stop",
            ):
                self.assertTrue(callable(getattr(vc_screenshot.CaptureSession, method)))
        finally:
            engine.close()

    def test_list_windows_returns_adapter_objects(self):
        engine = vc_screenshot.create_engine()
        try:
            windows = engine.list_windows()
            self.assertIsInstance(windows, list)
            for window in windows:
                self.assertIsInstance(window, vc_screenshot.WindowInfo)
                self.assertIsInstance(window.bounds, vc_screenshot.Rect)
                self.assertIsInstance(window.client_bounds, vc_screenshot.Rect)
                self.assertIsInstance(window.hwnd, int)
                self.assertIsInstance(window.title, str)
        finally:
            engine.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
