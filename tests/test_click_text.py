#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the ``click_text`` tool.

The tool is exercised end-to-end through :class:`OCRLocator` with a stub OCR
backend: recognition runs on a real PIL image, so region cropping/offsetting is
the production code path, while the words come from the test instead of an OCR
engine.
"""
from __future__ import annotations

import tempfile
import unittest

from PIL import Image

from vision_computer.core.models import BBox
from vision_computer.locator.ocr_locator import OCRLocator, OcrText, OcrWord


class FakeScreen:
    """Minimal Screen stand-in: one white frame per ``grab_resized`` call."""

    def __init__(self, width: int = 640, height: int = 480):
        self.geo = (width, height, width, height, width, height)
        self.region = None
        self.fresh = True
        self.version = 0
        self.captures = 0

    def to_logical(self, coord):
        return round(float(coord[0])), round(float(coord[1]))

    def grab_resized(self):
        self.captures += 1
        return Image.new("RGB", (640, 480), "white")


class StubOcrBackend:
    """Return fixed OCR words; record the size of every image it was given."""

    name = "stub"

    def __init__(self, words):
        self.words = list(words)
        self.recognized_sizes: list[tuple[int, int]] = []

    def recognize(self, image):
        self.recognized_sizes.append(image.size)
        return OcrText(text=" ".join(w.text for w in self.words), words=self.words,
                       engine=self.name)


class ClickTextToolTests(unittest.TestCase):
    def _make_tools(self, words):
        import computer_tools as ct

        screen = FakeScreen()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tools = ct.ComputerTools(screen=screen, window_manager=None,
                                 template_dir=tmp.name, delay=0.0)
        locator = OCRLocator()
        backend = StubOcrBackend(words)
        locator._backend = backend
        locator._backend_error = None
        if not locator.available:
            locator.activate()
        tools.ocr_locator = locator
        clicks: list[tuple[str, list[float]]] = []
        tools._act = lambda name, inp: clicks.append((name, list(inp["coordinate"])))
        return ct, tools, screen, backend, clicks

    # ---- registration --------------------------------------------------
    def test_click_text_is_registered_as_a_tool(self):
        ct, tools, _, _, _ = self._make_tools([])
        specs = tools.specs()
        names = [spec.name for spec in specs]
        self.assertIn("click_text", names)
        # 16 frozen base tools + path + run_command + click_text; the two
        # window tools are absent because this instance has no window manager.
        self.assertEqual(len(specs), 19)
        spec = next(spec for spec in specs if spec.name == "click_text")
        self.assertFalse(spec.read_only)
        self.assertEqual(spec.parameters["required"], ["text"])
        props = spec.parameters["properties"]
        self.assertEqual(props["threshold"]["default"], 0.85)
        self.assertEqual(props["region"]["minItems"], 4)
        self.assertEqual(props["region"]["maxItems"], 4)
        self.assertNotIn("region", spec.parameters["required"])
        # A successful click must get a post-action frame from the existing hook.
        self.assertIn("click_text", ct.POST_ACTION_TOOLS)

    # ---- failure behaviour ---------------------------------------------
    def test_no_match_clicks_nothing_and_fails_cleanly(self):
        _, tools, screen, _, clicks = self._make_tools([])
        result = tools.call("click_text", {"text": "Save"})
        self.assertTrue(result.is_error)
        self.assertIn("nothing was clicked", result.text)
        self.assertEqual(clicks, [])
        self.assertEqual(screen.captures, 1)  # it did take a fresh screenshot

    def test_unavailable_ocr_fails_cleanly(self):
        _, tools, _, _, clicks = self._make_tools([])
        tools.ocr_locator = OCRLocator(backend="none")
        result = tools.call("click_text", {"text": "Save"})
        self.assertTrue(result.is_error)
        self.assertIn("OCR", result.text)
        self.assertEqual(clicks, [])

    def test_threshold_is_respected(self):
        word = OcrWord("Save", BBox(10, 10, 60, 20), line=0)
        _, tools, _, _, clicks = self._make_tools([word])

        # Word matches the target only partially -> 0.80, below the 0.85 default.
        result = tools.call("click_text", {"text": "Save now"})
        self.assertTrue(result.is_error)
        self.assertIn("below threshold", result.text)
        self.assertIn("nothing was clicked", result.text)
        self.assertEqual(clicks, [])

        # The same match is accepted once the threshold allows 0.80.
        result = tools.call("click_text", {"text": "Save now", "threshold": 0.8})
        self.assertFalse(result.is_error)
        self.assertEqual(clicks, [("left_click", [40.0, 20.0])])
        self.assertEqual(result.data["text"], "Save")
        self.assertEqual(result.data["confidence"], 0.8)

    # ---- region semantics ----------------------------------------------
    def test_region_crop_offsets_bbox_back_to_full_screen(self):
        # The backend reports the word at (5, 5) inside the cropped image.
        word = OcrWord("GO", BBox(5, 5, 50, 20), line=0)
        _, tools, _, backend, clicks = self._make_tools([word])

        result = tools.call("click_text", {
            "text": "GO", "region": [100, 200, 300, 400]})

        self.assertFalse(result.is_error)
        # OCR ran only on the 200x200 crop...
        self.assertEqual(backend.recognized_sizes, [(200, 200)])
        # ...but the bbox/click are reported in full-screenshot coordinates.
        self.assertEqual(result.data["bbox"], [105.0, 205.0, 155.0, 225.0])
        self.assertEqual(clicks, [("left_click", [130.0, 215.0])])
        self.assertEqual(result.data["x"], 130)
        self.assertEqual(result.data["y"], 215)
        self.assertEqual(result.data["confidence"], 1.0)

    def test_each_call_takes_a_fresh_screenshot(self):
        word = OcrWord("GO", BBox(5, 5, 50, 20), line=0)
        _, tools, screen, _, clicks = self._make_tools([word])
        for _ in range(2):
            result = tools.call("click_text", {"text": "GO"})
            self.assertFalse(result.is_error)
        self.assertEqual(screen.captures, 2)
        self.assertEqual(len(clicks), 2)


if __name__ == "__main__":
    unittest.main()
