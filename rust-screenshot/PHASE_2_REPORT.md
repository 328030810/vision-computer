# Phase 2 Report — Windows Screenshot Backends

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 2 only.** No Phase 3 work (multi-monitor/DPI matrix, CLI,
  feedback, benchmarks) was started.
- Verdict: **PASS** — all Phase 2 done-when criteria are met.
- Real-desktop test run: **9/9 passed** in Session 1 under the interactive
  logon token, via a per-user scheduled task with `LogonType=Interactive`.

---

## 1. Summary

`screenshot-windows` now captures real pixels through three native Windows
paths and implements the full `screenshot_core::CaptureBackend` contract:

- **WGC** (primary): monitor capture, window capture by HWND/WindowId,
  `FullWindow` and `ClientArea` modes, client-relative region capture,
  DPI-aware geometry, move/resize/maximize session invalidation.
- **DXGI Desktop Duplication** (fallback): monitor and region capture,
  blank-initial-frame discard, HDR FP16 → BGRA8 conversion,
  `DXGI_ERROR_ACCESS_LOST` recovery, honest `NotSupported` for window capture.
- **GDI BitBlt** (last resort): monitor and region capture, honest
  `NotSupported` for window capture, visible-desktop-only semantics.

Window enumeration returns HWND, PID, title, window rect, client rect,
visibility/minimized state, and monitor. Lookup helpers exist for PID, exact
title, and case-insensitive fuzzy title; multiple matches produce an explicit
`Ambiguous` candidate list and are never resolved arbitrarily.

No mocks, no fake success. A minimized, hidden, closed, or invalid window
returns a clear error; DXGI/GDI never return a desktop crop as a window; the
optional desktop-crop fallback is only used with
`allow_desktop_fallback = true` and is labeled `CaptureSource::DesktopRegion`.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro, build 10.0.26300 (26H2) |
| Toolchain | rustc 1.100.1 / cargo 1.100.1, `stable-x86_64-pc-windows-msvc` |
| `windows` crate | 0.62.2 |
| CPU / GPU | AMD Ryzen 5 5600G / AMD Radeon(TM) Graphics (virtual display) |
| Active display | `\\.\DISPLAY6`, 3840x2160 at (0,0), 288 DPI (300%) |
| Session | console Session 1, user `weiyi` |
| Execution context | per-user scheduled task, `LogonType=Interactive`, `RunLevel=Limited` |
| Monitor count | 1 |

The interactive token is mandatory. All three backends returned
`E_ACCESSDENIED` from the agent's Session 0 network token, as established in
Phase 0. `winerror::has_interactive_token()` and `is_network_logon()` were added
as advisory diagnostics, and `t1_wgc_capture_screen` asserts the interactive
token before capturing.

---

## 3. Files created / modified

| Path | Lines | Purpose |
|---|---:|---|
| `crates/screenshot-windows/Cargo.toml` | 31 | Adds `screenshot-core` and `windows` 0.62.2 features |
| `crates/screenshot-windows/src/lib.rs` | 99 | Crate docs, modules, re-exports, monotonic clock |
| `crates/screenshot-windows/src/winerror.rs` | 245 | HRESULT → core `Error` mapping; interactive/network token checks |
| `crates/screenshot-windows/src/dpi.rs` | 139 | Per-Monitor-V2 init, DPI queries, physical/logical conversion |
| `crates/screenshot-windows/src/display.rs` | 208 | Monitor enumeration, monitor id ↔ HMONITOR, region containment |
| `crates/screenshot-windows/src/image.rs` | 254 | Internal BGRA8 image, crop, blank detection, frame construction |
| `crates/screenshot-windows/src/window.rs` | 446 | Window enumeration/lookup, geometry, DWM bounds, lifecycle validation |
| `crates/screenshot-windows/src/device.rs` | 328 | D3D11 device, staging readback, BGRA/RGBA/FP16 conversion |
| `crates/screenshot-windows/src/wgc.rs` | 823 | WGC backend and capture-session management |
| `crates/screenshot-windows/src/dxgi.rs` | 560 | DXGI duplication backend, recovery, first-frame handling |
| `crates/screenshot-windows/src/gdi.rs` | 365 | GDI BitBlt backend |
| `crates/screenshot-windows/src/manager.rs` | 200 | `WindowsCapture` selection (WGC → DXGI → GDI) |
| `crates/screenshot-windows/tests/real_desktop.rs` | 1248 | 9 `#[ignore]` real-desktop tests + Win32 test-window harness |
| `docs/api.md` | 499 | Windows backend API, semantics, limitations |
| `run_phase2_real_tests.ps1` | 20 | Interactive-token scheduled-task runner |
| `run_phase2_dxgi_debug.ps1` | 11 | Diagnostics runner (`SCREENSHOT_WINDOWS_DEBUG=1`) |
| `README.md` | — | Updated status/workspace/docs |
| `PHASE_2_REPORT.md` | — | This report |

