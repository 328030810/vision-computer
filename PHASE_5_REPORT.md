# Phase 5 Report — Cross-platform Backends and Integration

**Project:** Vision Computer (`C:\Users\weiyi\Temp\VisionComputer`)
**Phase:** 5 — Cross-platform Backends and Integration
**Date:** 2026-12-06
**Status:** **COMPLETE — stopped for approval; Phase 6 has not been started**
**Companion documents:** `PLATFORM_SUPPORT.md`, `INTEGRATION_TEST_REPORT.md`

---

## 1. Executive summary

Phase 5 completes and verifies the platform layer on top of the Phase 2
Computer Engine, then proves that the platform-independent layers (locators,
MacroEngine, RuleEngine) behave identically against any backend.

Delivered:

1. **Windows backend completion and verification** (`computer/windows.py`,
   `computer/desktop.py`)
   * All nine `ComputerInterface` methods implemented explicitly on
     `WindowsComputer`.
   * Real mss capture with a real Pillow `ImageGrab` fallback; structured error
     lists both failures.
   * Real pyautogui/pyperclip input paths for click, double-click, move, drag,
     ASCII and non-ASCII typing, key combos and scroll.
   * Real Win32 DPI APIs: `GetDpiForSystem`, `GetDeviceCaps`,
     `GetProcessDpiAwareness`, `GetDpiForMonitor`; per-monitor-v2 awareness;
     verified logical↔physical round-trip conversion.
   * Real `EnumDisplayMonitors`/`GetMonitorInfoW` enumeration, native ↔ mss
     monitor-index mapping, and per-monitor capture (`capture_monitor`,
     `get_screenshot(monitor=N)`).
   * **Status: PARTIALLY VERIFIED.** DPI, coordinate math, monitor detection,
     dispatch and clipboard are verified; real capture and physical input
     delivery are NOT VERIFIED because this host runs in Windows **session 0**.

2. **macOS backend** (`computer/macos.py`)
   * All nine methods implemented via the shared mss/pyautogui/pyperclip
     engine (CoreGraphics capture, Quartz events, Cmd+V paste), plus Quartz
     window enumeration and real permission/Retina diagnostics that degrade
     honestly off macOS.
   * **Status: NOT VERIFIED — "No macOS hardware available for testing".**

3. **Linux X11 backend** (`computer/linux.py`)
   * All nine methods implemented via mss/X11, pyautogui/XTEST and
     pyperclip; wmctrl/xdotool window backend.
   * **Status: NOT VERIFIED — "No Linux X11 environment available for
     testing".**

4. **Wayland evaluation** (`computer/linux.py`)
   * Documented real protocol limitations (no global screenshot API, no
     synthetic input without compositor permission, no global window list).
   * Capability advertised as `supported=False`; explicit warning on connect;
     `get_computer()` raises clearly for native Wayland without `DISPLAY`.
   * **Status: NOT IMPLEMENTED** (X11/XWayland workaround documented).

5. **Android evaluation** (`computer/android.py`)
   * Three real implementation options documented (ADB, Accessibility
     Service, root), with capture/input/requirements per option.
   * Truthful placeholder: no fake capture/input; every operation raises
     `ComputerConnectionError`.
   * **Status: NOT IMPLEMENTED — "No Android device available, implementation
     deferred".**

6. **Cross-platform integration tests** (`tests/test_cross_platform.py`)
   * 17 tests, **17 pass, 0 fail, 0 NOT VERIFIED**.
   * Proves identical method surfaces, compatible signatures, identical
     dry-run results/validation errors, uniform timeout/cancellation, a
     consistent capability vocabulary, and identical Locator contracts.
   * Proves MacroEngine and RuleEngine run unmodified on arbitrary
     Computer/Locator port implementations.

7. **Performance benchmarks** (`tests/test_performance.py`)
   * 6 tests, **5 pass, 0 fail, 1 NOT VERIFIED** (screenshot latency — OS
     capture rejected in session 0).
   * Measured locate() latency at 640×480 / 1280×720 / 1920×1080, click
     call-path latency, and Windows backend overhead vs direct pyautogui and
     bare Python.

**Honest headline:** the backend code is complete for Windows, macOS and
Linux/X11, but only Windows could be executed on its real OS. Even there,
session 0 blocks real screen capture and physical input delivery. **No
platform is claimed SUPPORTED.** See `PLATFORM_SUPPORT.md` for the full
status matrix.

