# Phase 2 Report — Computer Engine

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 2 — Computer Engine (unified device control)
**Date:** 2026-12-05
**Status:** **IMPLEMENTATION COMPLETE — awaiting approval. Phase 3 has not started.**
**Companion documents:** `COMPUTER_ENGINE_SPEC.md`, `PLATFORM_TEST_REPORT.md`.

---

## 1. Executive summary

Phase 2 turns the Phase 1 `ComputerInterface` port into a working cross-platform
Computer Engine:

- **Real backend implementations** for Windows, macOS and Linux/X11 built on
  mss (capture), pyautogui (pointer/keyboard/wheel) and pyperclip
  (non-ASCII typing). No engine stubs.
- **Unified data models** in `core/models.py` with validation: `Device`,
  `Screen`, `CoordinateSpace`, `CoordinateTransform` (origin/scale/rotation),
  `Screenshot`, `Action`, `ActionResult`, `Capability`.
- **Coordinate conversion** in `computer/base.py` handling model down-scaling,
  DPI scaling, multi-monitor offsets and 0/90/180/270 rotation, with integer
  clamping and round-trip invertibility.
- **Timeout and cancellation**: per-action wall-clock timeout, cooperative
  cancellation tokens (plus `threading.Event` compatibility), overlap
  protection after a timeout, structured results.
- **Structured logging**: every action emits one JSON record with UTC
  timestamp, action type, parameters, status, duration and error; failures log
  stack traces. Metrics and events are emitted too.
- **Tests**: 50 tests — 48 pass, 0 fail, 2 correctly marked NOT VERIFIED because
  this host session rejects BitBlt/ImageGrab and has no interactive pointer.
- **Compatibility preserved**: 22/22 Phase 1 checks, all legacy imports, the 18
  tools, the HTTP/MCP endpoints and the dry-run CLI still work.

**Honest headline:** the engine's real mss/pyautogui code paths are implemented
and tested, but **real screenshot capture and physical input injection are NOT
VERIFIED on this host** (non-interactive Windows session: `BitBlt` rejected,
pointer parked at the fail-safe corner). macOS and Linux/X11 are implemented but
**NOT VERIFIED** (no hardware). Wayland and Android remain **NOT IMPLEMENTED**.

---

## 2. Task mapping

| # | Task | Status | Evidence |
|---|---|---|---|
| 1 | Unified data models in `core/models.py` | **Complete** (models already existed from Phase 1; validation strengthened) | `Device`, `Screen`, `CoordinateSpace`, `CoordinateTransform`, `Screenshot`, `Action`, `ActionResult`, `Capability`; unit tests 35/35. |
| 2 | Complete `WindowsComputer` with real mss/pyautogui/pyperclip calls | **Complete** | `computer/windows.py` defines all 9 interface methods explicitly; shared engine in `computer/desktop.py` performs real mss/pyautogui/pyperclip calls. |
| 3 | Complete `MacOSComputer`, mark NOT VERIFIED | **Complete / NOT VERIFIED** | All interface methods, Quartz window backend, `command` paste; module/class status and `PLATFORM_TEST_REPORT.md` mark NOT VERIFIED. |
| 4 | Complete `LinuxComputer` X11; Wayland NOT IMPLEMENTED | **Complete / NOT VERIFIED; Wayland NOT IMPLEMENTED** | All interface methods, wmctrl/xdotool windows, Wayland capability false + connect warning + `get_computer()` guard. |
| 5 | Coordinate conversion in `computer/base.py` | **Complete** | `CoordinateMapper`: scale, origin, DPI, rotation, clamping; 13 coordinate tests pass. |
| 6 | Timeout and cancellation in `computer/base.py` | **Complete** | `Action.timeout`, `_perform_with_timeout`, `CancellationToken`, cooperative `_check_cancelled`, overlap refusal, metrics. |
| 7 | Logging in `computer/base.py` | **Complete** | JSON action log, UTC timestamp, action/parameters/result/duration, stack traces, events/metrics. |
| 8 | Unit tests in `tests/test_computer.py` | **Complete — 35/35 pass** | Includes short-timeout trigger, cancellation before/during execution, token semantics, models, capabilities, logging. |
| 9 | Integration tests in `tests/test_computer_integration.py` | **Complete — 13 pass, 2 NOT VERIFIED** | Real screenshot attempt (skipped with reason), real pyautogui coordinate assertions, real clipboard non-ASCII path. |
| 10 | Run all tests and record results | **Complete** | Exact commands/results in §4 and `PLATFORM_TEST_REPORT.md`. |

