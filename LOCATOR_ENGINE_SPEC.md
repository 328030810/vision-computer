# Locator Engine Specification

**Project:** Vision Computer
**Phase:** 3 — Locator Engine
**Date:** 2026-12-05
**Status:** Implemented; awaiting Phase 4 approval

---

## 1. Purpose

The Locator Engine answers **where** a target is on a screenshot. It is
deliberately independent from the Computer Engine, which answers **how to act**.
Callers can locate a target without creating a Computer, and a Computer can
consume a Locator result (bbox / centre / confidence) without importing any
Locator internals.

The engine provides four locators behind one contract:

| Locator | Method value | Algorithm |
|---|---|---|
| `ImageLocator` | `template_match` | OpenCV `TM_CCOEFF_NORMED`, pure-NumPy FFT fallback, multi-scale 0.5x–1.5x |
| `RegionLocator` | `region(<inner>)` | Constrains any locator to an absolute or relative rectangle |
| `OCRLocator` | `ocr` | Windows.Media.Ocr (PowerShell WinRT bridge) or Tesseract CLI |
| `ModelVisionLocator` | `model_vision` | Optional multimodal model (Anthropic / OpenAI), lazy SDK import |

---

## 2. Independence and layering

```
core/ + interfaces/          <- stdlib only, untouched by Phase 3
        ^
        |
    locator/                 <- Locator Engine (no Computer backend imports)
        ^                     optional lazy provider SDKs (model locator only)
        |
computer/ runtime/ computer_tools/ ...   <- existing Computer Engine, unchanged
```

Guarantees enforced by tests (`TestLocatorIndependence`):

* No file under `locator/` imports `computer`, `computer_core`,
  `computer_tools`, `computer_server`, `computer_windows` or `pyautogui`.
* `model_locator.py` has **no top-level** `anthropic` / `openai` import. The SDK
  is imported only inside the provider call, so importing `locator` never
  requires an AI dependency.
* `core/` is unchanged and remains stdlib-only.
* Locator lifecycle is its own (`Lifecycle("locator:<name>")`), not tied to any
  Computer.

---

## 3. Package layout

| File | Purpose |
|---|---|
| `locator/base.py` | `LocatorResult`, validation, region parsing, generic `wait_until`, `verify`, `verify_result`, lifecycle/bookkeeping |
| `locator/image_locator.py` | Template matching, OpenCV/NumPy backends, multi-scale, `locate_all` |
| `locator/region_locator.py` | Wrapper that intersects absolute/relative regions |
| `locator/ocr_locator.py` | OCR backends, text matching, OCR result model |
| `locator/_windows_ocr.ps1` | Windows.Media.Ocr WinRT bridge |
| `locator/model_locator.py` | Optional multimodal model localization + response parser |
| `locator/__init__.py` | Stable public exports and registry registration |

---

## 4. Result contract

Every locator returns `locator.base.LocatorResult`, a subclass of
`core.models.LocateResult`. The subclass is additive: existing code that expects
a `LocateResult` keeps working, while Phase 3 consumers get the required fields.

### 4.1 Required fields

| Field | Type | Meaning |
|---|---|---|
| `target` | `str` | What was searched for: template label, OCR text, or model description |
| `bbox` | `core.models.BBox` | Axis-aligned box in full-screenshot pixels |
| `center` | `(float, float)` | Property: bbox centre, ready to pass to `Computer.click(x, y)` |
| `confidence` | `float` | Match score. Template NCC in `[-1, 1]`; OCR text-match and model confidence in `[0, 1]` |
| `method` | `str` | `template_match`, `ocr`, `model_vision`, or `region(<inner>)` |
| `screenshot_version` | `int \| None` | Version of the `Screenshot` the result refers to |
| `timestamp` | `float` | Wall-clock seconds when the result was produced |
| `success` | `bool` | Alias of `found` |
| `error` | `str \| None` | Human-readable failure reason; `None` on success |

Additive fields kept from Phase 1/2: `found`, `template_size`, `scale`,
`details`.

### 4.2 Serialized form

`LocatorResult.to_dict()` is JSON-safe and contains every required field:

```json
{
  "found": true,
  "success": true,
  "target": "template:60x60",
  "bbox": {"x": 80.0, "y": 80.0, "width": 60.0, "height": 60.0},
  "center": [110.0, 110.0],
  "confidence": 0.9821,
  "method": "template_match",
  "screenshot_version": 42,
  "timestamp": 1796481280.054268,
  "error": null,
  "template_size": [75, 75],
  "scale": [1.25, 1.25],
  "details": {
    "backend": "opencv",
    "threshold": 0.85,
    "multi_scale": true,
    "scales_tried": [[0.5, 0.5, 0.61], [0.75, 0.75, 0.6], [1.0, 1.0, 0.59],
                     [1.25, 1.25, 0.982], [1.5, 1.5, 0.61]],
    "region": null
  }
}
```

### 4.3 Validation

`validate_locator_result(result, image_size=None)` returns a list of contract
violations (empty = valid). It checks:

* non-empty `target` and `method`;
* `bbox` is a `BBox`, finite, non-negative size, optionally inside the image;
* finite `confidence` in `[-1, 1]`;
* positive finite `timestamp`;
* `screenshot_version` is `None` or a non-negative int;
* `success`/`found` are booleans and agree;
* success carries no error, failure carries a non-empty error;
* `center` is a finite `(x, y)` pair.

`ensure_valid_locator_result(...)` raises `LocatorError` with structured
details. Every built-in locator validates its own output before returning.

### 4.4 Threshold semantics

The best candidate is always returned. `found`/`success` is true only when its
confidence reaches `threshold`; a below-threshold result still reports the best
`bbox` and `confidence`, plus an explanatory `error`. This matches the Phase 2
`LocateResult` contract and lets callers tune thresholds without losing
diagnostics.

---

## 5. ImageLocator (template matching)

### 5.1 Signature

```python
ImageLocator(template_dir="templates", *, storage=None)

locate(image, template, *, threshold=0.85, region=None, scale=None,
       screenshot_version=None, multi_scale=None, scales=None) -> LocatorResult
locate_all(image, template, *, threshold=0.85, region=None, scale=None,
           max_results=10, screenshot_version=None, multi_scale=None,
           scales=None) -> list[LocatorResult]
```

`image` may be a PIL image, a `core.models.Screenshot`, or anything exposing
`convert`/`width`/`height`. `template` may be:

* a PIL image;
* a path (absolute/relative);
* a bare template name resolved under `template_dir` (`"ok"` → `ok.png`);
* a `(image, recorded_screenshot_size)` pair (used by `wait_until` to load once).

### 5.2 Backends

1. OpenCV: `cv2.matchTemplate(..., cv2.TM_CCOEFF_NORMED)` (default when
   `cv2` is importable).
2. Pure NumPy FFT normalized cross-correlation (same score semantics).
3. Neither: `MatchError` telling the user to install `opencv-python`.

Force the fallback with `VISION_MATCH_BACKEND=numpy`. This path is covered by a
real-image test (`test_pure_numpy_fallback_backend`).

Templates whose grayscale standard deviation is below 2.0 are rejected with
`MatchError` because normalized correlation is undefined for near-uniform
patches.

### 5.3 Multi-scale

Default scales: **0.5, 0.75, 1.0, 1.25, 1.5**.

* `scale=None, multi_scale=None` → multi-scale. A scale derived from PNG
  `screen` metadata is prepended when available.
* Explicit `scale` → historical single-scale behaviour.
* Explicit `scale` + `multi_scale=True` → explicit scale plus the default set.
* `multi_scale=False` → one scale only (explicit, metadata-derived, or 1.0).
* `scales=[...]` replaces the default set when multi-scale is active.

Candidate scores are compared; ties prefer the scale closest to 1.0, keeping
exact-size matches centred and stable. The chosen scale and every scale's score
are reported in `details`.

### 5.4 Regions

`region` is absolute screenshot pixels `(x0, y0, x1, y1)`. The region is cropped
before matching; returned boxes are translated back to full-screenshot
coordinates. A region smaller than the template yields a clean `found=False`
result with error `template is larger than the search region at every scale`.

### 5.5 locate_all

Repeated best-match search with non-maximum suppression by painting each
accepted match (plus 2 px) with the template's mean grey. Returns up to
`max_results` non-overlapping matches, best first.

---

## 6. RegionLocator

```python
RegionLocator(locator=None, region=None, *, relative=None, template_dir="templates")
```

* Wraps any `LocatorInterface`; default inner is `ImageLocator`.
* Region forms:
  * absolute `(x0, y0, x1, y1)` in pixels;
  * relative `(x0, y0, x1, y1)` with all values in `[0, 1]` (auto-detected);
  * `{"x0": ..., "y0": ..., "x1": ..., "y1": ...}`;
  * `{"x": ..., "y": ..., "width": ..., "height": ...}`;
  * any mapping plus `"relative": true/false`, or a `"box"` list.
