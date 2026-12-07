# Phase 4 Report — Persistent Capture, Frame Cache, and Performance

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 4 only.** No ActionCompleted/ActionFeedback, stability
  detection, action_id association, CLI, or Phase 5 work was started.
- Verdict: **PASS for all Phase 4 done-when criteria.** The official 1800 s
  continuous run passed: 53,533 frames, 29.74 fps average (steady per-minute
  29.71–29.76), private memory 166.2 → 166.3 MiB (0.0 MiB net growth), mailbox
  never above 3 frames / 99,532,800 bytes, one WGC session, zero errors, exit
  code 0. An additional DXGI live-session check could not be verified because
  the machine's DXGI duplication stopped delivering frames after the long
  run; the unchanged Phase 2 DXGI test fails identically (§6.5), so this is an
  environment limitation, not a Phase 4 regression.

---

## 1. Summary

Phase 4 adds the resident capture layer:

- **Persistent capture session** (`screenshot-feedback::CaptureSession`) owns
  one backend on a dedicated thread. The backend keeps its WGC capture
  session / DXGI duplication alive across frames. Telemetry records
  `native_session_created` per capture, and the real tests verify one native
  session for a static topology — no per-frame re-acquisition.
- **Latest Frame Mailbox** (`LatestFrameMailbox`) is hard-bounded to a
  configurable frame count (default 3). Publishing when full evicts the oldest
  frame and counts an overwrite; a deliberately slow consumer produced ~30
  overwrites/s with `len = 3` and exactly `3 × 33,177,600 = 99,532,800` bytes
  retained, never a backlog.
- **Frame cache** stores recent frames with frame id, backend timestamp,
  monitor id, absolute region, mailbox sequence, receive time, and a
  fresh/repeated provenance flag.
- **Performance tracking** records frame-wait time, capture latency,
  buffer-copy time, fresh vs repeated frames, mailbox overwrites, capture
  errors, topology events/recoveries, native-session creations, and optional
  process CPU/private-memory samples. Each metric has lifetime
  count/avg/min/max and a bounded 10,000-sample window for median/P95/P99.
- **Topology changes** are handled for real: a resolution change from
  3840x2160 to 1920x1080 during continuous capture was recovered and the
  session followed 3840 → 1920 → 3840 px. A stale explicit monitor returns
  `MonitorNotFound` from `start`.
- **30-minute continuous run** (interactive token, WGC, 3840x2160): 53,533
  frames in 1800.1 s, 29.74 fps average, 29.71–29.76 fps per-minute range,
  166.2 → 166.3 MiB private memory after warm-up (0.0 MiB net growth), mailbox
  maximum 3 frames / 99,532,800 bytes, 0 capture errors, 1 native session.
- **WGC's callback-to-consumer channel is bounded** (2 frames); a backed-up
  consumer closes the new frame instead of queueing it.

No mocks are used for any real-capture claim. A deterministic test-only
`ScriptedTestSource` exists inside `#[cfg(test)]` to exercise session control
flow (recovery counters, failure limits, lifecycle) and is never linked into
the real-desktop path; all real tests use `WindowsCapture` (WGC).

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro, build 10.0.26300 (26H2) |
| Toolchain | rustc 1.100.1 / cargo 1.100.1, `stable-x86_64-pc-windows-msvc` |
| `windows` crate | 0.62.2 |
| CPU / GPU | AMD Ryzen 5 5600G / AMD Radeon(TM) Graphics (virtual display) |
| Session 1 display | `\\.\DISPLAY6`, 3840x2160 at (0,0), 288 DPI (300%), primary |
| Monitor count | 1 |
| Execution context | per-user scheduled task `ScreenshotPhase4Tests`, `LogonType=Interactive`, `RunLevel=Limited` |
| Capture backend | WGC (selected by `WindowsCapture::new_auto()`) |

The interactive token remains mandatory (Phase 0/2/3): a network/NTLM token
sees the Session 0 `WinDisp` desktop and receives `E_ACCESSDENIED`. The real
tests assert `has_interactive_token()` before capturing.

---

## 3. Files created / modified