---

## 3. Files created / modified

### 3.1 Created

| File | Lines | Purpose |
|---|---:|---|
| `tests/__init__.py` | 10 | Test package; NullHandler for expected warning records. |
| `tests/test_computer.py` | 587 | 35 unit tests for models, coordinates, timeout, cancellation, logging, capabilities, dispatch. |
| `tests/test_computer_integration.py` | 286 | 15 integration tests: real probes, real clipboard, pyautogui-boundary assertions, NOT VERIFIED markers. |
| `COMPUTER_ENGINE_SPEC.md` | — | Engine design, coordinate system, screenshot format, error handling. |
| `PLATFORM_TEST_REPORT.md` | — | Per-platform PASS/FAIL/NOT VERIFIED evidence. |
| `PHASE_2_REPORT.md` | — | This report. |

### 3.2 Modified

| File | Lines | Nature of change |
|---|---:|---|
| `core/models.py` | 729 | Strengthened `Screen.scale` validation (`0` no longer silently becomes `1.0`). Models already contained the Phase 2 fields from Phase 1 groundwork. |
| `computer/base.py` | 805 | Added `region` to published screenshots; `screenshot_version` metadata on every `ActionResult`; `cancel_active_action()`; parent reason propagation for cancellation tokens. Existing `CoordinateMapper`/timeout/logging plumbing verified by tests. |
| `computer/desktop.py` | 993 | Replaced the legacy-executor `_perform` with direct real pyautogui/pyperclip actions; implemented mss primary capture with ImageGrab fallback and DPI/region handling; installed the coordinate mapping via `_publish_screenshot`; added cancellation checks, dry-run, validation, new capabilities and legacy-screen geometry sync. |
| `computer/windows.py` | 267 | Per-monitor DPI awareness; explicit implementations of all 9 `ComputerInterface` methods; honest window capability; `verification_status`. |
| `computer/macos.py` | 161 | Explicit implementations of all 9 methods; Quartz-aware window capability; NOT VERIFIED documentation/status. |
| `computer/linux.py` | 182 | Explicit implementations of all 9 methods; Wayland detection/capability/warning; wmctrl-aware window capability; NOT VERIFIED status. |
| `computer/__init__.py` | 108 | Graceful `ComputerConnectionError` before importing the X11 adapter on native Wayland without `DISPLAY`. |

No changes were made to `computer_tools.py`, `computer_server.py`,
`core` modules other than the validation fix, `interfaces/`, `runtime/`,
`locator/`, examples, demos, requirements, or the Phase 0/1 reports.

---

## 4. Test results

### 4.1 Exact commands and counts

```
python -m unittest tests.test_computer
Ran 35 tests in 0.701s
OK

python -m unittest tests.test_computer_integration
Ran 15 tests in 0.265s
OK (skipped=2)

python -m unittest discover -s tests
Ran 50 tests in 0.979s
OK (skipped=2)
```

| Suite | Tests | Pass | Fail | NOT VERIFIED |
|---|---:|---:|---:|---:|
| Unit (`tests/test_computer.py`) | 35 | 35 | 0 | 0 |
| Integration (`tests/test_computer_integration.py`) | 15 | 13 | 0 | 2 |
| **Total** | **50** | **48** | **0** | **2** |

### 4.2 What the unit tests prove

- Coordinate conversion: identity, model down-scale, negative multi-monitor
  origin, DPI ratio, integer clamping, 90/180/270 rotation forward+inverse
  round-trips, bounds/config errors, `CoordinateTransform` serialization.
- Models: `Device`, `Screen`, `Capability`, `Screenshot`, `Action`,
  `ActionResult`, `BBox` validation and JSON serialization.
- Capability checking: `Device.has_capability`, `ComputerInterface.supports`,
  platform backend capabilities (Windows/macOS/Linux).
- Dispatch/validation: all 7 interface actions in dry-run mode; invalid
  buttons/counts/directions/keys produce failed results; unknown action fails.
