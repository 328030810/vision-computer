# Locator Engine Benchmark

**Date:** 2026-12-05 (run at 14:55 UTC)
**Source of truth:** `tests/fixtures/benchmark_results.json`
**Runner:** `python -m unittest tests.test_locator_benchmark -v`

All numbers below are measured on real PNG fixtures with real matching code.
No mocks, no fabricated values. The benchmark never calls a paid model API.

---

## 1. Environment

| Component | Version |
|---|---|
| OS | Windows 11 Pro 10.0.26300 |
| Python | 3.12.10 |
| OpenCV (`cv2`) | 5.1.0 |
| NumPy | 2.5.5 |
| Pillow | 12.3.0 |
| Template backend | `opencv` (`cv2.TM_CCOEFF_NORMED`) |
| OCR backend | `windows_media_ocr` (Windows.Media.Ocr via PowerShell WinRT) |
| Tesseract | not installed |
| Model API key | not configured |

---

## 2. Method

### Accuracy set

* 8 screenshots in `tests/fixtures/`:
  * `scene_a_640x480.png` — 5 targets at 1.0x
  * `scene_b_1280x720.png` — 5 targets at 1.25x (3 scored)
  * `scene_c_1920x1080.png` — 5 targets at 1.5x (3 scored)
  * `scene_d_1280x720_native.png` — 5 targets at 1.0x
  * `scene_e_640x480_scaled075.png` — 5 targets at 0.75x (3 scored)
  * `duplicate_scene_640x480.png` — 5 targets plus a duplicate
  * `negative_scene_640x480.png` — red-circle template must NOT be found
  * `text_scene_900x500.png` — OCR text
* 30 positive template/target cases + 1 negative rejection case.
* Correct = `found=True` **and** bbox within **5 px** of the recorded ground
  truth on every edge.
* Default threshold 0.85, multi-scale matching enabled.

### Timing set

* One warm-up call per scene, then **10 timed `locate()` runs** per resolution.
* Scenes/targets: `scene_a` 640x480 red circle, `scene_b` 1280x720 red circle
  (target at 1.25x), `scene_c` 1920x1080 red circle (target at 1.5x).
* Every timed result also had to be found with bbox within 5 px.
* Each call searches five template scales (0.5, 0.75, 1.0, 1.25, 1.5).

---

## 3. Template-matching accuracy

| Metric | Result |
|---|---|
| **Overall accuracy** (positive + negative) | **29 / 31 = 93.5%** |
| Positive cases (bbox ≤ 5 px) | **28 / 30 = 93.3%** |
| Positive success rate (`found=True`, any bbox) | **29 / 30 = 96.7%** |
| Negative rejection (target absent) | **1 / 1 = 100%** |

### Per-target accuracy

| Target | Correct / cases |
|---|---|
| `red_circle` | 6 / 6 |
| `blue_square` | 6 / 6 |
| `green_triangle` | 5 / 6 |
| `settings_text` | 5 / 6 |
| `ok_button` | 6 / 6 |

### Misses (reported verbatim, not hidden)

| Scene | Target | Found | Confidence | Bbox delta |
|---|---|---|---|---|
| `scene_b_1280x720.png` (1.25x) | `settings_text` | **False** | 0.8151 | 1.0 px |
| `scene_c_1920x1080.png` (1.5x) | `green_triangle` | True | 0.9969 | 15.0 px |

Interpretation:

* The scaled **text** target was located within 1 px but scored 0.815, below the
  0.85 threshold. Scaled font rasterization differs from a LANCZOS-resized
  template. Native-resolution text and all scaled shapes except the triangle
  pass. Use OCR for text when DPI may differ.
* The 1.5x **triangle** matched at 1.25x with high confidence. A uniformly
  scaled triangle correlates at multiple sizes because its edges remain
  self-similar. Solid/textured UI templates (circle, square, button, text) are
  not affected.

---

## 4. locate() timing

Multi-scale template matching, OpenCV backend. Lower is better.