---

## 2. Task mapping

| # | Task | Status | Evidence |
|---|---|---|---|
| 1 | Complete Windows backend; verify screenshot (mss + ImageGrab), click, double-click, move, drag, type (incl. non-ASCII), key, scroll; verify DPI conversion; verify multi-monitor detection and per-monitor screenshot | **Complete / PARTIALLY VERIFIED** | All 9 methods explicit; `tests/test_windows_backend.py` 23 tests (19 pass, 4 NOT VERIFIED); see §4.1 |
| 2 | Complete macOS backend; mark NOT VERIFIED if no hardware | **Implemented / NOT VERIFIED** | 9 explicit methods; status/reason in code; contract tests pass; see §4.2 |
| 3 | Complete Linux X11 backend; mark NOT VERIFIED if no environment | **Implemented / NOT VERIFIED** | 9 explicit methods; status/reason in code; contract tests pass; see §4.3 |
| 4 | Evaluate Wayland; document limitations; capability=false + warning; mark NOT IMPLEMENTED | **Complete / NOT IMPLEMENTED** | `WAYLAND_LIMITATIONS`, `wayland_status()`, unsupported capability, connect warning, `get_computer()` guard; see §4.4 |
| 5 | Evaluate Android; document requirements; mark NOT IMPLEMENTED if no device | **Complete / NOT IMPLEMENTED** | `ANDROID_REQUIREMENTS`, `ANDROID_STATUS`, explicit placeholder; see §4.5 |
| 6 | Cross-platform integration test | **Complete — 17/17 pass** | `tests/test_cross_platform.py`; `INTEGRATION_TEST_REPORT.md` |
| 7 | Performance benchmark (screenshot, click, locate at 3 resolutions, Windows overhead) | **Complete — 5 pass, 1 NOT VERIFIED** | `tests/test_performance.py`; `tests/fixtures/phase5_performance.json`; §6 |
| 8 | Run all tests and record results; mark environment failures NOT VERIFIED | **Complete** | §5; full discovery 212 tests, 200 pass, 0 fail, 12 NOT VERIFIED |

---

## 3. Files created / modified

### 3.1 Created

| File | Lines | Purpose |
|---|---:|---|
| `computer/android.py` | 216 | Android evaluation; NOT IMPLEMENTED placeholder that raises explicitly |
| `tests/test_windows_backend.py` | 426 | 23 Windows backend tests: DPI, monitors, capture probes, input probes, production action boundary |
| `tests/test_cross_platform.py` | 676 | 17 cross-platform contract/integration tests |
| `tests/test_performance.py` | 369 | 6 performance benchmarks with JSON output |
| `tests/fixtures/phase5_performance.json` | — | Generated benchmark results (environment, timings, statuses) |
| `PHASE_5_REPORT.md` | — | This report |
| `PLATFORM_SUPPORT.md` | — | Per-platform status, requirements, limitations, verification instructions |
| `INTEGRATION_TEST_REPORT.md` | — | Cross-platform integration test evidence |

### 3.2 Modified

| File | Change |
|---|---|
| `computer/windows.py` | Real DPI API helpers (`query_process_dpi_awareness`, `get_system_dpi`, `logical_to_physical`, `physical_to_logical`, `enable_windows_dpi_awareness`, `enumerate_display_monitors`); explicit 9-method `WindowsComputer`; `list_monitors`, `capture_monitor`; `verification_status`/`verification_reason` |
| `computer/macos.py` | Explicit 9-method backend; verification status/reason; `BACKEND_PRIMITIVES`, `REQUIRED_PERMISSIONS`, `permissions_status()`, `display_scale()` |
| `computer/linux.py` | Explicit 9-method backend; verification status/reason; `WAYLAND_LIMITATIONS`, `X11_REQUIREMENTS`, `session_is_wayland/x11`, `wayland_status()`, `x11_status()`, Wayland warning + unsupported capability |
| `computer/base.py` | `INTERFACE_METHODS` and machine-readable `verification_info()` used by the contract tests |
| `computer/desktop.py` | Per-monitor capture: `monitor` keyword, `list_monitors`, `capture_monitor`, monitor selection/region clamping, monitor metadata, per-monitor capabilities |
| `computer/__init__.py` | Explicit `get_computer("android")` route; native-Wayland guard before X11 import |

