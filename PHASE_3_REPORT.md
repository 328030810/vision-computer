# Phase 3 Report — Locator Engine

**Project:** Vision Computer
**Phase:** 3 — Locator Engine
**Date:** 2026-12-05
**Status:** COMPLETE — stopped for approval; Phase 4 not started

---

## 1. Executive summary

The Locator Engine is implemented as an independent visual-positioning layer:

* `ImageLocator` — OpenCV template matching with a pure-NumPy fallback and
  multi-scale search (0.5x, 0.75x, 1.0x, 1.25x, 1.5x).
* `OCRLocator` — real OCR through the Windows built-in Windows.Media.Ocr engine
  (PowerShell WinRT bridge), with a Tesseract CLI fallback and an explicit
  `NOT VERIFIED` mode when no backend exists.
* `ModelVisionLocator` — optional Anthropic/OpenAI visual localization, no
  top-level AI SDK dependency, API key via environment variable; correctly
  reports `NOT VERIFIED` when no key is configured.
* `RegionLocator` — absolute-pixel and relative (0.0–1.0) region search, with
  full-image result coordinates.
* `BaseLocator.wait_until` / `verify` / `verify_result` — timeout-aware polling
  and re-verification around a previously reported location.
* `LocatorResult` — structured result with `target`, `bbox`, `center`,
  `confidence`, `method`, `screenshot_version`, `timestamp`, `success`, `error`,
  plus validation.

No `core/` file was modified. No Locator module imports a Computer backend.
The 18 tools, HTTP/CLI surface, Phase 1 checks and Phase 2 tests still pass.

Measured template-matching accuracy: **29/31 = 93.5%** (positive 28/30 = 93.3%,
negative rejection 1/1). Measured `locate()` overall average **116.48 ms**,
worst **235.29 ms** across 30 timed runs at three resolutions. OCR: **3/3**
real Windows OCR locations, average **519.25 ms**. Live model accuracy/timing
is **NOT VERIFIED** — no API key is configured.

---

## 2. What was implemented

### 2.1 Template matching — `locator/image_locator.py`

* `cv2.matchTemplate(..., TM_CCOEFF_NORMED)` fast path; pure-NumPy FFT
  normalized cross-correlation fallback selected when OpenCV is unavailable or
  `VISION_MATCH_BACKEND=numpy`.
* Multi-scale matching via `match_template_multiscale`:
  * default scales `(0.5, 0.75, 1.0, 1.25, 1.5)`;
  * optional scale derived from PNG `screen` metadata;
  * explicit-scale callers keep the Phase 1 single-scale behavior;
  * ties prefer the scale closest to 1.0;
  * every scale's score is recorded in `details["scales_tried"]`.
* `LocatorResult` output with bbox, center, confidence, method, scale,
  screenshot version, target, timestamp, error.
* `locate_all` with repeated search + non-maximum suppression.
* Template loading/persistence unchanged (`load_template`, `save_template`,
  `list_templates`, `template_path`), preserving `vision_match.py` and the
  existing tools.

### 2.2 Region search — `locator/region_locator.py`

* Absolute-pixel and relative 0.0–1.0 regions, auto-detected or explicit.
* Mapping forms (`x0/y0/x1/y1`, `x/y/width/height`, `box`, `relative` flag).
* Default region and per-call region are intersected; non-overlap raises
  `LocatorError`.
* Results use full-screenshot coordinates.
* `wait_until` resolves relative regions per captured frame.
* `resolve_region()` public helper.

### 2.3 OCR — `locator/ocr_locator.py` + `locator/_windows_ocr.ps1`

* Windows.Media.Ocr is called through a PowerShell WinRT bridge
  (`_windows_ocr.ps1`), returning words, line indices, bboxes and language.
* Tesseract CLI backend (`--psm 6 tsv`) with a tested TSV parser.
* Backend selection: Windows OCR → Tesseract → unavailable; override with
  `VISION_OCR_BACKEND`.
* Text matching across single words and multi-word spans within a line:
  exact 1.00, case-insensitive 0.95, normalized 0.90, partial 0.80.
* `locate_all` with overlap suppression; absolute/relative region support;
  offsets returned to full-image coordinates.
* Unavailable backend: `available=False`, reason starts `NOT VERIFIED:`,
  `locate` raises `LocatorError` with `details["not_verified"]=True`.

### 2.4 Model-based vision — `locator/model_locator.py`

* Optional `ModelVisionLocator`; Anthropic (`claude-opus-5-5` default) and
  OpenAI (`gpt-4o` default) providers.