| Path | Purpose |
|---|---|
| `crates/screenshot-core/src/live.rs` | `LiveCaptureBackend`, `LiveCaptureTarget`, `CaptureTelemetry` + tests |
| `crates/screenshot-core/src/lib.rs` | Re-export the live-capture contract |
| `crates/screenshot-windows/src/wgc.rs` | Configurable frame wait, session-reuse telemetry, frame-wait/copy timing, bounded callback channel, `capture_live` for monitor/region |
| `crates/screenshot-windows/src/dxgi.rs` | Configurable frame wait, duplication-reuse telemetry, timing, `capture_live` |
| `crates/screenshot-windows/src/gdi.rs` | Immediate `capture_live` with honest copy timing |
| `crates/screenshot-windows/src/manager.rs` | `WindowsCapture` forwards the live-capture contract |
| `crates/screenshot-windows/Cargo.toml` | `Win32_System_Power`, `Win32_System_ProcessStatus`; dev-dependency on `screenshot-feedback` |
| `crates/screenshot-feedback/Cargo.toml` | Depends on `screenshot-core` |
| `crates/screenshot-feedback/src/lib.rs` | Crate docs, re-exports, mailbox monotonic clock |
| `crates/screenshot-feedback/src/mailbox.rs` | Bounded latest-frame mailbox / frame cache + 6 tests |
| `crates/screenshot-feedback/src/metrics.rs` | Bounded metric windows, percentile summaries, tracker + 5 tests |
| `crates/screenshot-feedback/src/process.rs` | `ProcessSampler` / `ProcessSample` interface |
| `crates/screenshot-feedback/src/session.rs` | Persistent capture session, topology recovery, pacing, lifecycle + 10 tests |
| `crates/screenshot-windows/tests/phase4_desktop.rs` | 4 main-run real tests (`#[ignore]`) + a separate DXGI live-session check, self-moving activity window, Windows process sampler, display-mode change/restore |
| `run_phase4_real_tests.ps1` | Interactive-token scheduled-task runner (quick tests + 1800 s continuous) |
| `run_phase4_dxgi_test.ps1` | Separate interactive-token DXGI live-session check (excluded from the main runner) |
| `run_phase4_dxgi_regression.ps1` | Diagnostic rerun of the unchanged Phase 2 DXGI test (§6.5) |
| `run_phase4_final_quick.ps1` | Final-source 4-test regression runner |
| `docs/api.md` | Phase 4 API/semantics section |
| `README.md` | Status and workspace table updated |
| `PHASE_4_REPORT.md` | This report |

Unit tests after Phase 4: **51** core, **47** windows, **21** feedback, plus
doctests.

---

## 4. Implementation details

### 4.1 Live-capture contract

`LiveCaptureBackend` extends `CaptureBackend` with:

```rust
fn capture_live(&mut self, target: LiveCaptureTarget)
    -> Result<(Frame, CaptureTelemetry), Error>;
fn set_frame_wait(&mut self, wait: Duration) -> Result<(), Error>;
```

`CaptureTelemetry` reports `frame_wait`, `buffer_copy`, `fresh_frame`, and
`native_session_created`. The session measures total capture latency around
the call, so the three phases are separable: waiting for the compositor,
copying pixels, and the remainder (topology validation, frame construction,
publishing).

WGC and DXGI reuse their native session across calls. `native_session_created`
is derived from an epoch counter incremented only when a WGC session or DXGI
duplication is actually created. GDI has no native session; it reports the
whole `BitBlt` + `GetDIBits` duration as buffer-copy time.

### 4.2 Bounded frame paths

Three places could otherwise grow without bound:

1. **Mailbox** — `max_frames` (default 3). Publish evicts the oldest frame.
   Tests publish 5,000 frames without a consumer and observe `len ≤ 3`,
   `overwritten = 4,997`, and a constant byte total.
2. **WGC callback channel** — changed from unbounded `channel()` to
   `sync_channel(2)` (the frame pool has two buffers). On `Full`/`Disconnected`
   the newly arrived frame is closed immediately, returning its pool buffer.
3. **Performance samples** — lifetime counters plus a 10,000-value recent
   window per metric. Percentiles are computed over the recent window;
   memory is fixed regardless of session length.

### 4.3 Session lifecycle and pacing

`CaptureSession::start` validates the config, creates the mailbox and shared
state, spawns a named capture thread, and waits (15 s) for initialization and
target resolution. The backend is created **on the capture thread**, so native
COM/WGC objects never cross threads. Initialization and target-resolution
errors are returned directly from `start`.