### 3.3 Not modified

`core/`, `interfaces/`, `automation/`, `plugins/`, `runtime/`, `locator/`
implementations, `computer_tools.py`, `computer_server.py`, `vision_agent.py`,
`computer_core.py`, `macro_runner.py`, `rule_runner.py`, the 18-tool contract
and the provider contract hash.

---

## 4. Backend implementation details

### 4.1 Windows (`computer/windows.py`, `computer/desktop.py`)

**Interface surface — all nine methods explicit:**

| Method | Implementation |
|---|---|
| `get_screenshot` | `_take_screenshot` → mss primary, Pillow `ImageGrab` fallback; `monitor=N` additive |
| `click` | shared `_action` → pyautogui `moveTo` + `click` |
| `double_click` | pyautogui `click(clicks=2, interval=...)` |
| `move` | pyautogui `moveTo` |
| `drag` | pyautogui `moveTo`/`mouseDown`/`moveTo`/`mouseUp` |
| `type_text` | pyautogui `write` for ASCII; pyperclip + Ctrl+V for non-ASCII |
| `press_key` | pyautogui `hotkey`/`press` with repeat |
| `scroll` | pyautogui `scroll`/`hscroll`, unit-scaled |
| `get_capabilities` | capability list incl. `monitor_capture`, `dpi_query` |

**DPI:**

* `enable_windows_dpi_awareness()` tries
  `SetProcessDpiAwarenessContext(-4)` (per-monitor v2), then
  `SetProcessDpiAwareness(2)`, then `SetProcessDPIAware()`; it re-queries the
  actual mode and is idempotent.
* This host reports `awareness=per-monitor`, `dpi_x=dpi_y=96`,
  sources `GetDpiForSystem+GetDeviceCaps`.
* `logical_to_physical` / `physical_to_logical` are exact inverses:
  verified for 5 real points to 1e-9 and for synthetic 120/144/192/240 DPI.
* `get_dpi_info()` adds pyautogui input geometry and logical size.

**Monitors:**

* `enumerate_display_monitors()` uses real `EnumDisplayMonitors` +
  `GetMonitorInfoW` (+ `GetDpiForMonitor`), returning index, rectangle, work
  area, device, primary flag and DPI scale.
* `WindowsComputer.list_monitors()` matches native monitors to mss capture
  indices and input-space geometry.
* `capture_monitor(index)` validates 0-based indices and delegates to
  `get_screenshot(monitor=mss_index)`.
* This host: one primary monitor 1024×768, device `WinDisc`, mapped to
  `mss_index=1`; index validation verified; actual capture NOT VERIFIED.

**Verified action behavior (production engine, pyautogui boundary):**

* click (640,360) on a 1280×720 screenshot over 1920×1080 →
  `moveTo(960,540,duration=0.12)`.
* double-click → `click(button="left", clicks=2, interval=0.08)`.
* drag (100,100)→(200,200) → `moveTo(150,150)`, `mouseDown`, `moveTo(300,300)`,
  `mouseUp`.
* ASCII typing with `\n`/`\t` → `write` per segment + `press("enter"/"tab")`.
* Non-ASCII `"你好，世界 — Vision Computer"` present on the **real OS
  clipboard** at Ctrl+V; previous clipboard restored.
* `ctrl+c` → `hotkey("ctrl","c")`; `enter` repeat 3 → three `press` calls.
* scroll up/down/left/right → correct `scroll`/`hscroll` signs; x/y offset
  mapped.
* validation errors return structured failures for bad button/count/
  direction/key.

**NOT VERIFIED (with reason):** real mss/ImageGrab capture and physical
input delivery. This process is in **Windows session 0** — verified with
`ProcessIdToSessionId(pid) == 0` and `GetForegroundWindow() == 0`; the OS
rejects BitBlt/ImageGrab and the pointer cannot move. Multi-monitor capture
on two or more physical displays and scaled/rotated display hardware are also
NOT VERIFIED. Full details in `PLATFORM_SUPPORT.md`.

### 4.2 macOS (`computer/macos.py`)

* All nine interface methods explicit; shared real engine with
  `default_paste_hotkey="command"` and `default_scroll_unit=5`.
* `BACKEND_PRIMITIVES` documents the exact primitive per method (mss →
  CoreGraphics, pyautogui → Quartz `CGEvent`, pyperclip + Cmd+V).
