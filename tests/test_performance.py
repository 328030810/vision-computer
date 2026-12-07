#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 5 performance benchmarks.

Measurements
------------
* **Screenshot latency** — 10 real ``WindowsComputer.get_screenshot()`` calls
  (mss primary + ImageGrab fallback).  On this session-0 host both OS capture
  APIs are rejected, so the benchmark records the 10 failed attempts and marks
  the metric **NOT VERIFIED** with the exact error.  On an interactive desktop
  the same test reports the average successful capture latency.
* **Click latency** — 10 real ``pyautogui.click()`` calls (call-path latency),
  plus the production engine's dry-run dispatch overhead.  Physical input
  delivery is NOT VERIFIED in session 0; the test never injects input on an
  interactive desktop (it skips instead).
* **locate() latency** — real template matching with ``ImageLocator`` at
  640x480, 1280x720 and 1920x1080, 10 runs each, default multi-scale search.
* **Windows backend vs Python overhead** — direct pyautogui call vs
  ``WindowsComputer`` action dispatch vs a trivial Python function call.

Results are written to ``tests/fixtures/phase5_performance.json`` and printed
so ``PHASE_5_REPORT.md`` can quote measured numbers.
"""
from __future__ import annotations

import ctypes
import json
import platform
import statistics
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pyautogui
from PIL import Image, ImageDraw

from vision_computer.computer.windows import WindowsComputer
from vision_computer.locator import ImageLocator
from tests.fixtures.generate_fixtures import FIXTURES_DIR

RESULTS_PATH = FIXTURES_DIR / "phase5_performance.json"
RESULTS: dict = {
    "generated_at": None,
    "environment": {},
    "screenshot": {},
    "click": {},
    "locate": {},
    "overhead": {},
    "notes": [],
}
RUNS = 10


def _environment() -> dict:
    info = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "processor": platform.processor(),
        "pyautogui": getattr(pyautogui, "__version__", "unknown"),
        "display_size": list(pyautogui.size()),
        "session": "unknown",
    }
    try:
        import mss
        info["mss"] = getattr(mss, "__version__", "unknown")
    except Exception:  # noqa: BLE001
        info["mss"] = "missing"
    try:
        import cv2
        info["opencv"] = getattr(cv2, "__version__", "unknown")
    except Exception:  # noqa: BLE001
        info["opencv"] = "missing"
    try:
        import numpy
        info["numpy"] = getattr(numpy, "__version__", "unknown")
    except Exception:  # noqa: BLE001
        info["numpy"] = "missing"
    try:
        foreground = int(ctypes.windll.user32.GetForegroundWindow())
        info["foreground_window"] = foreground
        info["interactive_desktop"] = foreground != 0
        info["session"] = "interactive" if foreground else "session-0/no-input-desktop"
    except Exception:  # noqa: BLE001
        info["interactive_desktop"] = False
    return info


def _stats(samples_ms: list[float]) -> dict:
    if not samples_ms:
        return {"runs": 0}
    return {
        "runs": len(samples_ms),
        "avg_ms": round(statistics.mean(samples_ms), 4),
        "median_ms": round(statistics.median(samples_ms), 4),
        "best_ms": round(min(samples_ms), 4),
        "worst_ms": round(max(samples_ms), 4),
        "stdev_ms": round(statistics.pstdev(samples_ms), 4),
        "samples_ms": [round(v, 4) for v in samples_ms],
    }


def _timed(callable_, runs: int = RUNS) -> list[float]:
    samples = []
    for _ in range(runs):
        started = time.perf_counter()
        callable_()
        samples.append((time.perf_counter() - started) * 1000.0)
    return samples


def _interactive() -> bool:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow()) != 0
    except Exception:  # noqa: BLE001
        return False


def _scene(width: int, height: int):
    """Deterministic textured UI-like scene + 1:1 template."""
    image = Image.new("RGB", (width, height), (28, 32, 38))
    draw = ImageDraw.Draw(image)
    # Background texture (reduces the chance of degenerate matching).
    for x in range(0, width, 40):
        draw.line((x, 0, x, height), fill=(36, 40, 46), width=1)
    for y in range(0, height, 40):
        draw.line((0, y, width, y), fill=(36, 40, 46), width=1)
    bw, bh = 96, 48
    x0, y0 = width // 3, height // 3
    draw.rectangle((x0, y0, x0 + bw, y0 + bh), fill=(210, 60, 60),
                   outline=(255, 255, 255), width=2)
    for x in range(x0 + 6, x0 + bw - 4, 8):
        draw.line((x, y0 + 4, x, y0 + bh - 5), fill=(255, 255, 255), width=2)
    draw.text((x0 + 8, y0 + bh // 2 - 6), "OK", fill=(10, 10, 10))
    template = image.crop((x0, y0, x0 + bw, y0 + bh))
    return image, template, (x0, y0, bw, bh)


class PerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        RESULTS["generated_at"] = datetime.now(timezone.utc).isoformat()
        RESULTS["environment"] = _environment()
        print(f"\n[ENV] {RESULTS['environment']}")

    # ---- screenshot ----------------------------------------------------
    def test_screenshot_latency_10_runs(self):
        computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        samples: list[float] = []
        successes = 0
        errors: list[str] = []
        for _ in range(RUNS):
            started = time.perf_counter()
            try:
                shot = computer.get_screenshot()
            except Exception as exc:  # noqa: BLE001 - environment dependent
                errors.append(f"{type(exc).__name__}: {exc}")
            else:
                successes += 1
                self.assertGreater(shot.width, 0)
            samples.append((time.perf_counter() - started) * 1000.0)
        RESULTS["screenshot"] = {
            "attempts": RUNS,
            "successes": successes,
            "failures": RUNS - successes,
            "attempt_latency": _stats(samples),
            "last_error": errors[-1] if errors else None,
            "status": "VERIFIED" if successes == RUNS else "NOT VERIFIED",
            "reason": (None if successes == RUNS else
                       "mss BitBlt + PIL.ImageGrab are rejected by this "
                       "session-0 desktop; capture attempt latency measured, "
                       "successful screenshot latency unavailable"),
        }
        print(f"\n[SCREENSHOT] successes={successes}/{RUNS} "
              f"attempt_avg={RESULTS['screenshot']['attempt_latency'].get('avg_ms')}ms")
        if successes < RUNS:
            self.skipTest(
                "NOT VERIFIED: screenshot latency unavailable — "
                f"{successes}/{RUNS} captures succeeded on this session; "
                f"last error: {errors[-1] if errors else 'unknown'}"
            )
        self.assertEqual(successes, RUNS)
        print(f"[SCREENSHOT] avg={RESULTS['screenshot']['attempt_latency']['avg_ms']}ms")

    # ---- click ---------------------------------------------------------
    def test_click_latency_10_runs(self):
        if _interactive():
            RESULTS["click"] = {
                "status": "NOT VERIFIED",
                "reason": "interactive desktop detected; real click injection "
                          "requires explicit user approval",
            }
            self.skipTest(
                "NOT VERIFIED: interactive desktop detected; click latency "
                "would inject real input without approval")
        original_failsafe = pyautogui.FAILSAFE
        original_pause = pyautogui.PAUSE
        try:
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = 0.0
            before = tuple(pyautogui.position())
            real = _timed(lambda: pyautogui.click(button="left"))
            after = tuple(pyautogui.position())
        finally:
            pyautogui.FAILSAFE = original_failsafe
            pyautogui.PAUSE = original_pause

        engine = WindowsComputer(dry_run=True, window_backend_factory=None)
        engine.connect()
        try:
            engine_dry = _timed(lambda: engine.click(10, 20))
        finally:
            engine.disconnect()

        RESULTS["click"] = {
            "status": "CALL_PATH_VERIFIED_INJECTION_NOT_VERIFIED",
            "reason": "pyautogui.click() was called for real 10 times but "
                      "session 0 has no interactive input desktop; the call "
                      "latency is measured, physical delivery is NOT VERIFIED",
            "real_pyautogui_click": _stats(real),
            "engine_dry_run_click": _stats(engine_dry),
            "pointer_before": list(before),
            "pointer_after": list(after),
        }
        self.assertEqual(len(real), RUNS)
        self.assertGreater(statistics.mean(real), 0.0)
        print(f"\n[CLICK] real pyautogui avg={RESULTS['click']['real_pyautogui_click']['avg_ms']}ms "
              f"engine dry-run avg={RESULTS['click']['engine_dry_run_click']['avg_ms']}ms")

    # ---- locate --------------------------------------------------------
    def _locate_benchmark(self, width: int, height: int):
        image, template, expected = _scene(width, height)
        locator = ImageLocator()
        # Warm-up (loads OpenCV/numpy code paths once).
        warm = locator.locate(image, template, threshold=0.8)
        self.assertTrue(warm.found, warm.error)

        version = [0]
        results = []

        def _run():
            version[0] += 1
            result = locator.locate(image, template, threshold=0.8,
                                    screenshot_version=version[0])
            results.append(result)

        samples = _timed(_run)
        self.assertEqual(len(samples), RUNS)
        self.assertTrue(all(result.found for result in results))
        for result in results:
            self.assertAlmostEqual(result.bbox.x0, expected[0], delta=2)
            self.assertAlmostEqual(result.bbox.y0, expected[1], delta=2)
            self.assertGreaterEqual(result.confidence, 0.8)

        key = f"{width}x{height}"
        RESULTS["locate"][key] = {
            "resolution": [width, height],
            "runs": RUNS,
            "status": "VERIFIED",
            "found": sum(1 for r in results if r.found),
            "avg_confidence": round(statistics.mean(r.confidence for r in results), 4),
            "expected_bbox": list(expected),
            "timing": _stats(samples),
        }
        print(f"\n[LOCATE {key}] avg={RESULTS['locate'][key]['timing']['avg_ms']}ms "
              f"median={RESULTS['locate'][key]['timing']['median_ms']}ms "
              f"worst={RESULTS['locate'][key]['timing']['worst_ms']}ms")
        return RESULTS["locate"][key]

    def test_locate_latency_640x480(self):
        data = self._locate_benchmark(640, 480)
        self.assertEqual(data["status"], "VERIFIED")

    def test_locate_latency_1280x720(self):
        data = self._locate_benchmark(1280, 720)
        self.assertEqual(data["status"], "VERIFIED")

    def test_locate_latency_1920x1080(self):
        data = self._locate_benchmark(1920, 1080)
        self.assertEqual(data["status"], "VERIFIED")

    # ---- overhead ------------------------------------------------------
    def test_windows_backend_vs_python_overhead(self):
        if _interactive():
            RESULTS["overhead"] = {
                "status": "NOT VERIFIED",
                "reason": "interactive desktop detected; real pointer moves "
                          "require explicit user approval",
            }
            self.skipTest(
                "NOT VERIFIED: interactive desktop detected; pointer-move "
                "overhead would require real input injection")

        def baseline_call():
            return 1 + 2

        original_failsafe = pyautogui.FAILSAFE
        original_pause = pyautogui.PAUSE
        try:
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = 0.0
            direct = _timed(lambda: pyautogui.moveTo(10, 20, duration=0))
        finally:
            pyautogui.FAILSAFE = original_failsafe
            pyautogui.PAUSE = original_pause

        computer = WindowsComputer(dry_run=False, window_backend_factory=None)
        computer.connect()
        computer.executor.move_duration = 0.0
        computer.set_coordinate_mapping(screenshot_size=(1024, 768),
                                        screen_size=(1024, 768))
        try:
            engine_real = _timed(lambda: computer.move(10, 20))
        finally:
            computer.disconnect()

        dry = WindowsComputer(dry_run=True, window_backend_factory=None)
        dry.connect()
        try:
            engine_dry = _timed(lambda: dry.move(10, 20))
        finally:
            dry.disconnect()

        pure = _timed(baseline_call)
        direct_avg = statistics.mean(direct)
        engine_avg = statistics.mean(engine_real)
        dry_avg = statistics.mean(engine_dry)
        pure_avg = statistics.mean(pure)
        RESULTS["overhead"] = {
            "status": "CALL_PATH_VERIFIED_INJECTION_NOT_VERIFIED",
            "reason": "pointer movement effect is NOT VERIFIED in session 0; "
                      "call-path timing is measured with the real engine",
            "python_baseline": _stats(pure),
            "direct_pyautogui_move": _stats(direct),
            "windows_backend_move_dry_run": _stats(engine_dry),
            "windows_backend_move_real_path": _stats(engine_real),
            "engine_overhead_over_direct_ms": round(engine_avg - direct_avg, 4),
            "engine_overhead_over_python_ms": round(engine_avg - pure_avg, 4),
            "dry_run_overhead_over_python_ms": round(dry_avg - pure_avg, 4),
        }
        self.assertGreater(direct_avg, 0.0)
        self.assertGreater(engine_avg, 0.0)
        self.assertLess(engine_avg, 100.0)
        print(f"\n[OVERHEAD] python={pure_avg:.4f}ms direct_pyautogui={direct_avg:.4f}ms "
              f"windows_engine={engine_avg:.4f}ms dry_run={dry_avg:.4f}ms "
              f"(engine-direct={engine_avg - direct_avg:+.4f}ms)")


def tearDownModule():
    RESULTS["notes"] = [
        "Screenshot and physical click delivery are NOT VERIFIED in Windows "
        "session 0 (service window station): BitBlt/ImageGrab and synthetic "
        "input are unavailable. Latencies for those call paths are still "
        "measured and reported.",
        "locate() uses ImageLocator's default multi-scale search (0.5x-1.5x) "
        "on synthetic, real PIL images; the algorithm is not mocked.",
    ]
    try:
        FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
        RESULTS_PATH.write_text(json.dumps(RESULTS, indent=2, ensure_ascii=False),
                                encoding="utf-8")
        print(f"\n[RESULTS] written to {RESULTS_PATH}")
    except Exception as exc:  # noqa: BLE001 - reporting must not fail the suite
        print(f"[RESULTS] could not write {RESULTS_PATH}: {exc}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