Unit tests: **35** in the crate, plus **1 doctest**. All pass.

---

## 4. Done-when verification

### 4.1 `cargo test -p screenshot-windows` — PASS

```text
running 35 tests
test result: ok. 35 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out

running 9 tests
test t1_wgc_capture_screen ... ignored, requires an interactive desktop session (Session 1)
... all 9 ignored ...
test result: ok. 0 passed; 0 failed; 9 ignored; 0 measured; 0 filtered out

running 1 test (doctest)
test result: ok. 1 passed; 0 failed; 0 ignored
```

The 9 real-desktop tests are `#[ignore]` so the default run never silently
substitutes a non-interactive environment; they were executed explicitly and
all passed (see §5).

### 4.2 `cargo build --workspace` — PASS, 0 warnings

A clean rebuild of `screenshot-windows` followed by a workspace build produced
no warnings:

```text
cargo clean -p screenshot-windows
cargo build --workspace --offline
   Compiling screenshot-windows v0.1.0 (...)
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 2.64s
warning count: 0
```

### 4.3 Real desktop tests in Session 1 — PASS (9/9)

Executed by the scheduled task `ScreenshotPhase2Tests`
(`LogonType=Interactive`), marker `results/phase2/REAL_TESTS_EXIT.txt`
contains `0`:

```text
test result: ok. 9 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 13.42s
```

### 4.4 Report + samples — PASS

This report plus BMP/raw samples and metadata under `results/phase2/` (§6).

---

## 5. Real-desktop test results

| Test | Result | Key evidence |
|---|---|---|
| `t1_wgc_capture_screen` | PASS | 3840x2160, stride 15360, BGRA8, origin (0,0), 256 distinct byte values |
| `t2_dxgi_capture_screen` | PASS | 3840x2160, stride 15360, BGRA8, 256 distinct values; blank first frame discarded |
| `t3_gdi_capture_screen` | PASS | 3840x2160, stride 15360, BGRA8, 256 distinct values |
| `t4_window_enumeration_and_lookup` | PASS | 342 top-level windows; HWND/PID/title/rect/client rect/state verified; duplicate titles → `Ambiguous(2)` |
| `t5_wgc_window_full_and_client` | PASS | FullWindow 610x465 at (135,140); ClientArea 604x377 at (138,225); marker pixels verified |
| `t6_wgc_region_in_client` | PASS | 120x80 region at client (10,10); origin (188,275); pixel-identical to client crop (max_diff 0) |
| `t7_window_lifecycle_and_resize` | PASS | resize 604x377 → 764x497; origin follows move; maximize 3840x1949; minimize/closed/invalid errors; DXGI/GDI `NotSupported` |
| `t8_occlusion_behavior` | PASS | WGC captured occluded window (red marker present); GDI desktop capture showed the occluder |
| `t9_backend_selection` | PASS | `new_auto()` selected WGC; capture 3840x2160 |

### 5.1 FullWindow vs ClientArea (WGC)

Measured geometry for a standard `WS_OVERLAPPEDWINDOW` at 640x480:

```text
GetWindowRect      640x480 at (120,140)   (includes invisible resize borders)
DWM frame bounds   610x465 at (135,140)   <- WGC FullWindow frame
Client area        604x377 at (138,225)   <- WGC ClientArea frame
```

- `FullWindow` includes the title bar and side borders: 465 px tall vs 377 px
  client height; 610 px wide vs 604 px client width.