* `MacBackend` enumerates windows via Quartz and focuses with `osascript`.
* `permissions_status()` queries `CGPreflightScreenCaptureAccess` and
  `AXIsProcessTrusted` on macOS; off macOS returns an explicit
  “not running on macOS” record.
* `display_scale()` computes the Retina backing scale from Quartz on macOS;
  off macOS returns NOT VERIFIED.
* **Status: NOT VERIFIED — "No macOS hardware available for testing".**
* Required permissions and verification instructions are in
  `PLATFORM_SUPPORT.md` §4.

### 4.3 Linux X11 (`computer/linux.py`)

* All nine interface methods explicit; shared real engine with
  `default_paste_hotkey="ctrl"`.
* `LinuxBackend` uses `wmctrl -lGp` (required) and `xdotool getactivewindow`
  (optional); `focus` uses `wmctrl -ia`.
* `x11_status()` reports real `DISPLAY`, `wmctrl` and `xdotool` availability.
* **Status: NOT VERIFIED — "No Linux X11 environment available for
  testing".**

### 4.4 Wayland (`computer/linux.py`)

* **NOT IMPLEMENTED.** `WAYLAND_LIMITATIONS` documents:
  1. no global screenshot API (portal `Screenshot` requires permission);
  2. no synthetic input without compositor permission (RemoteDesktop portal;
     XTest only reaches XWayland);
  3. no global window list (wmctrl/xdotool are X11-only).
* `wayland_status()` returns `implemented=False`, status `NOT IMPLEMENTED`,
  session detection and limitations.
* `wayland` capability is `supported=False` with the same details; connect
  logs an explicit warning; `get_computer()` raises
  `ComputerConnectionError` for native Wayland when `DISPLAY` is unset.
* X11/XWayland with `DISPLAY` set remains the documented workaround.
* Future portal-based implementation path is documented in
  `PLATFORM_SUPPORT.md` §6.4.

### 4.5 Android (`computer/android.py`)

* **NOT IMPLEMENTED — "No Android device available, implementation
  deferred".**
* `ANDROID_REQUIREMENTS` documents three real approaches (ADB,
  Accessibility Service, root), each with capture, input, non-ASCII input and
  requirements.
* `AndroidComputer` implements the interface surface but every operation
  raises `ComputerConnectionError` with the status/reason; capabilities are
  all `supported=False`; `connected` is always `False`.
* It is not registered in the runtime computer registry; the explicit
  `get_computer("android")` route returns the placeholder so callers get a
  precise error.

---

## 5. Test results

### 5.1 Exact commands and counts

```
python -m unittest tests.test_windows_backend
Ran 23 tests in 0.323s
OK (skipped=4)

python -m unittest tests.test_cross_platform
Ran 17 tests in 3.533s
OK

python -m unittest tests.test_performance
Ran 6 tests in 4.135s
OK (skipped=1)

python -m unittest discover -s tests
Ran 212 tests in 26.851s
OK (skipped=12)
```

### 5.2 Counts by suite

| Suite | Tests | Pass | Fail | NOT VERIFIED |
|---|---:|---:|---:|---:|
| `tests.test_windows_backend` (new) | 23 | 19 | 0 | 4 |
| `tests.test_cross_platform` (new) | 17 | 17 | 0 | 0 |
| `tests.test_performance` (new) | 6 | 5 | 0 | 1 |
| **Phase 5 new total** | **46** | **41** | **0** | **5** |
| `tests.test_computer` (Phase 2) | 35 | 35 | 0 | 0 |
| `tests.test_computer_integration` (Phase 2) | 15 | 13 | 0 | 2 |
| `tests.test_locator` (Phase 3) | 51 | 50 | 0 | 1 |
| `tests.test_locator_benchmark` (Phase 3) | 3 | 3 | 0 | 0 |
| `tests.test_automation` (Phase 4) | 25 | 24 | 0 | 1 |
| `tests.test_plugin` (Phase 4) | 37 | 34 | 0 | 3 |
| **Full discovery** | **212** | **200** | **0** | **12** |

### 5.3 What the Windows backend tests prove