* API key/model/provider resolution from `ANTHROPIC_API_KEY`,
  `OPENAI_API_KEY`, `VISION_MODEL_API_KEY`, `VISION_LOCATOR_MODEL`,
  `VISION_LOCATOR_PROVIDER`.
* JPEG base64 screenshot + target description; strict JSON response prompt.
* Response parser tolerates prose/fences, supports multiple bbox shapes,
  percentage confidence and missing fields.
* Bbox clamped to the image/crop; region offset applied.
* No top-level AI SDK import; SDK imported only inside the provider call.
* No key: `NOT VERIFIED: No model API key configured`, no network call.

### 2.5 Result contract and validation — `locator/base.py`

* `LocatorResult(LocateResult)` adds `target`, `timestamp`, `error` and a
  `success` alias of `found`; `center` is inherited.
* `validate_locator_result` checks every required field, ranges, bbox bounds,
  success/error consistency, and JSON-safe `to_dict`.
* `ensure_valid_locator_result` raises `LocatorError` with structured details.
* All four locators validate their output before returning.

### 2.6 Wait / verify — `locator/base.py`

* Generic `wait_until`: capture at least once (even `timeout=0`), poll interval,
  timeout, `present=True/False`, `should_stop`, returns the last result on
  timeout with `matched=False`.
* Template preparation hook loads file templates once per wait, not per poll.
* `verify`: present/absent assertion with a structured `VerifyResult`.
* `verify_result`: expands the expected bbox by `tolerance_px`, re-locates in
  that region on a new screenshot, and succeeds only if the fresh match centre
  is within tolerance. Reports `center_distance_px`.

### 2.7 Registry and exports

* `locator/__init__.py` exports the new classes and registers `ocr` and `model`
  alongside `image`/`region`.
* `runtime/__init__.py` built-in locator list updated so `force=True`
  re-registration also refreshes OCR/model.
* Auto-selection still resolves to `image`; no existing behavior changed.

---

## 3. Files created / modified

### Created

| File | Contents |
|---|---|
| `locator/ocr_locator.py` | OCR backends, text matcher, `OCRLocator` |
| `locator/model_locator.py` | `ModelVisionLocator`, response parser, provider config |
| `locator/_windows_ocr.ps1` | Windows.Media.Ocr WinRT bridge |
| `tests/test_locator.py` | 49 locator tests (accuracy, multi-scale, region, wait, verify, result, OCR, model, independence) |
| `tests/test_locator_benchmark.py` | Accuracy + timing benchmark, writes JSON |
| `tests/fixtures/__init__.py` | Fixture package |
| `tests/fixtures/generate_fixtures.py` | Deterministic fixture generator |
| `tests/fixtures/expected.json` | Recorded bboxes, scales, OCR glyph boxes |
| `tests/fixtures/benchmark_results.json` | Latest benchmark output |
| `tests/fixtures/scene_a_640x480.png` | 640x480 UI scene, 5 targets |
| `tests/fixtures/scene_b_1280x720.png` | 1280x720 scene, targets at 1.25x |
| `tests/fixtures/scene_c_1920x1080.png` | 1920x1080 scene, targets at 1.5x |
| `tests/fixtures/scene_d_1280x720_native.png` | 1280x720 scene, native targets |
| `tests/fixtures/scene_e_640x480_scaled075.png` | 640x480 scene, targets at 0.75x |
| `tests/fixtures/duplicate_scene_640x480.png` | Two identical blue squares |
| `tests/fixtures/negative_scene_640x480.png` | No red-circle / blue-square targets |
| `tests/fixtures/text_scene_900x500.png` | Text scene (two "Settings", "Cancel", "File", "Edit") |
| `tests/fixtures/template_*.png` (5) | Red circle, blue square, green triangle, Settings, OK button |
| `PHASE_3_REPORT.md` | This report |
| `LOCATOR_ENGINE_SPEC.md` | Locator design/result/method/error spec |
| `LOCATOR_BENCHMARK.md` | Accuracy/timing report |

### Modified

| File | Change |
|---|---|
| `locator/base.py` | Rewritten: `LocatorResult`, validation, region helpers, `wait_until`, `verify`, `verify_result`, lifecycle |
| `locator/image_locator.py` | Multi-scale matching, scale candidates, `LocatorResult`, validation, base wait/verify, exports |
| `locator/region_locator.py` | Rewritten: relative/absolute regions, per-frame wait, resolve helper |
| `locator/__init__.py` | Export OCR/model/result APIs; register 4 locators |
| `runtime/__init__.py` | `_BUILTIN_LOCATORS` includes `ocr`, `model` for `force=True` |