* Constructor `relative=` forces interpretation of the default region;
  per-call regions auto-detect or accept a mapping flag.
* A per-call region is **intersected** with the default region. Non-overlap
  raises `LocatorError`.
* Returned coordinates are always full-screenshot coordinates.
* `wait_until` resolves relative regions per captured frame, so window-size
  changes between polls are handled.
* `resolve_region(image, region=None)` exposes the resolved pixel rectangle.

`parse_region(region, image_size, relative=None, clip=True)` is the shared
helper. Absolute regions are clipped to the image by default; empty regions
raise `LocatorError`.

---

## 7. OCRLocator

### 7.1 Backends

Selection order (override with `VISION_OCR_BACKEND=windows|tesseract|none`):

1. **Windows.Media.Ocr** on Windows, invoked through
   `locator/_windows_ocr.ps1` (PowerShell WinRT bridge). Requires no Python
   package; returns words with pixel bboxes, line indices and language.
2. **Tesseract CLI** (`tesseract image stdout -l eng --psm 6 tsv`) when the
   executable is on `PATH`.
3. None: the locator deactivates; `available=False`,
   `unavailable_reason` starts with `NOT VERIFIED:`, and `locate` raises
   `LocatorError` with `details["not_verified"]=True`.

The Python `winrt` package is not required; the bridge calls the Windows OCR
engine directly. Tesseract was not installed in the test environment, so its
end-to-end path is **NOT VERIFIED**; its TSV parser is unit-tested.

### 7.2 Text matching

`template` is the text to find: `"Settings"`, `{"text": "Settings"}`, or a list
of tokens. Recognition produces words grouped into lines. Candidate spans of
1..N+1 words (N = target token count) are compared, plus a whole-line fallback.

Reported `confidence` is a **text-match** score, not a fabricated OCR engine
confidence:

| Condition | Confidence |
|---|---|
| Exact case-sensitive equality | 1.00 |
| Case-insensitive equality | 0.95 |
| Whitespace/punctuation-normalized equality | 0.90 |
| Partial containment | 0.80 |

Engine confidence values (Tesseract) are preserved in
`details["ocr_confidence"]`; Windows.Media.Ocr does not expose per-word
confidence, so that field is `null`.

Overlapping duplicate matches are suppressed by bbox IoU > 0.5. `locate_all`
returns every match at/above threshold, best first.

### 7.3 Regions

Regions use `parse_region`, so absolute and relative rectangles are supported.
The image is cropped before OCR and word boxes are offset back to full-image
coordinates. Region cropping can change OCR segmentation slightly; coordinates
remain correct.

### 7.4 Result details

`details` includes `backend`, `engine`, `language`, `threshold`,
`confidence_kind="text_match"`, `ocr_text` (truncated), `matched_text`,
`match_kind`, `ocr_confidence`, `match_count`, and the requested region.

---

## 8. ModelVisionLocator

### 8.1 Configuration

| Environment variable | Meaning |
|---|---|
| `VISION_LOCATOR_MODEL` | Model id (falls back to `VISION_MODEL`) |
| `VISION_LOCATOR_PROVIDER` | `anthropic` or `openai` (inferred from model if omitted) |
| `VISION_MODEL_API_KEY` | Provider-neutral key |
| `ANTHROPIC_API_KEY` | Anthropic key |
| `OPENAI_API_KEY` | OpenAI key |

Constructor arguments override the environment. A model may be written as
`anthropic:claude-opus-5-5` or `openai:gpt-4o`. Defaults:
`claude-opus-5-5` for Anthropic, `gpt-4o` for OpenAI. Keys are never logged or
included in `describe()` / results.

Provider SDKs are imported lazily inside the request. Without a key or SDK the
locator is unavailable with `unavailable_reason` beginning `NOT VERIFIED:`;
`locate` raises `LocatorError` with `details["not_verified"]=True`.

### 8.2 Protocol

1. Convert the screenshot (or requested crop) to JPEG (quality 90), base64.
2. Send image + target description. The prompt treats image text as data, asks
   for one compact JSON object, and defines pixel coordinates.
3. Parse the first JSON locator object, tolerating prose / fenced code.
4. Normalize `bbox` forms (`[x0,y0,x1,y1]`, `{x,y,width,height}`,
   `{x0,y0,x1,y1}`), clamp to the crop, add the crop offset.