- `ClientArea` is cropped from the frame at
  `client_origin - frame_origin = (3, 85)`.
- The red client marker at (70,50) was found at the expected offset in the
  full-window frame, confirming the crop geometry.
- A capture by `WindowId` produced the same client dimensions as the capture
  by `WindowHandle`.

### 5.2 Region inside ClientArea

- Request: `Rect::window_client(id, 10, 10, 120, 80)`.
- Result: 120x80, stride 480, BGRA8, origin `(client_x+10, client_y+10)`,
  `CaptureSource::WindowSurface`.
- The region was **pixel-identical** to the same crop of a separately captured
  client-area frame: `max_diff = 0`, `mean_diff = 0.000`.
- The center pixel matched the drawn marker color `RGB(220,32,32)` within 3.
- Out-of-bounds client regions returned `Error::InvalidArgument` (not clamped).
- A monitor-space `Rect::monitor(id, 0, 0, 100, 100)` returned 100x100 at the
  monitor origin with `CaptureSource::MonitorOutput`.

### 5.3 Window lifecycle

| Scenario | Observed result |
|---|---|
| Move + resize (640x480 → 800x600) | client 604x377 → 764x497; origin (118,185) → (318,305); session recreated |
| Maximize | client 3840x1949 at (0,67); dimensions grew, metadata correct |
| Minimize | `OperationFailed: window 0x... is minimized and cannot be captured; restore it first` |
| Minimize + `allow_desktop_fallback=true` | Same clear error; no desktop crop returned |
| Closed window | `WindowNotFound` |
| Invalid HWND `0xDEADBEEF` | `WindowNotFound` |
| DXGI window capture | `NotSupported` |
| GDI window capture | `NotSupported` |

### 5.4 Occlusion and background behavior

Two windows were created at the same position; the second (orange occluder)
covered the first (green/red target) completely.

- WGC capture of the **occluded** target still returned its own surface: the
  red marker and green background were present. `capture_source =
  WindowSurface`.
- A GDI desktop capture of the same rectangle showed the occluder's orange
  background instead, proving the desktop was genuinely covered.
- This confirms the spec's requirement that occlusion behavior be measured,
  not assumed: WGC window capture is occlusion-independent; desktop capture is
  not.

### 5.5 DXGI first-frame finding (new in Phase 2)

Phase 0 observed a blank **FP16** first frame after `DuplicateOutput`. On the
same virtual display in Phase 2, the first frame was a blank **BGRA8** frame
(`min=0 max=0 distinct=1`, `AccumulatedFrames=0`). The backend was corrected to
discard up to two all-black initial frames regardless of source format; the
next frame (`AccumulatedFrames=3`) contained real desktop content (256 distinct
values). A genuine black desktop is still returned once the two inspections are
used, so the rule cannot loop forever.

---

## 6. Real samples saved

All under `results/phase2/` (BMP + `.txt` metadata; the three full-screen BMPs
are 33,177,654 bytes each):

| Sample | Content |
|---|---|
| `wgc_screen.bmp` / `.txt` | WGC 3840x2160 full monitor |
| `dxgi_screen.bmp` / `.txt` | DXGI 3840x2160 full monitor (after blank-frame discard) |
| `gdi_screen.bmp` / `.txt` | GDI 3840x2160 full monitor |
| `wgc_window_full.bmp` / `.txt` | 610x465 FullWindow (title bar + borders) |
| `wgc_window_client.bmp` / `.txt` | 604x377 ClientArea |
| `wgc_client_region.bmp` / `.txt` | 120x80 client-relative region |
| `wgc_monitor_region.bmp` / `.txt` | 100x100 monitor-space region |
| `wgc_window_maximized.bmp` / `.txt` | 3840x1949 maximized client area |
| `wgc_window_occluded.bmp` / `.txt` | Occluded target captured via WGC |
| `gdi_desktop_occluded.bmp` / `.txt` | Desktop capture showing the occluder |
| `real_test_run.log` | Full interactive run output |
| `real_test_notes.log` | One-line summaries per capture |
| `window_enumeration.txt` | Snapshot of 342 enumerated top-level windows |
| `dxgi_debug.log` | DXGI frame-decision diagnostics |

