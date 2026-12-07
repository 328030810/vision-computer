# Phase 3 Report — Monitors, DPI and Coordinates

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 3 only.** No Phase 4 work (no persistent capture session, no
  frame mailbox/cache, no benchmark) was started.
- Verdict: **PASS for all implemented behavior and all executed tests.**
  Two environment-dependent items cannot be exercised on this machine and are
  marked **NOT VERIFIED**: a real topology with more than one monitor, and real
  system scaling at 100%–250% (the only display runs at 300%). Details in §8.
- Real-desktop run: **7/7 Phase 3 tests passed** (plus **9/9 Phase 2 tests** as
  regression) in Session 1 under the interactive logon token via the scheduled
  task `ScreenshotPhase3Tests`, `REAL_TESTS_EXIT.txt` = `0`.

---

## 1. Summary

Phase 3 makes the capture engine display-topology and DPI correct:

- **Monitor enumeration** now enforces Per-Monitor-V2 awareness, reports
  physical bounds/negative origins/effective DPI/scale, and fails instead of
  silently reporting virtualized logical coordinates or a fake 96 DPI.
- **Per-monitor capture by `MonitorId`** validates the display topology before
  and after the capture. A monitor that disappears returns
  `Error::MonitorNotFound`; any geometry/DPI change during capture discards the
  frame with `Error::DisplayTopologyChanged`. Both backends/bindings remain
  usable afterwards (recovery verified).
- **Virtual-desktop capture** is a new `CaptureBackend` operation
  (`capture_virtual_desktop`, capability `virtual_desktop_capture`). WGC, DXGI
  and GDI each capture every monitor independently and compose them at their
  real virtual-desktop origins into one frame. Uncovered gaps are opaque black.
  Provenance is reported as `CaptureSource::VirtualDesktopComposite` and the
  monitor id is `MonitorId::VIRTUAL_DESKTOP`.
- **DPI conversion** is explicit: `DpiAwareness`, strict
  `ensure_per_monitor_v2()`, scalar/point/rectangle physical↔logical
  conversions, and the 100/125/150/175/200/250% matrix.
- **Coordinate spaces** are tested with real screenshots: window-client,
  monitor-local, and virtual-desktop rectangles all produce the same absolute
  origin and the same marked pixels; out-of-bounds regions are rejected.
- Two diagnostic binaries (`display_probe`, `dpi_probe`) provide independent
  evidence from outside the test process.

No mocks, no fake success. A one-monitor result is reported as one monitor; a
cross-monitor DPI transition that cannot be exercised is printed and recorded
as `NOT VERIFIED`, not asserted as passing behavior.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro, build 10.0.26300 (26H2) |
| Toolchain | rustc 1.100.1 / cargo 1.100.1, `stable-x86_64-pc-windows-msvc` |
| `windows` crate | 0.62.2 |
| Session 1 display | `\\.\DISPLAY6`, 3840x2160 at (0,0), **288 DPI (300%)**, primary |
| Monitor count | **1** (both at Phase 2 time and after restore) |
| DPI awareness | Per-Monitor-V2, verified by `GetThreadDpiAwarenessContext` + `AreDpiAwarenessContextsEqual` |
| Execution context | per-user scheduled task `ScreenshotPhase3Tests`, `LogonType=Interactive`, `RunLevel=Limited` |
| `SM_CMONITORS` / virtual screen | `1` / `(0,0 3840x2160)`, matching enumeration |

The interactive token remains mandatory (Phase 0/2): a network/NTLM token sees
the Session 0 `WinDisc` desktop instead of the interactive display.

### 2.1 Multi-monitor environment attempt (honest record)

The machine has a disabled `Virtual Display Driver` (`ROOT\DISPLAY\0001`) and
two PnP-connected physical monitors (`S2719DGF`, `HISENSE`), but Session 1's
display topology contains only `\\.\DISPLAY6`.

Attempted, with restoration:

1. Enabled `ROOT\DISPLAY\0001` (admin) and restarted the device. Its monitor
   PnP device appeared (`DISPLAY\MTT1337\...`), but Session 1 still enumerated
   **1** monitor.
2. Ran `DisplaySwitch.exe /extend` inside Session 1. The probe still reported
   **1** monitor, `SM_CMONITORS=1`.
3. Restored with `DisplaySwitch.exe /internal` and disabled the device again.
   The post-restore probe reports **1** monitor at 3840x2160/288 DPI.

Consequence: multi-monitor code paths are implemented and unit-tested
(negative origins, stacked layouts, gaps, topology diff), and the virtual
desktop composition path is exercised with the real one-monitor set, but a
real >1-monitor capture, mixed-DPI layout, and cross-monitor window move are
**NOT VERIFIED** on this machine.

---

## 3. Files created / modified

| Path | Purpose |
|---|---|
| `crates/screenshot-core/src/error.rs` | Added `MonitorNotFound`, `DisplayTopologyChanged`, constructors, display, tests |
| `crates/screenshot-core/src/frame.rs` | Added `CaptureSource::VirtualDesktopComposite` |
| `crates/screenshot-core/src/monitor.rs` | Added `MonitorId::VIRTUAL_DESKTOP`, `is_virtual_desktop`, `virtual_desktop_bounds()` + layout tests |
| `crates/screenshot-core/src/backend.rs` | Added `virtual_desktop_capture` capability and `capture_virtual_desktop` trait method + tests |
| `crates/screenshot-core/src/lib.rs` | Re-export `virtual_desktop_bounds` |
| `crates/screenshot-windows/src/display.rs` | Topology snapshots, strict physical-pixel/DPI enumeration, monitor errors, difference descriptions + tests |
| `crates/screenshot-windows/src/dpi.rs` | DPI-awareness detection + strict PMv2 enforcement, point/rect conversions, standard scale matrix + 10 tests |
| `crates/screenshot-windows/src/image.rs` | `compose_virtual_desktop()` with origin placement, gap fill, validation + tests |
| `crates/screenshot-windows/src/wgc.rs` | Per-monitor topology validation, monitor-item-closed mapping, virtual-desktop composition |
| `crates/screenshot-windows/src/dxgi.rs` | Topology validation, per-monitor error refinement, duplication pruning, virtual-desktop composition |
| `crates/screenshot-windows/src/gdi.rs` | Topology validation, virtual-desktop composition |
| `crates/screenshot-windows/src/manager.rs` | `capture_virtual_desktop` delegation |
| `crates/screenshot-windows/src/bin/display_probe.rs` | Real topology/DPI/awareness diagnostic |
| `crates/screenshot-windows/src/bin/dpi_probe.rs` | Per-awareness child probe (unaware/system/per-monitor/PMv2) |
| `crates/screenshot-windows/tests/phase3_desktop.rs` | 7 real-desktop tests (t10–t16) |
| `run_phase3_real_tests.ps1` | Interactive-token scheduled-task runner |
| `run_phase3_probe.ps1`, `run_phase3_extend.ps1`, `run_phase3_restore.ps1` | Topology diagnostics and display restore |
| `docs/api.md` | Phase 3 API/semantics section |
| `PHASE_3_REPORT.md` | This report |

Unit tests after Phase 3: **49** core + **47** windows + **1** doctest.

---

## 4. Implementation details

### 4.1 Monitor enumeration and topology

`enumerate_monitors()` now:

1. calls `ensure_per_monitor_v2()` and fails if the process is not PMv2;
2. returns error, not a fabricated 96 DPI, when `GetDpiForMonitor` fails;
3. reports physical `bounds`, signed virtual-desktop origins (negative when a
   monitor is left/above the primary), effective DPI and scale;
4. rejects an empty monitor set.