- Timeout: a 0.05 s timeout against a 0.6 s action returns
  `timed_out=True` in ~55 ms, increments metrics, and refuses overlapping
  actions until the worker exits.
- Cancellation: pre-cancelled token; cancellation 50 ms into a running action;
  `threading.Event` compatibility; parent/child token semantics.
- Logging: JSON record contains timestamp/action/parameters/result/duration;
  failures carry `exc_info` (stack trace).
- `ActionResult.screenshot_version` is populated from the latest screenshot.

### 4.3 What the integration tests prove — and what they do not

**Real (PASS):**

- Live `pyautogui.size()` = 1024×768 and `pyautogui.position()` = (0,0).
- Live mss monitor enumeration (primary 1024×768).
- Real OS clipboard copy/paste round-trip.
- Non-ASCII `type_text`: the exact string `"你好，世界 — Vision Computer"`
  was present on the real clipboard at the moment the paste hotkey was called,
  and the previous clipboard content was restored.
- ASCII typing, newline/tab, `press_key`, `scroll`, click/double/right-click,
  move and drag arguments reaching pyautogui — with terminal input calls
  intercepted to avoid injecting input.
- Click coordinate mapping: `click(640,360)` on a 1280×720 screenshot over a
  1920×1080 screen produced `pyautogui.moveTo(960, 540, duration=0.12)`.
- Drag mapping: `(100,100)→(200,200)` produced `(150,150)→(300,300)` and both
  `mouseDown`/`mouseUp` with `button="left"`.
- Screenshot failure is structured: `ComputerError.details["errors"]` contains
  both the mss BitBlt error and the Pillow ImageGrab error.

**NOT VERIFIED (skipped with reason):**

1. Real screenshot capture — mss and ImageGrab are both rejected by this
   session (`BitBlt` / `screen grab failed`).
2. Real physical pointer movement — the pointer is parked at the pyautogui
   fail-safe corner `(0,0)`, so synthetic movement raises `FailSafeException`.
   No real click/keystroke was injected without user approval.

### 4.4 Compatibility verification (all PASS)

| Check | Result |
|---|---|
| `python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"` | exit 0 |
| Same imports with `-W error::DeprecationWarning` | exit 0 |
| `python verify_phase1.py` | **22/22 checks passed** (tool contract hash unchanged) |
| `python -m computer_server --list-tools mcp` | **18 tools** |
| `python -m computer_server --dry-run --call click --args '{"x":10,"y":20}'` | `left_click at (10,20) done.`, exit 0 |
| `GET /health` | 200, `tools: 18` |
| `GET /tools?format=mcp` | 200, 18 definitions |
| `GET /openapi.json` | 200, 18 paths |
| `POST /call/list_templates` | 200, `ok=true` |
| `POST /mcp` initialize + `tools/call` | 200, `vision-computer 1.0.0`; `list_templates` result OK |

No public API was removed or changed. The 18 tool names, schemas,
descriptions, read-only flags and the frozen provider contract hash are
identical.

---

## 5. Platform coverage matrix

| Platform | Implemented | Unit tests | Real capture | Real input | Overall |
|---|---|---|---|---|---|
| **Windows 11** | Yes | **PASS 35/35** | **NOT VERIFIED** (BitBlt/ImageGrab rejected) | **NOT VERIFIED** (pointer at fail-safe corner); coordinate/argument mapping PASS at boundary | **PARTIALLY VERIFIED** |
| **macOS** | Yes (mss/pyautogui/Quartz; `command` paste) | Capability test PASS | No hardware | No hardware | **NOT VERIFIED** |
| **Linux X11** | Yes (mss/pyautogui; wmctrl/xdotool) | Capability test PASS | No environment | No environment | **NOT VERIFIED** |
| **Wayland** | No | Capability asserts `supported=False` | — | — | **NOT IMPLEMENTED** |
| **Android** | No | — | — | — | **NOT IMPLEMENTED** |
| Multi-monitor | Mapper offsets only; capture primary | **PASS** (negative origin) | No second monitor | — | **PARTIALLY VERIFIED** |
| DPI scaling | Mapper + Windows DPI awareness | **PASS** (math) | No scaled display | — | **PARTIALLY VERIFIED** |
| Rotation | Mapper 0/90/180/270 | **PASS** (round-trips) | OS auto-detect absent | — | **PARTIALLY VERIFIED** |