Raw `REAL_TESTS_EXIT.txt` contains `0`.

---

## 7. Design decisions and deviations

1. **Single-session cache per backend.** WGC and DXGI deliver frames on
   content change. Each backend keeps the latest delivered image and returns
   it with a new frame id/timestamp when no new frame arrives in the delivery
   window (300 ms WGC, 100 ms DXGI). It is the newest available content, not a
   synthesized frame; any target-size change invalidates the cache and forces
   a new session/frame. This is documented in `docs/api.md`; Phase 4 will add
   the proper latest-frame mailbox.
2. **WGC window frames use DWM extended frame bounds.** `FullWindow` is not
   padded out to `GetWindowRect`'s invisible resize borders. Frame origins and
   client offsets are computed from the actual captured frame size, with a
   check that a `FullWindow` request did not silently receive a client-only
   image.
3. **Extended the DXGI blank-frame rule from FP16-only to all-black initial
   frames.** Required by the Phase 2 observation; still bounded to two frames.
4. **Explicit ambiguity result.** `select_unique_window` returns
   `WindowLookupError::Ambiguous { candidates }`; no arbitrary selection.
5. **Desktop-crop fallback is opt-in and provenance-labeled.** It is never
   used for minimized windows and never reported as `WindowSurface`.
6. **Advisory token checks.** `has_interactive_token`/`is_network_logon` were
   added because a wrong logon token is the most likely deployment failure,
   and the native error alone (`E_ACCESSDENIED`) is easy to misdiagnose.
7. **`SCREENSHOT_WINDOWS_DEBUG=1`** enables stderr diagnostics in the DXGI
   path (acquisition format/blank decisions). It is off by default and has no
   normal-path output.

---

## 8. NOT VERIFIED / limitations (Phase 2 scope)

- **Multi-monitor, mixed-DPI, monitor-origin matrices are Phase 3.** Only one
  monitor (3840x2160 @ 288 DPI) was attached. The backend enumerates monitors
  and keys duplications per monitor, but multi-monitor capture/region behavior
  is not claimed.
- Protected-content behavior (`ProtectedContentMaskedOut`) is implemented as
  `PermissionDenied` but was not exercised against a real protected stream.
- Exotic window classes (UWP, elevated processes, console hosts,
  DirectComposition surfaces) were not individually validated.
- WGC window capture of windows that are visible but fully off-screen was not
  tested; the fallback path clamps to the monitor and errors if no area
  remains.
- The caller-approved desktop-crop fallback (`allow_desktop_fallback = true`)
  was not triggered by the real run because WGC succeeded for every test
  window. Its construction (crop + `CaptureSource::DesktopRegion` label +
  minimized-window rejection) is implemented and compiled but was not exercised
  by a forced native-capture failure.
- GDI alpha bytes are typically 0; consumers must ignore alpha. GDI
  negative-origin multi-monitor source coordinates are not systematically
  verified.
- HDR conversion is a display-referred clamp + sRGB encode, not color
  management.
- No performance benchmark was run in Phase 2. Phase 0 numbers (WGC first frame
  ~47 ms, DXGI ~17 ms steady-state, GDI ~149 ms at 4K) remain indicative only.
- `probe/` was not modified.

---

## 9. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

# Unit + compile checks (no interactive desktop required)
cargo test -p screenshot-windows --offline
cargo build --workspace --offline

# Real desktop (must run with an interactive logon token, Session 1)
# Registered task: ScreenshotPhase2Tests, LogonType Interactive, RunLevel Limited
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase2_real_tests.ps1
Get-Content results\phase2\REAL_TESTS_EXIT.txt   # expected: 0
Get-Content results\phase2\real_test_run.log     # UTF-16LE
```

The offline flag is required on this machine because the environment has a
stale global git proxy (`127.0.0.1:7897`, no listener); all used crates are
already in the local cargo cache. No proxy configuration was modified.

---

## 10. Phase 3 status

**Not started.** No multi-monitor, mixed-DPI, scaling-matrix, CLI, feedback, or
benchmark work was performed.