`TopologySnapshot` records the monitor set (id, name, origin, size, DPI).
Every monitor-space capture compares the topology after pixel acquisition and
discards the frame with `DisplayTopologyChanged` if anything moved, resized,
rescaled, connected or disconnected. The error text names the monitor and the
old/new geometry. The backend stays usable; the caller re-enumerates and
retries.

`MonitorId` remains the native `HMONITOR` bit pattern, stable for a topology
session. This run observed four different `HMONITOR` values for the same
physical display across device restarts/display switches
(`393651 → 1754662757 → 2098364 → 5246080`), confirming that ids must be
re-enumerated after topology changes and must not be persisted across sessions.

### 4.2 Per-monitor capture and disconnect handling

- `capture_screen(id)` re-enumerates, resolves the id, captures, then verifies
  the topology is unchanged. A missing id returns `MonitorNotFound` before
  capture.
- WGC maps a closed monitor capture item to `MonitorNotFound`; if
  `CreateForMonitor` fails and the monitor is no longer enumerated it reports
  `MonitorNotFound`, otherwise the native error.
- DXGI refines failures with the current topology: vanished monitor →
  `MonitorNotFound`, changed geometry/DPI → `DisplayTopologyChanged`,
  otherwise the native error. Duplication sessions for absent outputs are
  pruned.
- GDI uses the same before/after topology check.

### 4.3 Virtual desktop

`capture_virtual_desktop()` returns one BGRA8 frame covering
`virtual_desktop_bounds(all monitors)`:

- frame origin = union origin (may be negative);
- `monitor_id` = `MonitorId::VIRTUAL_DESKTOP` (raw 0);
- `capture_source` = `VirtualDesktopComposite`;
- every monitor is captured through that backend's real monitor path, then
  copied to its union-relative position;
- positions not covered by any monitor are opaque black `[0,0,0,255]`
  (documented, unit-tested);
- a topology change during composition discards the frame;
- WGC recreates its single session per monitor (acceptable for Phase 3; Phase 4
  will introduce persistent sessions/mailbox);
- DXGI keeps per-monitor duplications; GDI composes real BitBlt monitor
  captures.

### 4.4 DPI awareness enforcement

`ensure_per_monitor_v2()` no longer treats every `ERROR_ACCESS_DENIED` as
success. If the awareness is already set, it queries the real context and
accepts only `DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`; any other context
(unaware, system-aware, PMv1, GDI-scaled) produces a clear error explaining
that the process cannot be upgraded after windows exist. `DpiAwareness` and
`dpi_awareness()` expose the state for diagnostics.

### 4.5 Physical vs logical coordinates

- Physical pixels: native resolution; all frames and all `Rect`s.
- Logical pixels: what a DPI-unaware process sees (`physical * 96 / dpi`).
- `physical_to_logical` / `logical_to_physical`, point variants, and
  edge-based rectangle variants preserve the coordinate space.
- `STANDARD_SCALES` covers 100/125/150/175/200/250% (96/120/144/168/192/240
  DPI); 300% (288) is the test machine's real scale.
- Rectangle round-trips are exact on grid-aligned edges and can shift one edge
  by half a logical pixel otherwise; this is documented and tested.

---

## 5. Done-when verification

### 5.1 `cargo test -p screenshot-windows` — PASS

```text
running 47 tests
test result: ok. 47 passed; 0 failed; 0 ignored

running 7 tests  (real_desktop?) -> phase3_desktop: 0 passed, 7 ignored in the default run
running 9 tests  (real_desktop):   0 passed, 9 ignored in the default run
running 1 test   (doctest):        ok
```

The 16 real tests are `#[ignore]` by design so a default run never silently
substitutes a non-interactive environment. They were executed explicitly (§6).

### 5.2 `cargo build --workspace` — PASS, 0 warnings

Clean rebuild after `cargo clean -p screenshot-windows -p screenshot-core`:

```text
Compiling screenshot-core v0.1.0
Compiling screenshot-windows v0.1.0
Finished `dev` profile [unoptimized + debuginfo] target(s) in 2.88s
warning_lines=0
```

### 5.3 Real desktop tests in Session 1 — PASS (7/7 Phase 3, 9/9 Phase 2)

```text
test result: ok. 7 passed; 0 failed; 0 ignored  (phase3_desktop)
test result: ok. 9 passed; 0 failed; 0 ignored  (real_desktop, regression)
```

`results/phase3/REAL_TESTS_EXIT.txt` contains `0`.

### 5.4 Report + real screenshot samples — PASS

BMP samples, metadata, probe logs and the full run log are in
`results/phase3/` (§7).

---

## 6. Real-desktop test results

| Test | Result | Key evidence |
|---|---|---|
| `t10_display_topology_and_virtual_desktop_bounds` | PASS | 1 monitor `\\.\DISPLAY6` 3840x2160 at (0,0), 288 DPI (3.00x), primary; `SM_CMONITORS=1`, virtual screen `(0,0 3840x2160)` matches the union; `GetDpiForMonitor` agrees |
| `t11_per_monitor_capture_all_backends` | PASS | WGC, DXGI and GDI each captured 3840x2160 at origin (0,0), source `MonitorOutput`, 256 distinct byte values; the red marker window was found at the expected monitor-local coordinate |
| `t12_virtual_desktop_capture_all_backends` | PASS | All three backends returned 3840x2160 at (0,0), `VirtualDesktopComposite`, `MonitorId::VIRTUAL_DESKTOP`; marker verified at the union-relative position; 1-monitor layout has no gap |
| `t13_dpi_awareness_and_physical_logical_coordinates` | PASS | PMv2 enforced; 100–250% conversion matrix asserted; real 300%: DPI-unaware child sees `(0,0 1280x720)`, PMv2 child sees `(0,0 3840x2160)`, `EnumDisplaySettings` reports physical `3840x2160`; `GetDpiForWindow=288` |
| `t14_region_coordinate_spaces` | PASS | Window-client, monitor-local and virtual-desktop rectangles all returned origin `(238,305)` and the red marker for the same physical pixels; monitor-crossing region rejected with `InvalidArgument` |
| `t15_window_move_and_dpi_coordinates` | PASS (with honest limitation) | Same-monitor move: client origin `(218,285) → (418,385)`, frame origin follows, DPI stays 288. Cross-monitor DPI transition printed and recorded as **NOT VERIFIED** (1 monitor) |
| `t16_monitor_disconnect_errors_and_recovery` | PASS | Stale monitor id returns `MonitorNotFound` on WGC/DXGI/GDI (including monitor-space regions); the next capture with a current id succeeds |

Execution: `--test-threads=1`, interactive logon token, `results/phase3/real_test_run.log`.

### 6.1 Physical/logical real evidence (t13)

```text
DPI-unaware child:   monitor \\.\DISPLAY6 rect=(0,0 1280x720)  display_mode=3840x2160 dpi=96x96
Per-Monitor-V2 child: monitor \\.\DISPLAY6 rect=(0,0 3840x2160) display_mode=3840x2160 dpi=288x288
```

The same display is 1280x720 to a DPI-unaware process and 3840x2160 to a PMv2
process — exactly 3.00x at 288 DPI, matching
`physical_rect_to_logical(monitor.bounds(), 288, 288)`.
`EnumDisplaySettings` stays physical in both children, confirming the capture
API's physical pixel space.

### 6.2 Region coordinate spaces (t14)

```text
monitor 0 region origins: client (238,305), monitor (238,305), desktop (238,305)
```

All three `Rect` spaces agreed on the absolute origin, and every region's
center pixel matched the marker color. A monitor-local region extending past
the monitor returned `InvalidArgument` (never clamped).

---

## 7. Real samples saved

Under `results/phase3/`:

| Sample | Content |
|---|---|
| `per_monitor_wgc_monitor0.bmp` / `.txt` | 3840x2160 per-monitor capture (WGC) |
| `per_monitor_dxgi_monitor0.bmp` / `.txt` | 3840x2160 per-monitor capture (DXGI) |
| `per_monitor_gdi_monitor0.bmp` / `.txt` | 3840x2160 per-monitor capture (GDI) |
| `virtual_desktop_wgc.bmp` / `.txt` | Composed virtual-desktop frame (WGC) |
| `virtual_desktop_dxgi.bmp` / `.txt` | Composed virtual-desktop frame (DXGI) |
| `virtual_desktop_gdi.bmp` / `.txt` | Composed virtual-desktop frame (GDI) |
| `region_monitor0_desktop_space.bmp` / `.txt` | 80x60 region captured as a virtual-desktop rectangle |
| `dpi_probe_unaware.log`, `dpi_probe_v2.log` | Physical/logical evidence |
| `topology.txt`, `topology_probe.log` | Real topology at test time |
| `topology_after_extend.log`, `topology_after_restore.log` | Multi-monitor attempt and restore evidence |
| `real_test_run.log`, `real_test_notes.log` | Full run output and per-capture notes |
| `REAL_TESTS_EXIT.txt` | `0` |

---

## 8. NOT VERIFIED / limitations

1. **Real multi-monitor topology (>1 monitor).** Session 1 exposes one display.
   Enabling/restarting the installed virtual display driver and
   `DisplaySwitch /extend` did not add a monitor to the session topology; the
   environment was restored and re-probed. Negative origins, side-by-side and
   stacked layouts, gap fill, and topology-difference reporting are unit-tested;
   the virtual-desktop composition path ran for real with a one-monitor set.
   Real per-monitor capture of two or more monitors, mixed-DPI layouts, and
   cross-monitor window moves are **NOT VERIFIED**.
2. **Real system scaling at 100%–250%.** The only display runs at 300%
   (288 DPI). The full standard-scale conversion matrix (100/125/150/175/200/
   250%) is unit-tested and asserted in the real test process, and the real
   physical↔logical virtualization is verified at 300% with an independent
   DPI-unaware child. Changing the user's system scaling requires Settings/
   logoff and the machine offers no second display; no real 100%–250% system
   scaling was performed. Marked **NOT VERIFIED** rather than claimed.
3. **Real monitor hotplug during a capture.** The disconnect path is verified
   with stale/removed monitor ids (clear `MonitorNotFound`, then recovery) and
   by before/after topology snapshots, but no physical hotplug event was
   triggered. The `DisplayTopologyChanged` path is unit-tested at the
   comparison level.
4. **Mixed-DPI window transition** (task requirement) depends on (1).
5. Per-monitor capture with WGC recreates one session per monitor inside a
   virtual-desktop request; performance is not benchmarked (Phase 4).
6. No Phase 4 work: no persistent session, no latest-frame mailbox, no frame
   cache, no benchmark. The existing Phase 2 per-backend “latest delivered
   pixels” behavior is unchanged.
7. `probe/` was not modified.

---

## 9. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

# Unit + compile checks (no interactive desktop required)
cargo test -p screenshot-core -p screenshot-windows --offline
cargo build --workspace --offline

# Real desktop tests (interactive logon token, Session 1)
# Registered task: ScreenshotPhase3Tests, LogonType Interactive, RunLevel Limited
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase3_real_tests.ps1
Get-Content results\phase3\REAL_TESTS_EXIT.txt      # expected: 0
Get-Content results\phase3\real_test_run.log       # UTF-16LE

# Diagnostics (also require the interactive task)
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase3_probe.ps1
```

The offline flag is required because of the machine's stale global git proxy;
all crates are in the local cargo cache.

## 10. Phase 4 status

**Not started.** No persistent capture session, frame mailbox, buffer reuse,
consumer thread, or benchmark was implemented. Phase 4 must not begin until
this report is accepted.