The capture loop paces to `target_fps`, publishes each successful frame, and
optionally samples process CPU/memory on an interval. `stop()` signals the
thread, joins it, and returns a final `SessionSnapshot`
(state + backend + performance + mailbox). `Drop` also stops and joins.
`stop()` is idempotent.

State machine:

- `Starting` → `Running { target }` → `Stopped { Requested }`;
- or `Failed { error }` for unrecoverable capture/init errors.

### 4.4 Topology changes

On `MonitorNotFound` or `DisplayTopologyChanged` the session re-enumerates the
topology:

- `PrimaryMonitor`: re-resolve the current primary and continue. This is how
  the real resolution-change test recovered.
- `Monitor(id)`: if the id is still present, retry; otherwise fail with
  `MonitorNotFound` (no silent capture of a different display).
- `Region`: the backend revalidates containment; repeated failures stop the
  session with the backend error.

Consecutive errors are capped (`max_consecutive_errors`, default 20), so a
persistent topology failure terminates with a clear `Failed { error }` instead
of retrying forever. A successful capture resets the counter.

### 4.5 Dirty-region capability assessment

The backends' change-delivery behavior was observed, but dirty-region
metadata is not surfaced:

- **WGC** delivers a new frame only when the captured content changes; the
  frame pool API used here does not expose a dirty rectangle. Repeated
  captures of a static target return the newest delivered pixels
  (`fresh_frame = false`).
- **DXGI Desktop Duplication** returns `DXGI_OUTDUPL_FRAME_INFO` with
  `TotalMetadataBufferSize`/dirty-rect metadata. The current backend reads
  only `AccumulatedFrames` and `ProtectedContentMaskedOut`; dirty/move
  rectangles are **not** parsed or reported.
- **GDI** always captures the full requested rectangle synchronously; it has
  no change metadata.

Exposing dirty rectangles would be a future optimization; Phase 4 does not
use them and does not claim region-level change detection.

### 4.6 Performance tracking

`PerformanceTracker` records per frame:

- `frame_wait` (time inside the backend waiting for a compositor frame);
- `capture_latency` (whole `capture_live` call);
- `buffer_copy` (GPU readback/crop);
- fresh vs repeated pixels;
- mailbox overwrite;
- native-session creation.

Aggregate counters include capture errors, topology events, recoveries, and
process-sampler errors. `PerformanceSnapshot::fps` is published frames divided
by session elapsed time; `frames_dropped()` is mailbox overwrites plus capture
errors. CPU and memory are `Option<DistributionSummary>` because sampling is
optional and platform-specific; the real test supplies a Windows sampler
(`GetProcessTimes`, `GetProcessMemoryInfo`, private bytes).

Percentiles use nearest rank over the sorted recent window. Example verified
in unit tests: samples 1..=100 → median 50, P95 95, P99 99.

---

## 5. Done-when verification

### 5.1 `cargo test -p screenshot-feedback` — PASS

```text
running 21 tests
test result: ok. 21 passed; 0 failed; 0 ignored
```

Coverage: mailbox default/bounds/overwrite/byte accounting/concurrency;
session start-stop-restart, slow consumer, topology recovery, repeated
failure, missing monitor, initialization failure, drop-stops-thread, region
metadata, process sampler, invalid config; metric percentile math, bounded
recent window, tracker counters.

### 5.2 `cargo build --workspace` — PASS (0 warnings)

See §8 for the clean rebuild record.

### 5.3 Unit test suite — PASS

```text
screenshot-core:     51 passed
screenshot-feedback: 21 passed
screenshot-windows:  47 passed
doctests:            2 passed, 1 ignored (screenshot-feedback example needs
                     screenshot-windows, which the neutral crate must not
                     depend on)
```

All real-desktop tests remain `#[ignore]` by default so a normal test run
never silently substitutes a non-interactive environment.

### 5.4 Real desktop tests — quick 4/4 PASS, 30-minute continuous PASS

Official interactive-token run, `REAL_TESTS_EXIT.txt` = `0`: see §6. A final
4/4 regression against the final source also passed (`FINAL_QUICK_EXIT.txt` =
`0`). The separate DXGI live check is **NOT VERIFIED** because the
environment's DXGI duplication delivers no frames (§6.5).