### Not modified

* `core/` — remains stdlib-only and untouched.
* `interfaces/` — `LocatorInterface` unchanged; implementations are additive.
* `computer/`, `computer_tools.py`, `computer_server.py`, CLI entry points.
* Existing public tool/HTTP/CLI contracts.

---

## 4. Test results

### 4.1 Phase 3 suites

| Suite | Total | Passed | Failed | Skipped / NOT VERIFIED |
|---|---:|---:|---:|---:|
| `tests.test_locator` | 51 | 50 | 0 | 1 |
| `tests.test_locator_benchmark` | 3 | 3 | 0 | 0 |
| **Phase 3 total** | **54** | **53** | **0** | **1** |

The single skipped test is
`test_live_api_call_not_verified_without_key`:
**NOT VERIFIED — No model API key configured; live model accuracy/timing not
measured.** No paid API call was attempted.

Test categories in `tests.test_locator`:

| Category | Tests | Result |
|---|---:|---|
| Fixtures and expected bboxes | 2 | PASS |
| Exact template accuracy + NumPy fallback | 7 | PASS |
| Multi-scale matching | 3 | PASS |
| Region locator (absolute/relative/intersection) | 7 | PASS |
| `wait_until` (present, timeout, zero timeout, disappear, cancel) | 6 | PASS |
| `verify` / `verify_result` | 4 | PASS |
| Result contract / validation | 5 | PASS |
| OCR (Windows real OCR, parser, unavailable) | 8 | PASS |
| Model locator config/parser | 7 | 6 PASS, 1 NOT VERIFIED |
| Architectural independence | 2 | PASS |

Real-code coverage highlights:

* Exact matching bbox error: **0 px** on all five 1.0x targets.
* Scaled matching bbox error: **0 px** on 0.75x, 1.25x and 1.5x circle/square
  targets.
* `locate_all` found both duplicate blue squares.
* Net negative scene correctly rejected (best 0.68 < 0.85).
* Pure-NumPy fallback path located a real target (forced via
  `VISION_MATCH_BACKEND=numpy`).
* Windows OCR located "Settings" at both positions and matched a relative
  region; case-insensitive and not-found paths exercised.
* `wait_until(timeout=0)` performed exactly one capture; timeout returned the
  last failure; cancellation returned `stopped=True`.
* `verify_result` accepted an unchanged target and rejected a moved target.

### 4.2 Regression / acceptance checks

| Check | Result |
|---|---|
| `python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"` | exit 0 |
| `python -m computer_server --list-tools mcp` | **18 tools** |
| `python verify_phase1.py` | **22/22 checks passed** |
| `python -m unittest tests.test_computer` | **35 tests OK** |
| `python -m unittest tests.test_computer_integration` | **15 tests OK (2 environment skips)** |
| HTTP smoke test (`--http ... --dry-run --no-auth`) | `/health` 200, `/tools?format=mcp` **18 tools**, `/openapi.json` 200 |
| Locator architecture: no Computer imports | PASS |
| Locator imports without AI SDKs | PASS |
| `python -m unittest tests.test_locator` | **51 tests OK (1 NOT VERIFIED skip)** |
| `python -m unittest tests.test_locator_benchmark` | **3 tests OK** |
| `python -m unittest discover -s tests` (all suites) | **104 tests OK (3 environment/NOT VERIFIED skips)** |

### 4.3 NOT VERIFIED items (explicit)

| Item | Reason |
|---|---|
| Live model API accuracy / latency / cost | No API key configured; intentionally not called |
| OpenAI model provider end-to-end | `openai` SDK not installed and no key |
| Tesseract end-to-end | `tesseract` executable not installed; TSV parser only |
| Pure-NumPy fallback timing | Correctness verified; benchmark uses OpenCV only |
| Real desktop applications / DPI / multi-monitor OCR | Fixtures are generated UI scenes, not live apps |
| Windows OCR on non-Windows / PowerShell-less hosts | Bridge requires Windows + PowerShell 5.1 |

---

## 5. Benchmark results

Full details in `LOCATOR_BENCHMARK.md`; source data in
`tests/fixtures/benchmark_results.json`.

### Accuracy

| Metric | Result |
|---|---|
| Overall (31 cases incl. negative) | **29/31 = 93.5%** |
| Positive template cases (bbox ≤ 5 px) | **28/30 = 93.3%** |
| Positive `found` rate | **29/30 = 96.7%** |
| Negative rejection | **1/1 = 100%** |

Per target: red circle 6/6, blue square 6/6, green triangle 5/6,
settings text 5/6, OK button 6/6.