| Requirement | Test | Evidence |
|---|---|---|
| DPI awareness idempotent | `test_dpi_awareness_is_enabled_and_reported` | real mode `per-monitor`; two calls identical |
| Real system DPI | `test_system_dpi_matches_getdevicecaps` | `GetDpiForSystem` + `GetDeviceCaps` = 96; scale = 1.0 |
| Logical→physical→logical | `test_logical_physical_roundtrip_at_real_dpi` | 5 points at real DPI, 1e-9 |
| Scaled DPI math | `test_synthetic_scaling_math` | 120/144/192/240 DPI round-trips; `dpi=0` raises |
| Input geometry | `test_computer_dpi_info_includes_input_geometry` | input 1024×768; VERIFIED marker |
| Real monitor enumeration | `test_native_monitor_enumeration` | 1 primary, positive geometry/DPI |
| Monitor ↔ mss mapping | `test_backend_monitor_list_matches_mss` | `mss_index=1`, consistent geometry |
| Index validation | `test_capture_monitor_rejects_invalid_index` | out-of-range and non-int raise |
| mss + fallback error path | `test_mss_capture_or_not_verified` | error contains both mss and ImageGrab causes; **NOT VERIFIED** for real pixels |
| ImageGrab code path | `test_imagegrab_fallback_path_or_not_verified` | real call attempted; session rejects it; **NOT VERIFIED** |
| Per-monitor capture | `test_capture_specific_monitor_attempt` | real attempt; **NOT VERIFIED** in session 0 |
| Real pointer injection | `test_real_pointer_injection_or_not_verified` | real `moveTo` returned but OS did not move pointer; **NOT VERIFIED** |
| Real key/scroll API | `test_real_keyboard_and_scroll_api_calls` | real `press`/`scroll`/`hscroll` invocations returned (delivery NOT VERIFIED) |
| Pointer mapping | `test_click_maps_coordinates_and_arguments` | (640,360) → `moveTo(960,540)` |
| Double-click | `test_double_click_uses_two_clicks` | `clicks=2, interval=0.08` |
| Drag | `test_drag_presses_moves_and_releases` | exact move/down/up sequence |
| ASCII + control keys | `test_type_ascii_uses_write` | `write` segments + enter/tab |
| Non-ASCII clipboard | `test_type_non_ascii_uses_real_clipboard_and_ctrl_v` | exact Unicode string on real clipboard at Ctrl+V; restored |
| Key combos/repeat | `test_press_key_combo_and_repeat` | `hotkey("ctrl","c")`; 3× `press` |
| Scroll directions | `test_scroll_directions_and_units` | all 4 directions and signs |
| Structured results | `test_results_are_structured` | `ActionResult` fields |
| Structured validation | `test_invalid_arguments_are_structured_failures` | 5 invalid cases fail cleanly |

The 4 NOT VERIFIED tests are skipped **with the exact OS error**; they are not
fake passes. The action tests intercept calls only at the pyautogui boundary
(spies), so every line of production dispatch, validation, coordinate mapping
and result construction executes.

### 5.4 Compatibility / regression checks

| Check | Result |
|---|---|
| `python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"` | **exit 0** |
| `python -m computer_server --list-tools mcp` | **18 tools** |
| `python verify_phase1.py` | **22/22 checks passed** |
| `python -m unittest tests.test_computer` | **35 tests OK** |
| `python -m unittest tests.test_locator` | **51 tests OK (1 NOT VERIFIED)** |
| `python -m unittest tests.test_automation` | **25 tests OK (1 NOT VERIFIED → 24 pass)** |
| `python -m unittest tests.test_plugin` | **37 tests OK (3 NOT VERIFIED → 34 pass)** |
| `python -m unittest tests.test_computer_integration` | **15 tests OK (2 NOT VERIFIED)** |
| `python -m unittest tests.test_locator_benchmark` | **3 tests OK** |

No public API, tool name/schema, HTTP endpoint, CLI flag or frozen contract
hash changed. All additions are optional keywords/methods.

---

## 6. Performance results

Source: `tests/fixtures/phase5_performance.json` (10 runs per metric).
Environment: Windows 11 10.0.26300, Python 3.12.10, AMD64 Family 25,
pyautogui 0.9.54, mss 10.2.0, OpenCV 5.1.0, numpy 2.5.5, display 1024×768,
**session 0 / no interactive desktop**.

### 6.1 Screenshot latency — NOT VERIFIED