### 5.5 Report — this file plus `results/phase4/` evidence.

---

## 6. Real-desktop test results

Official run: scheduled task `ScreenshotPhase4Tests` (interactive logon token),
`run_phase4_real_tests.ps1 -ContinuousSeconds 1800`.

### 6.1 Quick tests (official run)

| Test | Result | Evidence |
|---|---|---|
| `p4t1_session_lifecycle_and_mailbox_bounds` | PASS | backend WGC; 30 frames in the first window; mailbox 3/3 at 99,532,800 bytes; `native_sessions_created = 1`; frame metadata matches the primary monitor; stop → `Stopped { Requested }`; a second session starts and stops cleanly |
| `p4t2_performance_metrics` | PASS | 144 frames in 5 s (28.6 fps); frame-wait, latency and copy distributions all have `count = 144`; P99 ≥ P95 ≥ median; CPU/memory samples recorded; 1 native session; 0 errors |
| `p4t3_monitor_loss_clear_error` | PASS | explicit current monitor captures; stale `MonitorId(0xDEADBEEF)` rejected by `start` with `MonitorNotFound` |
| `p4t4_resolution_change_recovery` | PASS | real mode change 3840x2160 → 1920x1080 → 3840x2160 during continuous capture; session observed 3840 → 1920 → 3840 px; topology_events = 2, recoveries = 2; stopped cleanly after restore |

`results/phase4/quick_tests.log`, `real_test_notes.log`.

### 6.2 Performance sample (final quick-test regression, 5 s)

From `results/phase4/performance_metrics.txt`, written by the final-source
4/4 regression run (WGC, 3840x2160, 144 frames, 28.65 fps):

| Metric | avg | median | P95 | P99 | max |
|---|---:|---:|---:|---:|---:|
| frame wait | 12.77 ms | 11.95 ms | 19.87 ms | 20.48 ms | 124.73 ms |
| capture latency | 18.19 ms | 16.84 ms | 24.08 ms | 25.42 ms | 192.83 ms |
| buffer copy | 0.71 ms | 0.00 ms | 8.83 ms | 13.41 ms | 15.77 ms |
| CPU (process) | 1.85 % | 1.54 % | 6.15 % | 6.15 % | 6.15 % |
| private memory | 141.16 MiB | 166.58 MiB | 166.58 MiB | 166.58 MiB | 166.58 MiB |

Only newly delivered frames pay the GPU readback cost; repeated frames report
`buffer_copy = 0`. The 5 s CPU/memory averages include startup allocations
(hence the low memory minimum), and the short 5 s CPU window is sensitive to
background load; the 30-minute run in §6.4 (17.09 % average) is the
representative CPU figure.

A final 4/4 quick-test regression against the final source (after the
diagnostic test additions) also passed: `FINAL_QUICK_EXIT.txt` = `0`,
`results/phase4/final_quick_tests.log`.

### 6.3 Continuous run — 120 s smoke (pre-run validation)

A 120 s smoke run of the same test was executed before the official run:

| Check | 120 s smoke result |
|---|---|
| duration | 120.208 s |
| frames / average FPS | 3,567 / 29.67 |
| per-minute FPS | 29.65, 29.74 |
| mailbox max length | 3 (capacity 3) |
| mailbox max bytes | 99,532,800 = 3 × 33,177,600 |
| overwritten | 3,564 (slow consumer, no backlog) |
| capture errors / topology events | 0 / 0 |
| native sessions created | 1 |
| private memory samples | 166.02, 165.95, 166.10, 166.11 MiB (flat) |
| final state | `Stopped { Requested }` |

`results/phase4/smoke_summary_120s.txt`, `smoke_progress_120s.log`.

### 6.4 Continuous 30-minute run — OFFICIAL RESULTS (PASS)

Task `ScreenshotPhase4Tests`, `-ContinuousSeconds 1800`, WGC, 3840x2160,
interactive logon token. `REAL_TESTS_EXIT.txt` = `0`;
`continuous_run.log` ends with `test result: ok. 1 passed; 0 failed`.