| Resolution | Runs | Avg | Median | Worst | Best | Std dev |
|---|---:|---:|---:|---:|---:|---:|
| 640x480 | 10 | **32.23 ms** | 32.97 ms | **34.46 ms** | 29.50 ms | 1.81 ms |
| 1280x720 | 10 | **93.42 ms** | 92.01 ms | **105.79 ms** | 87.32 ms | 4.97 ms |
| 1920x1080 | 10 | **223.79 ms** | 221.91 ms | **235.29 ms** | 213.41 ms | 8.11 ms |
| **Overall** | 30 | **116.48 ms** | 92.01 ms | **235.29 ms** | 29.50 ms | 80.08 ms |

Observations:

* Time scales roughly linearly with pixel count (five template scales per call).
* The 1920x1080 case is ~6.9x the 640x480 case (~9x pixels).
* Worst case in this run: **235.29 ms** at 1920x1080.
* These are single-process measurements with no cache warming beyond one call.
  Expect variance on a busy desktop.

---

## 5. OCR benchmark

Windows.Media.Ocr through `locator/_windows_ocr.ps1`, target `"Settings"` on
`text_scene_900x500.png`, 3 runs, 12 px bbox tolerance.

| Metric | Result |
|---|---|
| Backend | `windows_media_ocr` |
| Accuracy | **3 / 3** (bbox within 12 px) |
| Average latency | **519.25 ms** |
| Worst latency | **523.86 ms** |
| Confidence kind | text-match (1.00 exact / 0.95 case-insensitive) |

OCR latency includes writing a temporary PNG and starting a PowerShell process
for the WinRT bridge. An in-process binding would remove most of this overhead.

Additional real-OCR unit tests (not part of the 3-run benchmark) passed for:
exact text, case-insensitive text, two occurrences (`locate_all`), relative
region search, and not-found behavior.

---

## 6. Model-based locator

| Field | Status |
|---|---|
| Provider | `anthropic` (default) |
| Model | `claude-opus-5-5` |
| API key | **not configured** |
| Availability | **False** |
| Live API call | **NOT VERIFIED** — intentionally not run (requires an approved key; costs money) |
| Accuracy / latency | **NOT VERIFIED** — no key, no fabricated numbers |

Configuration gating and the model-response JSON parser are covered by unit
tests. The OpenAI provider path is also NOT VERIFIED (SDK not installed, no
key).

---

## 7. Other backends

| Path | Status |
|---|---|
| Pure-NumPy template matching (`VISION_MATCH_BACKEND=numpy`) | Verified for correctness on a real fixture; **timing not benchmarked** |
| Tesseract OCR | **NOT VERIFIED end-to-end** — executable not installed; TSV parser unit-tested |
| Windows.Media.Ocr | Verified with real generated text images |
| Model vision (Anthropic) | **NOT VERIFIED** — no key |
| Model vision (OpenAI) | **NOT VERIFIED** — no SDK/key |

---

## 8. Reproduction

```bash
cd C:/Users/weiyi/Temp/VisionComputer

# Regenerate fixtures (already committed; deterministic)
python -m tests.fixtures.generate_fixtures

# Locator correctness suite
python -m unittest tests.test_locator -v

# Benchmark (writes tests/fixtures/benchmark_results.json and prints a summary)
python -m unittest tests.test_locator_benchmark -v
```

The benchmark asserts positive accuracy ≥ 85% and overall accuracy ≥ 85%, and
writes every case (including misses) to the JSON file so numbers can be audited.

---

## 9. Reproducibility notes

* Fixtures are deterministic (no randomness); expected bboxes are recorded in
  `tests/fixtures/expected.json`.
* Timing is machine- and load-dependent. Accuracy numbers should be stable
  within the 5 px tolerance.
* The accuracy set contains synthetic UI scenes. Live-application coverage
  (DPI scaling, multi-monitor, animation, anti-aliasing differences) is Phase 4
  work and is not claimed here.