| Metric | Value |
|---|---|
| Attempts | 10 |
| Successful captures | **0** |
| Failure | mss `BitBlt` error + `PIL.ImageGrab: screen grab failed` |
| Attempt latency avg | 0.6039 ms (median 0.3102, best 0.2665, worst 3.2429) |
| Status | **NOT VERIFIED** — successful screenshot latency unavailable in session 0 |

The 0.60 ms figure is the time to fail through both backends, **not** capture
latency. On an interactive desktop the same test reports real capture
latency.

### 6.2 Click latency

| Metric | Avg (ms) | Median | Best | Worst |
|---|---:|---:|---:|---:|
| Real `pyautogui.click()` call (10×) | **0.0182** | 0.0125 | 0.0110 | 0.0575 |
| `WindowsComputer.click()` dry-run dispatch (10×) | **0.0451** | 0.0265 | 0.0214 | 0.1485 |

The real pyautogui call was invoked 10 times; physical delivery is NOT
VERIFIED (session 0). The number measures call-path cost only.

### 6.3 `locate()` latency by resolution (real template matching, 10 runs)

| Resolution | Avg (ms) | Median (ms) | Best (ms) | Worst (ms) | Found | Confidence |
|---|---:|---:|---:|---:|---:|---:|
| 640×480 | **35.80** | 34.60 | 33.44 | 39.11 | 10/10 | 1.0 |
| 1280×720 | **103.42** | 101.30 | 95.70 | 113.86 | 10/10 | 1.0 |
| 1920×1080 | **230.60** | 229.53 | 223.30 | 239.34 | 10/10 | 1.0 |

Default multi-scale search (0.5×–1.5×) and OpenCV are used; the algorithm is
not mocked. Scaling is roughly linear in pixel count (307k → 922k → 2.07M
pixels; 35.8 → 103.4 → 230.6 ms).

### 6.4 Windows backend vs Python overhead (10 runs)

| Path | Avg (ms) |
|---|---:|
| Bare Python call (`1+2`) | 0.0001 |
| Direct `pyautogui.moveTo(10,20,duration=0)` | 0.0113 |
| `WindowsComputer.move()` real path (engine + mapping) | **0.0669** |
| `WindowsComputer.move()` dry-run | 0.0241 |

| Overhead | ms |
|---|---:|
| Engine over direct pyautogui | **+0.0556** |
| Engine over bare Python | **+0.0668** |
| Dry-run over bare Python | +0.0240 |

The Windows backend adds ~0.056 ms of Python/dispatch/mapping overhead per
move relative to calling pyautogui directly; OS delivery cost is excluded and
physical movement is NOT VERIFIED.

---

## 7. Platform support matrix

| Platform | Implementation | Runtime verification | Overall |
|---|---|---|---|
| **Windows 11** | Complete for all 9 methods; mss+ImageGrab, pyautogui/pyperclip, Win32 DPI, monitor enumeration/capture | DPI/monitor/dispatch/clipboard **PASS**; capture + physical input **NOT VERIFIED** (session 0) | **PARTIALLY VERIFIED** |
| **macOS** | Complete for all 9 methods; CoreGraphics/Quartz/Cmd+V; permission & Retina diagnostics | None (no hardware) | **NOT VERIFIED** |
| **Linux X11** | Complete for all 9 methods; mss/X11, XTEST, wmctrl/xdotool | None (no environment) | **NOT VERIFIED** |
| **Wayland** | None | — | **NOT IMPLEMENTED** |
| **Android** | Placeholder only (explicit failure) | — | **NOT IMPLEMENTED** |
| **Multi-monitor** | Detection, mapping and per-monitor capture API on Windows | One monitor only; 2+ displays **NOT VERIFIED** | **PARTIALLY VERIFIED** |
| **DPI scaling** | Real Win32 DPI + mapper math | Real 96 DPI + synthetic 120–240 DPI **PASS**; scaled hardware **NOT VERIFIED** | **PARTIALLY VERIFIED** |

Full per-platform requirements, limitations and re-verification instructions:
`PLATFORM_SUPPORT.md`.

---

## 8. Known issues and limitations

1. **Windows session 0 blocks capture/input.** This is an environment
   limitation, not a backend defect: `ProcessIdToSessionId == 0`,
   `GetForegroundWindow() == 0`, BitBlt and ImageGrab rejected. Four Windows
   tests are NOT VERIFIED with the exact OS error. Re-run on an interactive
   desktop to close this.