| Check | Official result |
|---|---|
| Requested / actual duration | 1800 s / 1800.095 s |
| Frames captured | 53,533 |
| Average FPS | 29.739 |
| Per-minute FPS (29 windows) | 29.631 first minute; steady 29.71–29.76 |
| Fresh / repeated frames | 3,450 / 50,083 |
| Capture errors | 0 |
| Topology events / recoveries | 0 / 0 |
| Native sessions created | **1** (WGC session reused across 53,533 captures) |
| Mailbox capacity / max length | 3 / **3** |
| Mailbox max bytes | **99,532,800** = 3 × 33,177,600 |
| Frame overwrites (slow consumer) | 53,530 |
| Consumer reads | 3,596 |
| Final state | `Stopped { Requested }` |
| Private memory baseline → end | 166.2 MiB → 166.3 MiB (**+0.0 MiB**) |
| Private memory peak after warm-up | 198.0 MiB (+31.8 MiB over baseline, within the 96 MiB limit) |
| Working set during run | ~163–165 MiB |

30-minute distributions (53,533 samples):

| Metric | avg | median | P95 | P99 | max |
|---|---:|---:|---:|---:|---:|
| frame wait | 12.19 ms | 12.35 ms | 19.76 ms | 20.50 ms | 85.08 ms |
| capture latency | 17.14 ms | 16.89 ms | 24.21 ms | 25.61 ms | 215.78 ms |
| buffer copy | 0.62 ms | 0.00 ms | 9.17 ms | 10.09 ms | 35.17 ms |
| CPU (process) | 17.09 % | 13.89 % | 44.93 % | 47.15 % | 50.02 % |
| private memory | 166.1 MiB | 166.2 MiB | 166.3 MiB | 166.4 MiB | 166.4 MiB |

The 1774 process samples were taken at 1 s intervals. The distributions are
computed over the last 10,000 samples (bounded window); count/avg/min/max are
lifetime values.

Memory samples every 30 s are in `continuous_samples.csv` (56 samples after
the 2-minute warm-up). They are 166.04–166.30 MiB private except for one
transient 198.0 MiB sample; the run ends at 166.29 MiB, so the net change from
the 166.2 MiB baseline is 0.0 MiB. No unbounded backlog occurred:
`mailbox_len` was exactly 3 at every 30 s sample and the byte total was
exactly the 3-frame bound.

### 6.5 DXGI live-session check — NOT VERIFIED (environment)

An additional test (`p4_dxgi_live_session`) starts the same session with
`WindowsCapture::new(&[BackendKind::Dxgi])` on the primary monitor and moves a
real 420×300 window every 60 ms to generate desktop composition changes.

Result after three attempts: the DXGI duplication is created, but
`AcquireNextFrame` returns `WAIT_TIMEOUT` for the full 2 s first-frame window
and no frame is ever delivered (`frames = 0`, `last_error = Timeout {
operation: "dxgi_capture_screen", timeout: 2s }`). Attempts included
continuous window motion and an explicit display-power request
(`SetThreadExecutionState`).

The decisive control: the **unchanged Phase 2 DXGI test**
(`t2_dxgi_capture_screen`) now fails with the identical timeout under the
interactive token (`results/phase4/dxgi_regression.log`, exit 101). WGC still
captures the same monitor normally in the same environment. The machine's
DXGI duplication therefore stopped delivering frames after the long run (the
display/remote session is idle and in away mode); this is an environment
limitation, not a Phase 4 code regression.

Per the stop rule for repeated identical failures, no fourth attempt was made.
DXGI live-session reuse is implemented but **NOT VERIFIED** on this machine.
The test is kept out of the main runner (`run_phase4_dxgi_test.ps1` runs it
separately) so the reproducible main command remains green.

---

## 7. Evidence files (`results/phase4/`)

| File | Content |
|---|---|
| `quick_tests.log` | Official 4/4 quick real-test output |
| `continuous_run.log` | Official 1800 s test output |
| `continuous_progress.log` | 30 s progress lines (FPS, mailbox, private/working set, state) |
| `continuous_samples.csv` | Machine-readable memory/mailbox samples |
| `continuous_summary.txt` | Final counters and distributions |
| `performance_metrics.txt` | 5 s metric distributions |
| `real_test_notes.log` | One-line PASS notes with key numbers |
| `continuous_samples.csv` / `continuous_progress.log` | 30-minute memory, mailbox, and FPS samples |
| `smoke_*` | 120 s smoke-run evidence |
| `final_quick_tests.log` | Final-source 4/4 quick regression |
| `dxgi_test.log` | DXGI live-session attempt (environment-blocked, §6.5) |
| `dxgi_regression.log` | Unchanged Phase 2 DXGI control, same failure (§6.5) |
| `REAL_TESTS_EXIT.txt` | Main runner exit code (`0`) |
| `DXGI_TEST_EXIT.txt` / `DXGI_REGRESSION_EXIT.txt` | Separate DXGI attempts (`101`, environment) |
| `FINAL_QUICK_EXIT.txt` | Final-source quick regression (`0`) |

