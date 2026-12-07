#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Locator Engine tests — real images, no mocks.

Covered:
* template matching accuracy against recorded fixture bboxes (5 px tolerance)
* multi-scale matching (0.75x / 1.25x / 1.5x scenes)
* region-constrained search, absolute + relative coordinates
* wait_until timeout / disappearance / cancellation
* verify and verify_result (re-locate around a reported location)
* LocatorResult field contract and validation
* OCR through Windows.Media.Ocr (skipped as NOT VERIFIED when unavailable)
* model locator configuration and response parsing; live API call is NOT
  VERIFIED without a key.

Fixtures are regenerated on demand by ``tests.fixtures.generate_fixtures``.
"""
from __future__ import annotations

import ast
import json
import math
import time
import unittest
from pathlib import Path

from PIL import Image

from vision_computer.core.errors import LocatorError
from vision_computer.core.models import BBox, Screenshot
from vision_computer.locator import (
    BaseLocator,
    ImageLocator,
    LocatorResult,
    ModelVisionLocator,
    OCRLocator,
    RegionLocator,
    ensure_valid_locator_result,
    result_to_dict,
    validate_locator_result,
)
from vision_computer.locator.base import REQUIRED_RESULT_FIELDS, parse_region
from vision_computer.locator.model_locator import parse_model_response
from tests.fixtures.generate_fixtures import FIXTURES_DIR, ensure_fixtures

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BBOX_TOLERANCE = 5.0


def load_image(name: str) -> Image.Image:
    with Image.open(FIXTURES_DIR / name) as image:
        return image.convert("RGB")


def load_template(name: str) -> Image.Image:
    with Image.open(FIXTURES_DIR / f"template_{name}.png") as image:
        return image.convert("RGB")


def bbox_array(bbox: BBox) -> list[float]:
    return [bbox.x0, bbox.y0, bbox.x1, bbox.y1]


class LocatorTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected = ensure_fixtures()

    def assert_bbox_close(self, actual: BBox, expected, tolerance: float = BBOX_TOLERANCE,
                          msg: str = ""):
        actual_values = bbox_array(actual)
        expected_values = (bbox_array(expected) if isinstance(expected, BBox)
                           else [float(v) for v in expected])
        deltas = [abs(a - e) for a, e in zip(actual_values, expected_values)]
        self.assertLessEqual(
            max(deltas), float(tolerance),
            f"{msg} bbox {actual_values} differs from expected {expected_values} "
            f"by {max(deltas):.2f}px (tolerance {tolerance}px)",
        )

    def expected_bbox(self, scene: str, target: str):
        info = self.expected["scenes"][scene]["targets"][target]
        return info.get("bbox") or info.get("crop")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

class TestFixtures(LocatorTestCase):
    def test_at_least_five_screenshots_with_expected_bboxes(self):
        scenes = self.expected["scenes"]
        screenshot_files = [name for name, info in scenes.items()
                            if info["kind"] in ("ui_scene", "negative", "text")]
        self.assertGreaterEqual(len(screenshot_files), 5)
        self.assertGreaterEqual(len(self.expected["templates"]), 5)
        for name in screenshot_files:
            self.assertTrue((FIXTURES_DIR / name).exists(), name)
            with Image.open(FIXTURES_DIR / name) as image:
                width, height = image.size
            for target, info in scenes[name].get("targets", {}).items():
                box = info.get("bbox") or info.get("crop")
                if box is None:
                    continue
                x0, y0, x1, y1 = box
                self.assertTrue(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height,
                                f"{name}:{target} bbox {box} outside {width}x{height}")

    def test_expected_bbox_records_are_json_serializable(self):
        text = (FIXTURES_DIR / "expected.json").read_text(encoding="utf-8")
        payload = json.loads(text)
        self.assertEqual(payload["version"], 1)
        self.assertIn("benchmark_scenes", payload)


# ---------------------------------------------------------------------------
# Template matching accuracy
# ---------------------------------------------------------------------------

class TestImageLocatorAccuracy(LocatorTestCase):
    def setUp(self):
        self.locator = ImageLocator()

    def test_exact_match_red_circle_and_result_contract(self):
        scene = load_image("scene_a_640x480.png")
        template = load_template("red_circle")
        shot = Screenshot(image=scene, version=42)
        result = self.locator.locate(shot, template, threshold=0.9)
        self.assertIsInstance(result, LocatorResult)
        self.assertTrue(result.found)
        self.assertTrue(result.success)
        self.assertIsNone(result.error)
        self.assertEqual(result.method, "template_match")
        self.assertEqual(result.screenshot_version, 42)
        self.assertGreater(result.confidence, 0.99)
        self.assert_bbox_close(result.bbox, self.expected_bbox("scene_a_640x480.png", "red_circle"))
        self.assertLess(abs(time.time() - result.timestamp), 10.0)
        self.assertEqual(result.validate(image_size=(640, 480)), [])
        payload = result.to_dict()
        for field in REQUIRED_RESULT_FIELDS:
            self.assertIn(field, payload)
        json.dumps(payload)

    def test_exact_match_blue_square(self):
        scene = load_image("scene_a_640x480.png")
        result = self.locator.locate(scene, load_template("blue_square"), threshold=0.9)
        self.assertTrue(result.found)
        self.assert_bbox_close(result.bbox,
                               self.expected_bbox("scene_a_640x480.png", "blue_square"))

    def test_text_template_exact_match(self):
        scene = load_image("scene_d_1280x720_native.png")
        info = self.expected["scenes"]["scene_d_1280x720_native.png"]["targets"]["settings_text"]
        result = self.locator.locate(scene, load_template("settings"), threshold=0.9)
        self.assertTrue(result.found)
        self.assert_bbox_close(result.bbox, info["crop"])

    def test_negative_scene_returns_best_below_threshold(self):
        scene = load_image("negative_scene_640x480.png")
        result = self.locator.locate(scene, load_template("red_circle"), threshold=0.85)
        self.assertFalse(result.found)
        self.assertFalse(result.success)
        self.assertLess(result.confidence, 0.85)
        self.assertTrue(result.error)
        self.assertEqual(result.validate(image_size=scene.size), [])

    def test_locate_all_finds_duplicates(self):
        scene = load_image("duplicate_scene_640x480.png")
        results = self.locator.locate_all(scene, load_template("blue_square"), threshold=0.9)
        self.assertGreaterEqual(len(results), 2)
        expected = self.expected["scenes"]["duplicate_scene_640x480.png"]["targets"]["blue_square"]
        boxes = [expected["bbox"]] + expected["duplicates"]
        for box in boxes:
            self.assertTrue(any(
                max(abs(a - e) for a, e in zip(bbox_array(item.bbox), box)) <= BBOX_TOLERANCE
                for item in results
            ), f"no result close to {box}: {[bbox_array(r.bbox) for r in results]}")

    def test_template_larger_than_region_fails_cleanly(self):
        scene = load_image("scene_a_640x480.png")
        result = self.locator.locate(scene, load_template("red_circle"), threshold=0.5,
                                     region=(0, 0, 20, 20))
        self.assertFalse(result.found)
        self.assertTrue(result.error)
        self.assertEqual(result.bbox.area, 0.0)

    def test_pure_numpy_fallback_backend(self):
        """Force the no-OpenCV code path and verify real matching still works."""
        import os
        scene = load_image("scene_a_640x480.png")
        previous = os.environ.get("VISION_MATCH_BACKEND")
        os.environ["VISION_MATCH_BACKEND"] = "numpy"
        try:
            result = ImageLocator().locate(scene, load_template("blue_square"), threshold=0.9)
        finally:
            if previous is None:
                os.environ.pop("VISION_MATCH_BACKEND", None)
            else:
                os.environ["VISION_MATCH_BACKEND"] = previous
        self.assertTrue(result.found, result.error)
        self.assertEqual(result.details["backend"], "numpy")
        self.assert_bbox_close(result.bbox,
                               self.expected_bbox("scene_a_640x480.png", "blue_square"))


# ---------------------------------------------------------------------------
# Multi-scale matching
# ---------------------------------------------------------------------------

class TestMultiScale(LocatorTestCase):
    def setUp(self):
        self.locator = ImageLocator()

    def test_multiscale_matches_scaled_targets(self):
        cases = [
            ("scene_e_640x480_scaled075.png", 0.75),
            ("scene_b_1280x720.png", 1.25),
            ("scene_c_1920x1080.png", 1.5),
        ]
        for scene_name, scale in cases:
            scene = load_image(scene_name)
            for template_name in ("red_circle", "blue_square"):
                with self.subTest(scene=scene_name, template=template_name):
                    result = self.locator.locate(scene, load_template(template_name),
                                                 threshold=0.9)
                    self.assertTrue(result.found, result.error)
                    self.assertAlmostEqual(result.scale[0], scale, delta=0.02)
                    self.assertAlmostEqual(result.scale[1], scale, delta=0.02)
                    self.assert_bbox_close(
                        result.bbox,
                        self.expected_bbox(scene_name, template_name),
                        msg=f"{scene_name}/{template_name}",
                    )
                    self.assertTrue(result.details["multi_scale"])
                    tried_scales = {round(item[0], 2) for item in result.details["scales_tried"]}
                    self.assertTrue({0.5, 0.75, 1.0, 1.25, 1.5} <= tried_scales)

    def test_single_scale_does_not_match_different_size(self):
        scene = load_image("scene_c_1920x1080.png")
        result = self.locator.locate(scene, load_template("red_circle"), threshold=0.85,
                                     scale=(1.0, 1.0), multi_scale=False)
        self.assertFalse(result.found)
        self.assertEqual(len(result.details["scales_tried"]), 1)

    def test_explicit_scale_matches(self):
        scene = load_image("scene_b_1280x720.png")
        result = self.locator.locate(scene, load_template("red_circle"), threshold=0.9,
                                     scale=1.25, multi_scale=False)
        self.assertTrue(result.found)
        self.assertAlmostEqual(result.scale[0], 1.25, delta=1e-6)
        self.assert_bbox_close(result.bbox,
                               self.expected_bbox("scene_b_1280x720.png", "red_circle"))


# ---------------------------------------------------------------------------
# Region locator
# ---------------------------------------------------------------------------

class TestRegionLocator(LocatorTestCase):
    def setUp(self):
        self.inner = ImageLocator()
        self.scene = load_image("scene_a_640x480.png")
        self.template = load_template("red_circle")
        self.red_box = self.expected_bbox("scene_a_640x480.png", "red_circle")

    def test_absolute_region_returns_full_image_coordinates(self):
        locator = RegionLocator(self.inner, region=(40, 40, 200, 200))
        result = locator.locate(self.scene, self.template, threshold=0.9)
        self.assertTrue(result.found)
        self.assert_bbox_close(result.bbox, self.red_box)
        self.assertGreater(result.bbox.x0, 40)

    def test_relative_and_absolute_regions_agree(self):
        relative = RegionLocator(self.inner, region=(0.0, 0.0, 0.35, 0.45))
        absolute = RegionLocator(self.inner, region=(0, 0, 224, 216))
        rel_result = relative.locate(self.scene, self.template, threshold=0.9)
        abs_result = absolute.locate(self.scene, self.template, threshold=0.9)
        self.assertTrue(rel_result.found and abs_result.found)
        self.assert_bbox_close(rel_result.bbox, abs_result.bbox, tolerance=1.0)
        self.assert_bbox_close(rel_result.bbox, self.red_box)

    def test_relative_dict_region(self):
        locator = RegionLocator(self.inner)
        result = locator.locate(self.scene, self.template, threshold=0.9,
                                region={"box": [0.0, 0.0, 0.4, 0.5], "relative": True})
        self.assertTrue(result.found)
        self.assert_bbox_close(result.bbox, self.red_box)

    def test_region_excluding_target_does_not_find_it(self):
        full = self.inner.locate(self.scene, self.template, threshold=0.85)
        locator = RegionLocator(self.inner, region=(300, 300, 620, 470))
        regional = locator.locate(self.scene, self.template, threshold=0.85)
        self.assertTrue(full.found)
        self.assertFalse(regional.found)
        self.assertLess(regional.confidence, full.confidence)

    def test_non_overlapping_regions_raise(self):
        locator = RegionLocator(self.inner, region=(300, 300, 500, 450))
        with self.assertRaises(LocatorError):
            locator.locate(self.scene, self.template, region=(0, 0, 100, 100))

    def test_parse_region_rules(self):
        self.assertEqual(parse_region((10, 20, 30, 40), (100, 100)), (10.0, 20.0, 30.0, 40.0))
        self.assertEqual(parse_region((0.1, 0.2, 0.3, 0.4), (100, 100)),
                         (10.0, 20.0, 30.0, 40.0))
        self.assertEqual(parse_region((0, 0, 1, 1), (100, 100), relative=False),
                         (0.0, 0.0, 1.0, 1.0))
        self.assertEqual(parse_region((50, 50, 20, 20), (100, 100), clip=False),
                         (20.0, 20.0, 50.0, 50.0))
        with self.assertRaises(LocatorError):
            parse_region((200, 200, 300, 300), (100, 100))

    def test_region_verify_result(self):
        locator = RegionLocator(self.inner, region=(40, 40, 220, 220))
        first = locator.locate(self.scene, self.template, threshold=0.9)
        verified = locator.verify_result(load_image("scene_a_640x480.png"),
                                         self.template, first, threshold=0.9)
        self.assertTrue(verified.ok)


# ---------------------------------------------------------------------------
# wait_until
# ---------------------------------------------------------------------------

class TestWaitUntil(LocatorTestCase):
    def setUp(self):
        self.locator = ImageLocator()
        self.template = load_template("red_circle")
        self.present = load_image("scene_a_640x480.png")
        self.absent = load_image("negative_scene_640x480.png")

    def test_wait_until_is_implemented_in_base(self):
        self.assertIs(ImageLocator.wait_until, BaseLocator.wait_until)

    def test_immediate_present(self):
        waited = self.locator.wait_until(
            lambda: Screenshot(image=self.present, version=9), self.template,
            timeout=0.5, threshold=0.9, poll=0.01,
        )
        self.assertTrue(waited.matched)
        self.assertEqual(waited.attempts, 1)
        self.assertEqual(waited.result.screenshot_version, 9)
        self.assertIsInstance(waited.result, LocatorResult)
        self.assertTrue(waited.result.found)

    def test_timeout_returns_last_failure(self):
        waited = self.locator.wait_until(
            lambda: self.absent, self.template, timeout=0.12, threshold=0.85, poll=0.02,
        )
        self.assertFalse(waited.matched)
        self.assertFalse(waited.stopped)
        self.assertGreaterEqual(waited.attempts, 2)
        self.assertGreaterEqual(waited.elapsed, 0.1)
        self.assertLess(waited.elapsed, 2.0)
        self.assertFalse(waited.result.found)
        self.assertTrue(waited.result.error)

    def test_timeout_zero_still_captures_once(self):
        calls = {"n": 0}

        def capture():
            calls["n"] += 1
            return self.absent

        waited = self.locator.wait_until(capture, self.template, timeout=0,
                                        threshold=0.85, poll=0.02)
        self.assertFalse(waited.matched)
        self.assertEqual(waited.attempts, 1)
        self.assertEqual(calls["n"], 1)

    def test_wait_for_disappearance(self):
        frames = [self.present, self.present, self.absent]
        state = {"index": 0}

        def capture():
            index = min(state["index"], len(frames) - 1)
            state["index"] += 1
            return frames[index]

        waited = self.locator.wait_until(capture, self.template, timeout=1.0,
                                        threshold=0.85, present=False, poll=0.01)
        self.assertTrue(waited.matched)
        self.assertFalse(waited.result.found)
        self.assertGreaterEqual(waited.attempts, 2)

    def test_should_stop_cancels(self):
        waited = self.locator.wait_until(
            lambda: self.absent, self.template, timeout=5.0, threshold=0.85,
            poll=0.01, should_stop=lambda: True,
        )
        self.assertFalse(waited.matched)
        self.assertTrue(waited.stopped)
        self.assertEqual(waited.attempts, 1)


# ---------------------------------------------------------------------------
# verify / verify_result
# ---------------------------------------------------------------------------

class TestVerify(LocatorTestCase):
    def setUp(self):
        self.locator = ImageLocator()
        self.template = load_template("red_circle")
        self.present = load_image("scene_a_640x480.png")
        self.absent = load_image("negative_scene_640x480.png")

    def test_verify_present_and_absent(self):
        ok = self.locator.verify(self.present, self.template, threshold=0.9)
        self.assertTrue(ok.ok)
        ok_absent = self.locator.verify(self.absent, self.template, threshold=0.9)
        self.assertFalse(ok_absent.ok)
        absent_expected = self.locator.verify(self.absent, self.template, threshold=0.9,
                                              expected_present=False)
        self.assertTrue(absent_expected.ok)
        present_expected_absent = self.locator.verify(self.present, self.template,
                                                      threshold=0.9, expected_present=False)
        self.assertFalse(present_expected_absent.ok)

    def test_verify_result_same_location(self):
        first = self.locator.locate(self.present, self.template, threshold=0.9)
        fresh = Screenshot(image=self.present, version=5)
        verified = self.locator.verify_result(fresh, self.template, first, threshold=0.9)
        self.assertTrue(verified.ok)
        self.assertEqual(verified.result.screenshot_version, 5)
        self.assertLessEqual(verified.result.details["center_distance_px"], 1.0)
        self.assertTrue(verified.result.details["verification"])

    def test_verify_result_detects_moved_target(self):
        first = self.locator.locate(self.present, self.template, threshold=0.9)
        moved_scene = load_image("scene_d_1280x720_native.png")  # same target at (200,160)
        verified = self.locator.verify_result(moved_scene, self.template, first,
                                              threshold=0.85, tolerance_px=8)
        self.assertFalse(verified.ok)
        self.assertIn("not found", verified.message)

    def test_verify_result_rejects_failed_expected_result(self):
        failed = self.locator.locate(self.absent, self.template, threshold=0.85)
        verified = self.locator.verify_result(self.present, self.template, failed)
        self.assertFalse(verified.ok)
        self.assertIn("no valid bbox", verified.message)


# ---------------------------------------------------------------------------
# Result contract / validation
# ---------------------------------------------------------------------------

class TestLocatorResultContract(LocatorTestCase):
    def _valid_result(self, **overrides):
        values = dict(
            found=True,
            bbox=BBox(10, 10, 20, 20),
            confidence=0.95,
            method="template_match",
            screenshot_version=1,
            target="red_circle",
            timestamp=time.time(),
            error=None,
        )
        values.update(overrides)
        return LocatorResult(**values)

    def test_required_fields_present(self):
        payload = self._valid_result().to_dict()
        for field in REQUIRED_RESULT_FIELDS:
            self.assertIn(field, payload)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["center"], [20.0, 20.0])
        self.assertIsNone(payload["error"])

    def test_success_alias_tracks_found(self):
        result = self._valid_result()
        self.assertTrue(result.success)
        result.success = False
        self.assertFalse(result.found)
        result.found = True
        self.assertTrue(result.success)

    def test_valid_result_passes(self):
        result = self._valid_result()
        self.assertEqual(validate_locator_result(result, image_size=(100, 100)), [])
        self.assertIs(ensure_valid_locator_result(result, image_size=(100, 100)), result)
        json.dumps(result_to_dict(result))

    def test_invalid_results_are_rejected(self):
        cases = [
            ("confidence", self._valid_result(confidence=1.5)),
            ("method", self._valid_result(method="   ")),
            ("success with error", self._valid_result(error="should not be here")),
            ("failure without error", self._valid_result(found=False, error=None)),
            ("non-finite confidence", self._valid_result(confidence=math.nan)),
            ("bbox outside image", self._valid_result(bbox=BBox(200, 200, 10, 10))),
            ("missing target", self._valid_result(target="")),
        ]
        for label, result in cases:
            with self.subTest(case=label):
                image_size = (100, 100) if label == "bbox outside image" else None
                problems = validate_locator_result(result, image_size=image_size)
                self.assertTrue(problems, f"{label} should be invalid")
                with self.assertRaises(LocatorError):
                    ensure_valid_locator_result(result, image_size=image_size)

    def test_failure_factory_is_valid(self):
        failure = LocatorResult.failure("button", "template_match", confidence=0.2,
                                        screenshot_version=3, error="below threshold")
        self.assertFalse(failure.found)
        self.assertEqual(failure.validate(), [])
        self.assertEqual(failure.screenshot_version, 3)
        self.assertEqual(failure.success, False)
        self.assertEqual(failure.error, "below threshold")


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------

class TestOCRLocator(LocatorTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.locator = OCRLocator()
        cls.ocr_available = cls.locator.available
        cls.skip_reason = cls.locator.unavailable_reason or "OCR backend unavailable"
        cls.text_scene = load_image("text_scene_900x500.png")
        cls.text_targets = cls.expected["scenes"]["text_scene_900x500.png"]["ocr_targets"]

    def require_ocr(self):
        if not self.ocr_available:
            self.skipTest(self.skip_reason)

    def test_backend_report(self):
        report = self.locator.describe()
        self.assertIn("windows", report["backends"])
        self.assertIn("tesseract", report["backends"])
        if self.ocr_available:
            self.assertTrue(self.locator.backend_name)
        caps = self.locator.get_capabilities()
        self.assertTrue(caps)
        self.assertEqual(caps[0].name, "ocr_location")

    def test_locate_settings_text(self):
        self.require_ocr()
        result = self.locator.locate(self.text_scene, "Settings", threshold=0.85)
        self.assertTrue(result.found, result.error)
        self.assertEqual(result.method, "ocr")
        self.assertEqual(result.target, "Settings")
        self.assertGreaterEqual(result.confidence, 0.85)
        self.assert_bbox_close(result.bbox, self.text_targets["Settings"]["bboxes"][0],
                               tolerance=12.0, msg="OCR Settings")
        self.assertEqual(result.validate(image_size=self.text_scene.size), [])
        self.assertTrue(result.details["engine"])

    def test_locate_all_settings(self):
        self.require_ocr()
        results = self.locator.locate_all(self.text_scene, "Settings", threshold=0.85)
        self.assertGreaterEqual(len(results), 2)
        expected_boxes = self.text_targets["Settings"]["bboxes"]
        for box in expected_boxes:
            self.assertTrue(any(
                max(abs(a - e) for a, e in zip(bbox_array(item.bbox), box)) <= 15.0
                for item in results
            ), f"no OCR match near {box}: {[bbox_array(r.bbox) for r in results]}")

    def test_case_insensitive_text_match(self):
        self.require_ocr()
        result = self.locator.locate(self.text_scene, "settings", threshold=0.85)
        self.assertTrue(result.found, result.error)
        self.assertGreaterEqual(result.confidence, 0.9)

    def test_ocr_region_relative(self):
        self.require_ocr()
        result = self.locator.locate(self.text_scene, "Settings", threshold=0.85,
                                     region=(0.55, 0.60, 1.0, 0.88))
        self.assertTrue(result.found, result.error)
        self.assertGreater(result.bbox.x0, 500)
        self.assert_bbox_close(result.bbox, self.text_targets["Settings"]["bboxes"][1],
                               tolerance=15.0, msg="OCR bottom Settings")

    def test_ocr_not_found(self):
        self.require_ocr()
        result = self.locator.locate(self.text_scene, "DefinitelyNotOnScreen", threshold=0.85)
        self.assertFalse(result.found)
        self.assertTrue(result.error)
        self.assertEqual(result.validate(image_size=self.text_scene.size), [])

    def test_tesseract_tsv_parser(self):
        from vision_computer.locator.ocr_locator import _parse_tesseract_tsv
        payload = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t10\t20\t30\t40\t95\tSettings\n"
            "5\t1\t1\t1\t1\t2\t45\t20\t25\t40\t80\tOpen\n"
            "5\t1\t1\t1\t2\t1\t10\t80\t50\t40\t88\tFile\n"
        )
        words = _parse_tesseract_tsv(payload)
        self.assertEqual([w.text for w in words], ["Settings", "Open", "File"])
        self.assertEqual(words[0].line, words[1].line)
        self.assertNotEqual(words[0].line, words[2].line)
        self.assertAlmostEqual(words[0].confidence, 0.95)

    def test_forced_unavailable_marks_not_verified(self):
        locator = OCRLocator(backend="none")
        self.assertFalse(locator.available)
        self.assertTrue(locator.unavailable_reason.startswith("NOT VERIFIED:"))
        with self.assertRaises(LocatorError) as caught:
            locator.locate(self.text_scene, "Settings")
        self.assertIn("NOT VERIFIED", str(caught.exception))
        self.assertTrue(caught.exception.details.get("not_verified"))


# ---------------------------------------------------------------------------
# Model-based vision locator
# ---------------------------------------------------------------------------

class TestModelVisionLocator(LocatorTestCase):
    def test_missing_key_marks_not_verified(self):
        locator = ModelVisionLocator(api_key="")
        self.assertFalse(locator.available)
        self.assertIn("No model API key configured", locator.unavailable_reason or "")
        self.assertTrue((locator.unavailable_reason or "").startswith("NOT VERIFIED:"))
        caps = locator.get_capabilities()
        self.assertFalse(caps[0].supported)
        with self.assertRaises(LocatorError) as caught:
            locator.locate(load_image("scene_a_640x480.png"), "the red circle")
        self.assertIn("No model API key configured", str(caught.exception))
        self.assertTrue(caught.exception.details.get("not_verified"))

    def test_env_key_resolution_does_not_expose_key(self):
        locator = ModelVisionLocator(model="claude-opus-5-5",
                                     env={"ANTHROPIC_API_KEY": ""})
        self.assertFalse(locator.available)
        self.assertNotIn("api_key", locator.describe())
        json.dumps(locator.describe())

    def test_env_key_resolution_enables_locator_without_api_call(self):
        fake_key = "test-key-not-used-for-network-calls"
        locator = ModelVisionLocator(model="claude-opus-5-5",
                                     env={"ANTHROPIC_API_KEY": fake_key})
        self.assertEqual(locator.provider, "anthropic")
        self.assertEqual(locator.model, "claude-opus-5-5")
        description = locator.describe()
        self.assertNotIn(fake_key, json.dumps(description))
        self.assertNotIn("api_key", description)
        if not locator.sdk_installed:
            self.skipTest("NOT VERIFIED: anthropic SDK is not installed")
        self.assertTrue(locator.available)

    def test_openai_provider_reports_missing_sdk(self):
        locator = ModelVisionLocator(model="gpt-4o",
                                     env={"OPENAI_API_KEY": "test-key"})
        self.assertEqual(locator.provider, "openai")
        if locator.sdk_installed:
            self.skipTest("NOT VERIFIED: OpenAI SDK installed; live call not run")
        self.assertFalse(locator.available)
        self.assertTrue((locator.unavailable_reason or "").startswith("NOT VERIFIED:"))
        self.assertIn("not installed", locator.unavailable_reason or "")

    def test_parse_model_response(self):
        parsed = parse_model_response(
            'Here you go:\n```json\n{"found": true, "bbox": [10, 20, 60, 80], '
            '"confidence": 0.91, "reason": "red circle"}\n```'
        )
        self.assertTrue(parsed["found"])
        self.assertEqual(parsed["bbox"], (10.0, 20.0, 60.0, 80.0))
        self.assertAlmostEqual(parsed["confidence"], 0.91)
        self.assertEqual(parsed["reason"], "red circle")

        percentage = parse_model_response(
            '{"found": true, "bbox": {"x": 5, "y": 6, "width": 20, "height": 30}, '
            '"confidence": 90}'
        )
        self.assertTrue(percentage["found"])
        self.assertAlmostEqual(percentage["confidence"], 0.9)
        self.assertEqual(percentage["bbox"], (5.0, 6.0, 25.0, 36.0))

        absent = parse_model_response(
            '{"found": false, "bbox": null, "confidence": 0.0, "reason": "not visible"}'
        )
        self.assertFalse(absent["found"])
        self.assertIsNone(absent["bbox"])

    def test_parse_model_response_rejects_non_json(self):
        with self.assertRaises(LocatorError):
            parse_model_response("I could not find the button.")
        with self.assertRaises(LocatorError):
            parse_model_response("")

    def test_live_api_call_not_verified_without_key(self):
        locator = ModelVisionLocator(api_key="")
        if locator.available:  # pragma: no cover - only with a real key
            self.skipTest("NOT VERIFIED: live model API call is intentionally not run in tests")
        self.skipTest("NOT VERIFIED: No model API key configured; live model "
                      "accuracy/timing not measured")


# ---------------------------------------------------------------------------
# Architectural independence
# ---------------------------------------------------------------------------

class TestLocatorIndependence(unittest.TestCase):
    FORBIDDEN_PREFIXES = ("computer", "computer_core", "computer_tools", "computer_windows",
                          "computer_server", "pyautogui", "vision_computer.computer")

    def test_locator_modules_do_not_import_computer_backends(self):
        offenders = {}
        for path in sorted((PROJECT_ROOT / "vision_computer" / "locator").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            bad = sorted(name for name in imported
                         if any(name == p or name.startswith(p + ".")
                                for p in self.FORBIDDEN_PREFIXES))
            if bad:
                offenders[path.name] = bad
        self.assertFalse(offenders, f"locator imports Computer backends: {offenders}")

    def test_locator_package_imports_without_ai_sdks(self):
        # The model locator imports its provider SDK lazily; importing the
        # package must not require anthropic/openai.
        import vision_computer.locator as package
        self.assertTrue(hasattr(package, "ModelVisionLocator"))
        source = (PROJECT_ROOT / "vision_computer" / "locator" / "model_locator.py").read_text(encoding="utf-8")
        module_tree = ast.parse(source)
        top_level_imports = []
        for node in module_tree.body:
            if isinstance(node, ast.Import):
                top_level_imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level_imports.append(node.module)
        self.assertNotIn("anthropic", top_level_imports)
        self.assertNotIn("openai", top_level_imports)


if __name__ == "__main__":
    unittest.main(verbosity=2)