---

## 6. Known issues and honest limitations

1. **Real screenshots cannot be captured in this host session.** Both mss
   (`BitBlt`) and Pillow `ImageGrab` fail because the session is not a normal
   interactive desktop. The engine executes the real calls and raises a
   structured `ComputerError`; the integration test is marked NOT VERIFIED.
   Re-run `tests/test_computer_integration.py` on an interactive Windows
   desktop to close this gap.
2. **Real physical input injection is NOT VERIFIED.** The pointer is parked at
   `(0,0)` (pyautogui fail-safe corner), so movement raises `FailSafeException`.
   Coordinate mapping and exact pyautogui arguments are verified with terminal
   input calls intercepted; no real click or keystroke was performed without
   user approval.
3. **No macOS or Linux/X11 hardware.** Those backends are implemented with the
   same real engine but marked NOT VERIFIED.
4. **Wayland is NOT IMPLEMENTED.** No native input/capture code exists;
   `wayland` is advertised as unsupported, a warning is logged, and
   `get_computer()` fails clearly before importing the X11 adapter when
   `DISPLAY` is unset.
5. **Android is NOT IMPLEMENTED** (out of scope for Phase 2).
6. **Capture is primary-monitor only.** The mapper supports multi-monitor
   origins, but `get_screenshot()` captures `mss.monitors[1]`. The
   `multi_monitor` capability is therefore `supported=False`.
7. **OS display rotation is not auto-detected.** The mapper handles
   0/90/180/270, but captured frames use `rotation=0`; the capability reports
   `auto_detect: false`. A rotated-display test requires hardware.
8. **A blocked OS call cannot be force-killed.** Timeouts and cancellations are
   reported on time; the worker is signalled cooperatively and the engine
   refuses overlapping input until it exits. This is a deliberate safety
   trade-off.
9. **Clipboard restore is best effort.** If the previous clipboard content is
   not text, Pyperclip cannot read/restore it.
10. **The 18-tool layer still uses the Phase 1 `PyAutoGUIScreen` /
    `PyAutoGUIExecutor` path.** That is intentional to keep the frozen tool
    contract intact; full adoption of `ComputerInterface` verbs by the tool
    handlers remains future work (Phase 3+).
11. **No packaging/CI or real-desktop test runner was added** (later phase).
12. **`mss.mss` deprecation avoided** by using `mss.MSS()` when available, with
    a fallback to the legacy factory for older mss releases.

---

## 7. Next steps (not started)

1. Re-run the integration suite on an interactive Windows desktop to convert
   screenshot capture and input injection from NOT VERIFIED to PASS.
2. Validate on macOS hardware (Accessibility/Screen Recording permissions,
   Retina DPI, `command` paste, Quartz windows).
3. Validate on Linux/X11 (wmctrl/xdotool, mixed DPI) and decide whether a
   native Wayland backend is in scope.
4. Add multi-monitor capture and OS rotation detection behind the existing
   mapper/capability model.
5. Adopt `ComputerInterface` in the 18-tool layer while preserving the frozen
   contract hash (Phase 3+).
6. Add CI and real-desktop integration jobs.

**Phase 3 has not been started. Work stops here pending approval.**

---

## 8. Approval gate

Deliverables for review:

- `computer/base.py`, `computer/desktop.py`, `computer/windows.py`,
  `computer/macos.py`, `computer/linux.py`, `computer/__init__.py`
- `core/models.py` (validation fix)
- `tests/test_computer.py`, `tests/test_computer_integration.py`,
  `tests/__init__.py`
- `COMPUTER_ENGINE_SPEC.md`, `PLATFORM_TEST_REPORT.md`, `PHASE_2_REPORT.md`

Verification gates:

- Unit tests: **35/35 pass**
- Integration tests: **13 pass, 2 NOT VERIFIED, 0 fail**
- Combined: **50 tests, 48 pass, 0 fail, 2 NOT VERIFIED**
- Phase 1 regression: **22/22 pass**
- Legacy imports: **exit 0**
- Tools: **18/18**
- HTTP/MCP: **healthy**

Awaiting approval to proceed to Phase 3.