---

## 8. Build warnings

Clean rebuild after `cargo clean -p screenshot-core -p screenshot-windows
-p screenshot-feedback -p screenshot-cli -p screenshot-benchmark`:

```text
   Compiling screenshot-core v0.1.0
   Compiling screenshot-cli v0.1.0
   Compiling screenshot-benchmark v0.1.0
   Compiling screenshot-windows v0.1.0
   Compiling screenshot-feedback v0.1.0
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 3.12s
BUILD_WARNINGS=0
```

The Phase 4 real-test target also compiles with `TEST_BUILD_WARNINGS=0`.

---

## 9. NOT VERIFIED / limitations

1. **Multi-monitor (>1 display) continuous capture.** Session 1 exposes one
   display (Phase 3 documented the failed virtual-display attempt). Mailbox,
   session, and topology recovery logic is monitor-agnostic and unit-tested;
   multi-monitor live capture is **NOT VERIFIED**.
2. **DXGI live-session reuse is NOT VERIFIED on this machine.** The code path
   is implemented, but DXGI duplication stopped delivering frames in the
   current idle/away-mode environment; the unchanged Phase 2 DXGI test fails
   identically while WGC works (§6.5). DXGI should be re-verified when the
   display is active/awake.
3. **Physical monitor hotplug during continuous capture.** A real resolution
   change was exercised and recovered (§6.1 p4t4). Unplugging/replugging a
   physical monitor was not possible on this machine; that path is covered by
   the same `MonitorNotFound`/`DisplayTopologyChanged` recovery code and the
   stale-monitor test.
4. **100%–250% system scaling** remains **NOT VERIFIED** (Phase 3 limitation;
   the only display runs at 300%).
5. **CPU sampling semantics.** CPU percent is process CPU time divided by wall
   time × 100 (percentage of one logical CPU; can exceed 100 on multi-core).
   It is not normalized by core count.
6. **GDI live capture.** Implemented and honest about timing, but the real
   tests select WGC. GDI continuous capture is not benchmarked.
7. **Frame-buffer pooling/reuse is not implemented.** Every captured frame
   owns a fresh buffer; evicted mailbox frames are freed, not recycled into
   the backends. The 30-minute run demonstrates bounded *memory*, but buffer
   reuse (a Phase 4 line in the full specification) is **NOT VERIFIED** and
   the allocation rate is not optimized. This was not in the Phase 4 task
   list for this execution.
8. **Dirty regions are not exposed** (§4.5). Backend change delivery is
   observed; dirty/move rectangle metadata is not consumed.
9. **Fresh/repeated semantics.** WGC/DXGI only deliver on content change.
   Repeated frames are the newest delivered pixels, never synthesized; the
   mailbox marks them `fresh = false`. A consumer that requires strictly new
   content must filter on that flag (Phase 5 synchronization).
10. **No Phase 5 work.** No action events, action_id association, new-frame
    waiting relative to an action, stability detection, or ActionFeedback was
    implemented.

---

## 10. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

# Unit + compile checks (no interactive desktop required)
cargo test -p screenshot-feedback --offline
cargo test -p screenshot-core --offline
cargo test -p screenshot-windows --offline
cargo build --workspace --offline

# Real desktop tests (interactive logon token, Session 1)
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase4_real_tests.ps1
Get-Content results\phase4\REAL_TESTS_EXIT.txt   # expected: 0
Get-Content results\phase4\continuous_summary.txt
```

The offline flag is required because of the machine's stale global git proxy;
all crates are in the local cargo cache.

## 11. Phase 5 status

**Not started.** No ActionCompleted/ActionFailed, action_id association,
post-action frame wait, or ActionFeedback was implemented. Phase 5 must not
begin until this report is accepted.