Misses:

1. 1.25x Settings text — correct location (1 px) but confidence **0.815** <
   threshold 0.85 → reported `found=False`.
2. 1.5x green triangle — matched at 1.25x with confidence 0.997, bbox off by
   **15 px**.

### Timing (`locate()`, 10 runs per resolution, 5 scales)

| Resolution | Avg | Worst |
|---|---:|---:|
| 640x480 | **32.23 ms** | **34.46 ms** |
| 1280x720 | **93.42 ms** | **105.79 ms** |
| 1920x1080 | **223.79 ms** | **235.29 ms** |
| **Overall (30 runs)** | **116.48 ms** | **235.29 ms** |

Environment: Python 3.12.10, OpenCV 5.1.0, NumPy 2.5.5, Windows 11.
Latest recorded run: 2026-12-05 14:55 UTC (source:
`tests/fixtures/benchmark_results.json`).

### OCR

| Metric | Result |
|---|---|
| Backend | `windows_media_ocr` (real Windows.Media.Ocr) |
| Accuracy | **3/3** within 12 px |
| Average | **519.25 ms** |
| Worst | **523.86 ms** |

### Model

**NOT VERIFIED** — no API key. No accuracy or latency number is claimed.

---

## 6. Known issues and limitations

1. **Scaled text threshold miss.** A 1.25x text template was located within
   1 px but scored 0.815. Scaled font rasterization does not match a
   LANCZOS-resized crop closely enough at the default 0.85 threshold. Use OCR
   for text or native-resolution templates.
2. **Multi-scale ambiguity on geometric shapes.** A 1.5x triangle matched at
   1.25x with high confidence and a 15 px bbox error. Uniformly scaled
   self-similar shapes can correlate at multiple scales. Circles, squares,
   buttons and text performed correctly.
3. **OCR exact-match policy.** Windows OCR misread `"Cancel"` as `"CanceI"` in
   one tight crop. The locator intentionally does not fabricate a match from an
   approximate string; callers can use a larger region or clearer rendering.
4. **OCR startup cost.** Each OCR call starts PowerShell for the WinRT bridge
   (~0.5 s including temp PNG). An in-process binding would be faster.
5. **Model locator untested live.** Configuration gating and response parsing
   are tested; real accuracy, latency, refusal behavior, and cost are unknown.
   The OpenAI path is likewise untested.
6. **Tesseract untested end-to-end.** The binary is absent; only the TSV parser
   is tested.
7. **NumPy fallback performance.** Correctness is tested by forcing the backend;
   speed at 1920x1080 is not benchmarked and may be much slower than OpenCV.
8. **Synthetic fixtures.** The 8 screenshots are generated UI scenes. Live
   application rendering, DPI scaling, multi-monitor origins, transparency and
   animation are not covered.
9. **Threshold semantics.** Below-threshold matches are returned with real bbox
   and confidence plus `success=False` and `error`; callers must check
   `success`, not just bbox presence.
10. **PowerShell bridge dependency.** Windows OCR requires Windows PowerShell
    (`powershell.exe`). A Windows install with it removed falls back to
    Tesseract or NOT VERIFIED.

---

## 7. Next steps (proposals only — Phase 4 not started)

1. **Live model evaluation** with an explicitly approved, cost-capped API key:
   measure accuracy/latency on the fixture set plus real screenshots; test
   refusal and malformed-JSON handling.
2. **OCR improvements**: in-process Windows.Media.Ocr binding (`winsdk`/`winrt`)
   or a Tesseract installation; crop upscaling and binarization; fuzzy text
   matching with clearly labeled similarity confidence.
3. **Template matching improvements**: scale-space peak selection, edge/gradient
   templates for geometric shapes, per-scale thresholds, template result caching
   keyed by `screenshot_version`.
4. **Accessibility/UIA locator** as a fifth implementation of the same
   `LocatorInterface`, independent of Computer.
5. **Real-desktop validation**: DPI scaling, multi-monitor, browser/Electron
   apps, animated content, and OCR of localized text.
6. **Integration ergonomics**: optional helper that combines locate + click via
   the Computer port (still two independent objects), if Phase 4 scope requires
   it.
7. **Performance**: benchmark the NumPy fallback; consider template pyramid or
   ROI prediction for 4K screens.

---

## 8. Phase gate

Phase 3 is complete. No Phase 4 work has started. Awaiting review/approval of:

* `PHASE_3_REPORT.md`
* `LOCATOR_ENGINE_SPEC.md`
* `LOCATOR_BENCHMARK.md`
* `locator/` implementation and `tests/` additions