5. `found = model.found AND valid bbox AND confidence >= threshold`.
6. Confidence is the model-reported value, normalized to `[0, 1]`
   (percentages accepted). It is never inferred from bbox size.

`details` includes provider, model, model reason, reported confidence, latency,
and the raw response (truncated to 2000 chars).

### 8.3 Verification status

No API key is configured in this environment. Configuration gating and response
parsing are unit-tested; **live model accuracy, latency and cost are NOT
VERIFIED**. The OpenAI provider path is additionally NOT VERIFIED because the
`openai` SDK is not installed.

---

## 9. wait_until

Implemented once in `BaseLocator`; `RegionLocator` supplies a per-frame region
variant.

```python
wait_until(capture, template, *, timeout=10.0, threshold=0.85, region=None,
           scale=None, present=True, poll=0.1, screenshot_version=None,
           should_stop=None) -> WaitResult
```

Algorithm:

```
prepared = prepare_template(template)       # load files once, not per poll
started  = monotonic(); deadline = started + max(0, timeout)
loop:
    frame  = capture()                       # always at least once
    result = locate(frame, prepared, ...)
    attempts += 1
    if result.found == present: return matched=True with result
    if should_stop and should_stop(): return matched=False, stopped=True
    if monotonic() >= deadline: return matched=False with last result
    sleep(min(poll, deadline - monotonic()))
```

* `timeout=0` still performs exactly one capture.
* On timeout the last `LocateResult` is returned unchanged. When waiting for
  presence, that result has `success=False` and an `error`.
* `present=False` waits for disappearance; the last result may still be a
  successful detection if the target never disappeared.
* `WaitResult.elapsed` uses a monotonic clock; `attempts` counts captures.

---

## 10. verify and verify_result

### 10.1 verify (template present/absent)

```python
verify(image, template, *, threshold=0.85, region=None, scale=None,
       screenshot_version=None, expected_present=True) -> VerifyResult
```

Runs `locate` and compares `found` with `expected_present`. It does not raise on
a boolean mismatch; invalid input/backend errors still raise.

### 10.2 verify_result (still at the reported location)

```python
verify_result(image, template, expected, *, threshold=0.85, tolerance_px=8.0,
              scale=None, screenshot_version=None) -> VerifyResult
```

1. Reject an expected result with no valid bbox.
2. Build a search region = `expected.bbox` expanded by `tolerance_px`, clipped
   to the new image.
3. Re-run `locate` only inside that region.
4. Success requires a fresh match **and** centre distance
   `<= tolerance_px`.
5. Add `verification`, `expected_bbox`, `center_distance_px` and
   `tolerance_px` to the fresh result's details.

This detects both disappearance and movement beyond tolerance. `verify_at` is
an alias.

---

## 11. Error handling

| Situation | Exception | Notes |
|---|---|---|
| No numpy/OpenCV backend | `MatchError` | Message asks to install `opencv-python` |
| Near-uniform template | `MatchError` | NCC undefined; choose a textured region |
| Template larger than search area | normal `LocatorResult` | `found=False`, empty bbox, explanatory error |
| Invalid/empty region | `LocatorError` | Includes clipped/raw region |
| OCR backend unavailable | `LocatorError` | `NOT VERIFIED`, `details.not_verified=True` |
| OCR subprocess failure/timeout | `LocatorError` | Includes return code and stderr tail |
| Model key/SDK unavailable | `LocatorError` | `NOT VERIFIED`, provider/model details |
| Model response has no JSON object | `LocatorError` | Raw response included (truncated) |
| Model bbox invalid/empty after clamp | normal `LocatorResult` | `found=False`, explanatory error |
| Invalid LocatorResult | `LocatorError` | `details.problems` lists every violation |
| Invalid template name/path | `MatchError` | Existing Phase 1 behaviour preserved |

`MatchError` is a subclass of `LocatorError`, so callers can catch the base
class without losing legacy compatibility.

---

## 12. Using results with the Computer Engine

The two engines stay independent but interoperate through data:

```python
from locator import ImageLocator
from runtime import register_builtin_adapters
from runtime.computer_registry import computer_registry

register_builtin_adapters()
locator = ImageLocator("templates")
computer = computer_registry.create("auto", delay=0.0)

shot = computer.get_screenshot()             # core.models.Screenshot
result = locator.locate(shot, "ok_button")   # bbox/centre in screenshot pixels

if result.success:
    computer.click(*result.center)           # Locator -> Computer by coordinates
elif result.error:
    log.warning("locate failed: %s", result.error)
```

