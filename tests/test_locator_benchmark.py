#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Locator Engine benchmark — real images, measured numbers.

Measures:
* template-matching accuracy over the fixture set (bbox within 5 px)
* locate() timing: 10 runs per resolution (640x480, 1280x720, 1920x1080)
  plus average / worst-case overall
* OCR accuracy and timing (when a real OCR backend is available)
* model-locator status (live API call is NOT VERIFIED without an explicit,
  cost-approved key; the benchmark never spends money)

Results are written to ``tests/fixtures/benchmark_results.json`` and printed
when the suite finishes.  Reports (LOCATOR_BENCHMARK.md) are built from it.
"""
from __future__ import annotations

import json
import platform
import statistics
import sys
import time
import unittest
from datetime import datetime, timezone

from PIL import Image

from vision_computer.locator import ImageLocator, ModelVisionLocator, OCRLocator
from vision_computer.locator.image_locator import backend_name
from tests.fixtures.generate_fixtures import FIXTURES_DIR, ensure_fixtures

RESULTS_PATH = FIXTURES_DIR / "benchmark_results.json"
TEMPLATE_MAP = {"settings_text": "settings"}
UI_SCENES = (
    "scene_a_640x480.png",
    "scene_b_1280x720.png",
    "scene_c_1920x1080.png",
    "scene_d_1280x720_native.png",
    "scene_e_640x480_scaled075.png",
    "duplicate_scene_640x480.png",
)


def _load(name: str) -> Image.Image:
    with Image.open(FIXTURES_DIR / name) as image:
        return image.convert("RGB")


def _template(name: str) -> Image.Image:
    with Image.open(FIXTURES_DIR / f"template_{name}.png") as image:
        return image.convert("RGB")


def _box(bbox) -> list[float]:
    return [bbox.x0, bbox.y0, bbox.x1, bbox.y1]


def _max_delta(actual, expected) -> float:
    return max(abs(float(a) - float(e)) for a, e in zip(actual, expected))


def _timing_stats(samples: list[float]) -> dict:
    milliseconds = [value * 1000.0 for value in samples]
    return {
        "runs": len(milliseconds),
        "avg_ms": round(statistics.mean(milliseconds), 3),
        "median_ms": round(statistics.median(milliseconds), 3),
        "worst_ms": round(max(milliseconds), 3),
        "best_ms": round(min(milliseconds), 3),
        "stdev_ms": round(statistics.pstdev(milliseconds), 3) if len(milliseconds) > 1 else 0.0,
    }


class TestLocatorBenchmark(unittest.TestCase):
    RUNS = 10

    @classmethod
    def setUpClass(cls):
        cls.expected = ensure_fixtures()
        cls.locator = ImageLocator()
        cls.results = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "environment": cls._environment(),
            "accuracy": {},
            "timing": {},
            "ocr": {},
            "model": {},
        }

    @classmethod
    def _environment(cls) -> dict:
        versions = {"python": sys.version.split()[0], "platform": platform.platform(),
                    "match_backend": backend_name()}
        for module_name in ("numpy", "cv2", "PIL"):
            try:
                module = __import__(module_name)
                versions[module_name] = getattr(module, "__version__", "unknown")
            except Exception:  # noqa: BLE001 - reporting only
                versions[module_name] = "missing"
        return versions

    @classmethod
    def tearDownClass(cls):
        cls.results["finished_at"] = datetime.now(timezone.utc).isoformat()
        RESULTS_PATH.write_text(json.dumps(cls.results, indent=2), encoding="utf-8")
        cls._print_summary(cls.results)

    @staticmethod
    def _print_summary(results: dict) -> None:
        accuracy = results.get("accuracy", {})
        timing = results.get("timing", {})
        print("\n" + "=" * 72)
        print("LOCATOR BENCHMARK")
        print("=" * 72)
        if accuracy:
            print(f"accuracy (bbox <= 5px): {accuracy.get('correct')}/{accuracy.get('total')} "
                  f"= {accuracy.get('ratio', 0.0) * 100:.1f}%")
            print(f"  positive: {accuracy.get('positive_correct')}/{accuracy.get('positive_total')}"
                  f"   negative rejection: {accuracy.get('negative_correct')}/"
                  f"{accuracy.get('negative_total')}")
            for failure in accuracy.get("failures", []):
                print(f"  miss: {failure['scene']} / {failure['target']} "
                      f"(found={failure['found']}, conf={failure['confidence']:.3f}, "
                      f"bbox_delta={failure['bbox_delta_px']}px)")
        overall = timing.get("overall", {})
        if overall:
            print(f"timing overall ({overall['runs']} runs): avg {overall['avg_ms']:.2f} ms, "
                  f"worst {overall['worst_ms']:.2f} ms")
        for resolution, stats in timing.get("resolutions", {}).items():
            print(f"  {resolution}: avg {stats['avg_ms']:.2f} ms, "
                  f"worst {stats['worst_ms']:.2f} ms ({stats['runs']} runs)")
        ocr = results.get("ocr", {})
        if ocr:
            if ocr.get("available"):
                print(f"OCR ({ocr.get('backend')}): avg {ocr.get('avg_ms')} ms, "
                      f"worst {ocr.get('worst_ms')} ms, accuracy {ocr.get('correct')}/"
                      f"{ocr.get('total')}")
            else:
                print(f"OCR: NOT VERIFIED - {ocr.get('reason')}")
        model = results.get("model", {})
        if model:
            print(f"model: {'available' if model.get('available') else 'NOT VERIFIED'} - "
                  f"{model.get('reason') or 'configured'}; live call {model.get('live_call')}")
        print("=" * 72 + "\n")

    # ------------------------------------------------------------------
    # Accuracy
    # ------------------------------------------------------------------
    def test_accuracy_on_fixture_set(self):
        cases = []
        correct = 0
        failures = []
        for scene_name in UI_SCENES:
            scene_info = self.expected["scenes"][scene_name]
            image = _load(scene_name)
            for target, info in scene_info["targets"].items():
                expected_box = info.get("bbox") or info.get("crop")
                if expected_box is None:
                    continue
                template_name = TEMPLATE_MAP.get(target, target)
                result = self.locator.locate(image, _template(template_name), threshold=0.85)
                actual = _box(result.bbox)
                delta = _max_delta(actual, expected_box)
                ok = bool(result.found) and delta <= 5.0
                cases.append({"scene": scene_name, "target": target, "template": template_name,
                              "found": bool(result.found), "confidence": round(result.confidence, 4),
                              "scale": [round(result.scale[0], 4), round(result.scale[1], 4)],
                              "bbox": [round(v, 2) for v in actual],
                              "expected_bbox": [float(v) for v in expected_box],
                              "bbox_delta_px": round(delta, 2), "correct": ok})
                if ok:
                    correct += 1
                else:
                    failures.append({"scene": scene_name, "target": target,
                                     "found": bool(result.found),
                                     "confidence": round(result.confidence, 4),
                                     "bbox_delta_px": round(delta, 2)})

        negative_scene = _load("negative_scene_640x480.png")
        negative_result = self.locator.locate(negative_scene, _template("red_circle"),
                                              threshold=0.85)
        negative_correct = not negative_result.found
        total = len(cases) + 1
        correct_total = correct + (1 if negative_correct else 0)
        summary = {
            "tolerance_px": 5.0,
            "threshold": 0.85,
            "positive_correct": correct,
            "positive_total": len(cases),
            "negative_correct": 1 if negative_correct else 0,
            "negative_total": 1,
            "correct": correct_total,
            "total": total,
            "ratio": round(correct_total / total, 4),
            "positive_ratio": round(correct / len(cases), 4) if cases else 0.0,
            "failures": failures,
            "cases": cases,
        }
        self.results["accuracy"] = summary
        self.assertGreaterEqual(summary["positive_ratio"], 0.85,
                                f"positive accuracy too low: {failures}")
        self.assertGreaterEqual(summary["ratio"], 0.85, summary)

    # ------------------------------------------------------------------
    # Timing
    # ------------------------------------------------------------------
    def test_timing_at_resolutions(self):
        resolutions = {}
        all_samples = []
        for resolution, spec in self.expected["benchmark_scenes"].items():
            scene = _load(spec["scene"])
            template = _template(spec["target"])
            expected_box = self.expected["scenes"][spec["scene"]]["targets"][spec["target"]]["bbox"]
            # Warm up (template load / first OpenCV call), then measure.
            warm = self.locator.locate(scene, template, threshold=0.85)
            self.assertTrue(warm.found, f"warm-up failed for {spec['scene']}")
            samples = []
            for _ in range(self.RUNS):
                started = time.perf_counter()
                result = self.locator.locate(scene, template, threshold=0.85)
                samples.append(time.perf_counter() - started)
                self.assertTrue(result.found, f"timing run failed for {spec['scene']}")
                self.assertLessEqual(_max_delta(_box(result.bbox), expected_box), 5.0,
                                     f"bbox drift during timing for {spec['scene']}")
            all_samples.extend(samples)
            stats = _timing_stats(samples)
            stats.update({"image_size": list(scene.size), "scene": spec["scene"],
                          "target": spec["target"]})
            resolutions[resolution] = stats
        self.results["timing"] = {
            "runs_per_resolution": self.RUNS,
            "resolutions": resolutions,
            "overall": _timing_stats(all_samples),
        }
        self.assertEqual(len(resolutions), 3)
        self.assertTrue(all(stats["avg_ms"] > 0 for stats in resolutions.values()))
        self.assertLess(self.results["timing"]["overall"]["avg_ms"], 5000.0)
        self.assertLess(self.results["timing"]["overall"]["worst_ms"], 10000.0)

    # ------------------------------------------------------------------
    # OCR / model status
    # ------------------------------------------------------------------
    def test_ocr_and_model_status(self):
        model = ModelVisionLocator(api_key="")
        self.results["model"] = {
            "available": model.available,
            "provider": model.provider,
            "model": model.model,
            "reason": model.unavailable_reason,
            "live_call": ("NOT VERIFIED: live model API call intentionally not run in "
                          "this benchmark (requires an approved key and costs money)"),
        }
        self.assertFalse(model.available)
        self.assertIn("No model API key configured", model.unavailable_reason or "")

        ocr = OCRLocator()
        if ocr.available:
            scene = _load("text_scene_900x500.png")
            expected_box = self.expected["scenes"]["text_scene_900x500.png"]["ocr_targets"][
                "Settings"]["bboxes"][0]
            samples = []
            checks = []
            for _ in range(3):
                started = time.perf_counter()
                result = ocr.locate(scene, "Settings", threshold=0.85)
                samples.append(time.perf_counter() - started)
                checks.append(bool(result.found)
                              and _max_delta(_box(result.bbox), expected_box) <= 12.0)
            stats = _timing_stats(samples)
            self.results["ocr"] = {
                "available": True,
                "backend": ocr.backend_name,
                "runs": 3,
                "avg_ms": stats["avg_ms"],
                "worst_ms": stats["worst_ms"],
                "correct": sum(1 for value in checks if value),
                "total": len(checks),
                "tolerance_px": 12.0,
                "confidence_kind": "text_match",
            }
            self.assertGreaterEqual(sum(checks), 2,
                                    "OCR located Settings in fewer than 2/3 runs")
        else:
            self.results["ocr"] = {
                "available": False,
                "backend": None,
                "reason": ocr.unavailable_reason,
                "correct": 0,
                "total": 0,
            }
            self.skipTest(ocr.unavailable_reason or "OCR backend unavailable")


if __name__ == "__main__":
    unittest.main(verbosity=2)