2. **No macOS or Linux/X11 hardware.** Both backends are code-complete against
   all nine interface methods but have never executed on their target OS.
   They are NOT VERIFIED, not “supported”.
3. **Multi-monitor hardware unverified.** Monitor detection, native↔mss
   mapping and per-monitor capture API are implemented and tested on a single
   display; behavior with 2+ physical displays (especially mixed DPI) is NOT
   VERIFIED.
4. **Wayland is NOT IMPLEMENTED.** Portal-based capture/input requires
   compositor-specific work; only X11/XWayland is attempted.
5. **Android is NOT IMPLEMENTED.** No device/emulator was available; the
   placeholder raises explicitly and is not registered.
6. **Physical input delivery is never claimed.** Click/keyboard tests either
   intercept at the pyautogui boundary (engine verification) or make real
   calls whose OS delivery cannot be observed in session 0. Performance
   numbers measure call-path cost only.
7. **Screenshot performance is NOT VERIFIED.** 0/10 captures succeeded; only
   attempt-failure latency is available.
8. **Rotated-display support is math-only.** Mapper handles 0/90/180/270 and
   round-trips, but OS rotation is not auto-detected and no rotated display
   was available.
9. **Window backends were not exercised in Phase 5.** Win32/Quartz/wmctrl
   backends are implemented; the Phase 5 suite focuses on the Computer
   interface, so window enumeration/focus remains unverified on all
   platforms.
10. **Additive monitor API is Windows-only.** `get_screenshot(monitor=N)` /
    `capture_monitor` are implemented on Windows; macOS/Linux use the shared
    primary-monitor capture surface. The `ComputerInterface` contract is
    unchanged.
11. **No CI matrix / packaging.** All results are from one Windows host in
    session 0. Platform claims require re-running the same suites on each OS.
12. **Interactive-desktop tests deliberately skip input injection.** On a
    normal desktop the probe tests skip unless the user explicitly approves
    physical input, to avoid moving the user's mouse or typing into focused
    windows.

---

## 9. Next steps (proposals only — Phase 6 not started)

1. **Interactive Windows validation.** Re-run `tests.test_windows_backend`
   and `tests.test_performance` on a normal desktop with input approval;
   convert 4 NOT VERIFIED probes and screenshot latency to PASS.
2. **macOS and Linux/X11 verification.** Run the same suites on real hardware
   (screen-recording/accessibility permissions on macOS; wmctrl/XTest on
   X11). Update `PLATFORM_SUPPORT.md` only with real evidence.
3. **Multi-monitor and mixed-DPI hardware validation**, including per-monitor
   capture and coordinate mapping across negative origins.
4. **Rotated-display verification** and optional OS rotation auto-detection.
5. **Wayland portal backend** (`Screenshot` + `RemoteDesktop` portals) if
   native Wayland support is required; per-compositor testing is mandatory.
6. **Android ADB backend** when a device/emulator is available; start with
   `screencap` + `input tap/swipe/keyevent`, then an IME for non-ASCII.
7. **CI matrix** with Windows/macOS/Linux runners and a separate
   interactive-desktop job.
8. **Unify per-monitor capture** across backends and expose window-backend
   verification tests.

---

## 10. Phase gate

Phase 5 is complete. **Phase 6 has not been started.** Awaiting
review/approval of:

* `computer/windows.py`, `computer/macos.py`, `computer/linux.py`,
  `computer/android.py`
* `computer/base.py`, `computer/desktop.py`, `computer/__init__.py`
* `tests/test_windows_backend.py`, `tests/test_cross_platform.py`,
  `tests/test_performance.py`, `tests/fixtures/phase5_performance.json`
* `PHASE_5_REPORT.md`, `PLATFORM_SUPPORT.md`, `INTEGRATION_TEST_REPORT.md`

Verification gates:

* Phase 5 tests: **46 tests, 41 pass, 0 fail, 5 NOT VERIFIED**
* Full discovery: **212 tests, 200 pass, 0 fail, 12 NOT VERIFIED**
* Cross-platform integration: **17/17 pass**
* Phase 1 verification: **22/22**
* Legacy imports: **exit 0**
* Tools: **18/18**
* Platform status: Windows **PARTIALLY VERIFIED**; macOS/Linux X11
  **NOT VERIFIED**; Wayland/Android **NOT IMPLEMENTED**