No Locator imports a Computer; no Computer imports a Locator. The hand-off is
the structured result (`bbox`, `center`, `confidence`, `screenshot_version`).
Consumers must check `result.screenshot_version` against the frame they intend
to act on when captures are asynchronous.

Other examples:

```python
# Wait for a target to appear (poll a capture callable)
waited = locator.wait_until(computer.get_screenshot, "ok_button",
                            timeout=5.0, threshold=0.9, poll=0.1)
if waited.matched:
    print(waited.result.center, waited.attempts, waited.elapsed)

# Verify a previous result is still valid on a fresh screenshot
fresh = computer.get_screenshot()
check = locator.verify_result(fresh, "ok_button", result, tolerance_px=8)
if not check.ok:
    print(check.message, check.result.details["center_distance_px"])

# Region-constrained search, relative coordinates
from locator import RegionLocator
sidebar = RegionLocator(locator, region=(0.0, 0.0, 0.25, 1.0))
hit = sidebar.locate(shot, "ok_button")

# OCR
from locator import OCRLocator
text_hit = OCRLocator().locate(shot, "Settings")

# Model vision (requires a key)
from locator import ModelVisionLocator
model = ModelVisionLocator()          # reads env
if model.available:
    guess = model.locate(shot, "the blue submit button")
```

---

## 13. Testing and fixtures

* `tests/fixtures/` contains **8 real PNG screenshots** (640x480, 1280x720,
  1920x1080, native/scaled variants, a negative scene, a duplicate-target scene,
  and a text scene), **5 template crops**, and `expected.json` with recorded
  bboxes and scales.
* `tests/fixtures/generate_fixtures.py` deterministically regenerates the set.
* `tests/test_locator.py` covers accuracy, multi-scale, regions, wait/verify,
  result validation, OCR, model gating/parsing and architectural independence.
* `tests/test_locator_benchmark.py` measures accuracy and timing; results are
  written to `tests/fixtures/benchmark_results.json`.
* See `LOCATOR_BENCHMARK.md` for measured numbers and `PHASE_3_REPORT.md` for
  pass/fail/NOT VERIFIED counts.

---

## 14. Compatibility

* `ImageLocator` keeps the Phase 1 public behaviour: `load_template`,
  `list_templates`, `save_template`, `template_path`, `match_template`,
  `wait_for_image`, and the `vision_match` re-exports.
* `LocateResult` remains the base type of every result; `.found`, `.bbox`,
  `.center`, `.confidence`, `.method`, `.screenshot_version`, `.to_dict()` still
  work.
* Existing tools (`find_image`, `wait_for_image`, `click_image`, ...) pass an
  explicit scale, so they keep single-scale matching.
* The 18 tools, HTTP endpoints, CLI commands and Phase 1/2 checks are unchanged.
* `runtime.register_builtin_adapters(force=True)` now also replaces the
  `ocr` / `model` registry entries.

---

## 15. Known limitations / not verified

1. **Live model API**: no key in this environment; accuracy, latency and cost
   are NOT VERIFIED. Only configuration gating and response parsing are tested.
2. **OpenAI provider**: SDK not installed and no key; NOT VERIFIED.
3. **Tesseract end-to-end**: executable not installed; parser unit-tested only.
4. **OCR engine accuracy**: Windows OCR misread one fixture word
   (`"Cancel"` → `"CanceI"`) in a tight crop. Exact text matching intentionally
   does not fabricate a match; use a larger region or a clearer rendering.
5. **OCR performance**: ~0.5 s per call because each recognition starts a
   PowerShell process. An in-process WinRT binding would be faster.
6. **Scale ambiguity**: a plain triangle matched at 1.25x instead of 1.5x with a
   15 px bbox error (confidence 0.997). Uniformly scaled geometric shapes can
   correlate at multiple sizes; textured UI templates are more reliable.
7. **Scaled text**: a 1.25x text template was located within 1 px but scored
   0.815, below the default 0.85 threshold. Use OCR for text or a native-scale
   template.
8. **NumPy fallback timing** was not benchmarked; only OpenCV timing is
   reported. Correctness of the NumPy path is tested.
9. **Real-desktop coverage**: fixtures are generated UI scenes, not live Windows
   applications. DPI scaling, multi-monitor origins and animated content should
   be validated in Phase 4.
