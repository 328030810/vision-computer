# Phase 5 Report — ActionFeedback (action-completion screenshot feedback)

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 5 only.** No Phase 6 work (CLI commands, diagnostics,
  packaging, release) was started.
- Verdict: **PASS for all Phase 5 done-when criteria.** The final-source
  interactive-token run passed 4/4 real-desktop tests (exit code `0`): real
  injected click, type, drag, and scroll each returned a frame strictly newer
  than the completion baseline with the correct `action_id`; an old frame was
  rejected; stale republished pixels on a static desktop produced an explicit
  `Timeout`, never a success; region feedback and stability detection worked;
  deferred mailbox-mode feedback returned verified post-action frames.
  `cargo test -p screenshot-feedback` passes 59 tests, and
  `cargo build --workspace` completes with 0 warnings.

---

## 1. Summary

Phase 5 closes the action → screenshot loop in `screenshot-feedback`:

- **Events.** `ActionCompleted` (`action_id`, `action_type`, `completed_at_ns`,
  optional target region/window, optional summary) and `ActionFailed`
  (`action_id`, `action_type`, `error_code`, `error_message`, `failed_at_ns`).
  `ActionKind` covers `Click`, `Type`, `Drag`, `Scroll`, and `Other`.
- **Correlation.** Every `ActionFeedback` carries the input `action_id`, its
  `action_type`, the `baseline_frame_id`, the returned `frame_id`,
  `frame_timestamp_ns`, `frame_received_at_ns`, and timing fields. Feedback
  for a failed action is returned immediately with `success = false`,
  `frame = None`, `ActionOutcome::Failed`, and `FeedbackError::ActionFailed`.
- **Baseline rule.** The baseline is the frame current at
  `completed_at_ns` when that monotonic timestamp is usable (the newest
  retained mailbox record received at or before it, up to 60 s old). Otherwise
  the baseline is the newest frame at receipt and the feedback explicitly
  reports `BaselineBasis::ReceiptTime` ("capture after request") instead of
  claiming strict completion synchronization.
- **Newness rule.** A candidate is new only when all three ordering relations
  are strictly greater than the baseline: mailbox publish `sequence`, backend
  `frame_id`, and `content_sequence` (the publish sequence of the compositor
  delivery that produced the pixels). The third rule is the anti-old-frame
  guard: WGC republishes the last delivered pixels with a new frame id and
  timestamp on a static target, and those records are rejected. A final
  validation before returning re-checks the same rule and returns
  `FeedbackError::StaleFrame` rather than ever passing an old frame off as new.
- **Wait and timeout.** After completion, the consumer polls the bounded
  mailbox (default every 2 ms) until a new frame passes the rule or the
  configurable `new_frame_timeout` (default 2 s) expires. Expiry is
  `FeedbackError::Timeout` with the baseline, the newest rejected candidate,
  and the rejection reason. The capture thread is never blocked.
- **Modes.** `Full` returns the session's complete frame; `Region` crops the
  post-action frame to the action's `target_region` in virtual-desktop physical
  pixels. A region that is empty, in another coordinate space, or not fully
  contained is an explicit error.
- **Stability (optional).** After the first verified new frame, the consumer
  can wait until a selected region stops changing for a configured duration.
  A `max_wait` expiry returns the newest verified post-action frame with
  `StabilityReport { stable: false, timed_out: true }`; it never claims
  stabilization that did not happen and never returns an old frame.
- **Deferred / mailbox mode.** `begin_deferred(event)` records the completion
  baseline and returns a ticket without blocking. The agent can call
  `resolve(&ticket)` later; a repeated publish whose `content_sequence` proves
  it carries post-action compositor content is acceptable even after the fresh
  record itself was evicted from the 3-frame mailbox.
- **Mailbox provenance.** `FrameRecord` gained `content_sequence` so content
  lineage survives bounded-mailbox eviction. The mailbox remains hard-bounded
  at 3 frames.

No mocks are used for any real-capture claim. The unit tests drive the
synchronization logic through real `LatestFrameMailbox` instances; the real
tests use WGC on the real desktop, a real Win32 test window, and real
`SendInput` mouse/keyboard events.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro, build 10.0.26300 (26H2) |
| Toolchain | rustc 1.100.1 / cargo 1.100.1, `stable-x86_64-pc-windows-msvc` |
| `windows` crate | 0.62.2 |
| CPU / GPU | AMD Ryzen 5 5600G / AMD Radeon(TM) Graphics (virtual display) |
| Session 1 display | `\\.\DISPLAY6`, 3840x2160 at (0,0), 288 DPI (300%), primary |
| Execution context | per-user scheduled task `ScreenshotPhase5Tests`, `LogonType=Interactive`, `RunLevel=Limited` |
| Capture backend | WGC (`WindowsCapture::new_auto()`) |
| Input injection | Win32 `SendInput` (mouse + `KEYEVENTF_UNICODE` keyboard) |

The interactive token remains mandatory (Phase 0/2/3/4). The real tests assert
`has_interactive_token()` before capturing or injecting input.

---

## 3. Files created / modified

| Path | Purpose |
|---|---|
| `crates/screenshot-feedback/src/action_event.rs` | `ActionId`, `ActionKind`, `ActionCompleted`, `ActionFailed` + tests |
| `crates/screenshot-feedback/src/synchronizer.rs` | `FrameBaseline`, `BaselineBasis`, `StaleFrameReason`, strict new-frame wait, `DeferredAction` + tests |
| `crates/screenshot-feedback/src/stability.rs` | `StabilityConfig`, sampled pixel comparison, `StabilityDetector` wait, `StabilityReport` + tests |
| `crates/screenshot-feedback/src/feedback.rs` | `ActionFeedbackSession`, `ActionFeedback`, `ActionFeedbackConfig`, `FeedbackMode`, `FeedbackError`, region crop, deferred resolve + tests |
| `crates/screenshot-feedback/src/mailbox.rs` | `FrameRecord.content_sequence` provenance + tests |
| `crates/screenshot-feedback/src/lib.rs` | Module/re-export/doc updates |
| `crates/screenshot-windows/Cargo.toml` | `Win32_UI_Input_KeyboardAndMouse` feature for real input tests |
| `crates/screenshot-windows/tests/phase5_desktop.rs` | 4 real-desktop tests: real window, real `SendInput`, WGC feedback |
| `run_phase5_real_tests.ps1` | Interactive-token scheduled-task runner |
| `docs/api.md` | Phase 5 API/semantics section (18.5) and `content_sequence` |
| `README.md` | Status, workspace table, Phase 5 test command/report link |
| `results/phase5/` | Exit marker, raw/UTF-8 test log, notes, build/unit logs |
| `PHASE_5_REPORT.md` | This report |

Unit tests after Phase 5:

```text
screenshot-core:     51 passed + 1 doctest
screenshot-feedback: 59 passed + 1 ignored doctest (platform-neutral crate)
screenshot-windows:  47 passed
Phase 5 real tests:   4 passed
```

---

## 4. Implementation details

### 4.1 Completion-time baseline

`FrameBaseline::capture_at(mailbox, completed_at_ns)`:

- Uses `completed_at_ns` only if it is non-zero, not in the future on the
  feedback process's monotonic clock, and at most
  `MAX_COMPLETION_AGE_NS` (60 s) old.
- Scans the retained mailbox snapshot for the newest record with
  `received_at_ns <= completed_at_ns` and uses it as the baseline
  (`BaselineBasis::CompletionTimestamp`). A frame that arrives after
  completion but before the event is delivered is therefore **not** folded
  into the baseline; it can be returned as new.
- If the mailbox was empty at completion and is still empty, the baseline is
  empty and the first fresh delivery is new.
- If the completion timestamp is unusable, or the mailbox contains only
  frames received after completion (the completion-time frame is no longer
  provable), the baseline falls back to the newest frame at receipt
  (`BaselineBasis::ReceiptTime`). This is the "request-time capture" case the
  specification requires to be marked explicitly.

`ActionCompleted::new` stamps the event with `screenshot_feedback::monotonic_now_ns()`,
the same process-wide monotonic clock the mailbox uses, so in-process
executors get completion-time baselines. External executors with a different
clock epoch automatically fall back to receipt-time baselines rather than
comparing incomparable clocks.

### 4.2 Strict newness and the anti-old-frame guard

`FrameBaseline::validate(candidate)` rejects unless:

1. `candidate.sequence > baseline.sequence` (mailbox publish order);
2. `candidate.frame_id > baseline.frame_id` (strictly increasing backend id);
3. `candidate.content_sequence > baseline.content_sequence` (the pixels come
   from a compositor delivery after the baseline);
4. `candidate.received_at_ns >= baseline.received_at_ns`.

`content_sequence` is set by the mailbox: a fresh publish sets it to its own
sequence; a repeated publish inherits the most recent fresh sequence. This
makes repeated captures of old pixels identifiable even when their frame id
and publish sequence are newer. `wait_for_new_frame` ignores failed
candidates and continues; the pre-return validation maps any failure to
`FeedbackError::StaleFrame`. There is no code path that returns a stale
record as a successful feedback.

This matters in real capture: on a static target, WGC publishes the cached
pixels every capture cycle with a new frame id, timestamp, and mailbox
sequence. A frame-id-only implementation would return an old image within
~33 ms. The real p5t2 test observes these records and times out instead.

### 4.3 Timeout, failure, and timing semantics

- `submit_completed` captures the baseline, waits up to
  `new_frame_timeout`, and returns `ActionFeedback` on success.
- Timeout is `Err(FeedbackError::Timeout { action_id, timeout,
  baseline_frame_id, baseline_basis, last_candidate_frame_id,
  last_rejected })`.
- `submit_failed` never waits and never captures; it returns `Ok` feedback
  with `success = false`, `frame = None`, and `error =
  Some(FeedbackError::ActionFailed { .. })`.
- `latency_ms` = action completion (event timestamp when usable, otherwise
  event receipt) → returned frame's mailbox receive time.
- `wait_duration_ms` = start of this feedback wait (submission, or `resolve`
  for deferred feedback) → returned frame's receive time.
- `event_to_frame_ms` is present only when the event completion timestamp is
  usable on the feedback clock.
- All timing is monotonic; no wall-clock time is used.

### 4.4 Full and Region modes

`FeedbackMode::Full` returns `Arc::clone(&record.frame)` with no pixel copy.
`FeedbackMode::Region` requires the event's `target_region`:

- non-empty,
- `CoordinateSpace::VirtualDesktop` physical pixels,
- fully contained in the captured frame.

It copies only the requested rows into a new `Frame` that preserves the
backend `frame_id`, `timestamp_ns`, monitor id, and `capture_source`, and sets
the origin/size to the action region. A non-contained or wrong-space region
returns an explicit error (`RegionOutOfBounds` / `InvalidArgument`); it is
never silently clipped or substituted with a full frame.

### 4.5 Stability detection

`StabilityConfig` is disabled by default. When enabled, after the first
verified new frame the consumer compares each later retained frame against the
previous one over the configured region:

- comparison is sampled every `sample_step`-th pixel in both axes, so a 4K
  full-frame comparison stays bounded;
- `changed_fraction_tolerance` allows a configured fraction of sampled pixels
  to differ;
- any change resets the stable clock;
- a frame-size/origin/pixel-format change counts as a change;
- when stable for `stable_duration`, the last compared record is returned;
- when `max_wait` expires first, the last compared verified record is returned
  with `StabilityReport { stable: false, timed_out: true, .. }`.

The detector polls and sleeps on the consumer side; the capture thread is
untouched.

### 4.6 Deferred (mailbox) mode and concurrency

`begin_deferred(event)` validates the mode/region, records the baseline and
the mirror monotonic receive time, and returns a `DeferredAction` without
blocking. `resolve(&ticket)` waits starting at the resolve call, using the
original completion baseline. If content arrived while deferred, resolution is
immediate; if the fresh record was evicted by repeated publishes, the
inherited `content_sequence` still proves the newest pixels post-date the
baseline. If no post-baseline compositor delivery ever occurred, resolve times
out exactly like immediate feedback.

`ActionFeedbackSession` holds only `Arc<LatestFrameMailbox>` and immutable
configuration, so it is `Send + Sync`. Concurrent actions each snapshot their
own baseline and keep their own `action_id`. They do not serialize; overlapping
actions may receive the same frame content. This is the documented concurrency
rule.

---

## 5. Done-when verification

### 5.1 `cargo test -p screenshot-feedback` — PASS

```text
running 59 tests
test result: ok. 59 passed; 0 failed; 0 ignored
doc-tests: 0 passed; 0 failed; 1 ignored
```

New Phase 5 unit coverage includes:

- old frame rejected as stale (equal frame id/sequence and pre-baseline
  content republished with newer frame ids);
- new content after the baseline passes;
- completion-time baseline selects the frame current at completion, not a
  frame that arrived between completion and receipt;
- unusable/future/zero completion timestamps fall back to receipt time;
- waiter ignores stale republication, finds the eventual fresh frame, and
  times out instead of returning stale pixels;
- click/type/drag/scroll event kinds and `action_id` correlation;
- per-action feedback with completion-time basis, latency, wait, and event
  timestamps;
- deferred resolve after the fresh record was evicted by repeated publishes;
- deferred resolve timeout without new content;
- Region crop exact pixels/dimensions/origin; region out-of-bounds; missing or
  wrong-space target region;
- failed-action explicit unsuccessful feedback with no frame;
- stability settles after a later change; stability `max_wait` returns a
  verified frame with `stable = false, timed_out = true`;
- concurrent submissions keep independent action ids;
- invalid configurations are rejected;
- mailbox `content_sequence` inheritance across fresh/repeated publishes.

### 5.2 `cargo build --workspace` — PASS (0 warnings)

Clean rebuild after `cargo clean -p` for all five workspace crates:

```text
   Compiling screenshot-core v0.1.0
   Compiling screenshot-cli v0.1.0
   Compiling screenshot-benchmark v0.1.0
   Compiling screenshot-windows v0.1.0
   Compiling screenshot-feedback v0.1.0
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 3.15s
WARNINGS=0
```

The Phase 5 real-test target also compiles with 0 warnings.

### 5.3 Unit test suites — PASS

See `results/phase5/unit_tests.log`:

```text
screenshot-core:     51 passed + 1 doctest
screenshot-feedback: 59 passed + 1 ignored doctest
screenshot-windows:  47 passed
```

All real-desktop tests remain `#[ignore]` by default.

### 5.4 Real-desktop tests — 4/4 PASS (final source)

Official run: scheduled task `ScreenshotPhase5Tests` (interactive logon
token), `run_phase5_real_tests.ps1`. `REAL_TESTS_EXIT.txt` = `0`.
`real_tests.log` ends with `test result: ok. 4 passed; 0 failed` in 9.42 s.
Two earlier runs of the same four tests also passed (9.69 s and 10.35 s); the
final run was made against the final source, including the deferred-test
completion-ordering fix.

---

## 6. Real-desktop test results

The test window is a real top-level Win32 window created by the test process,
made topmost, painted with GDI. Actions are real system input events injected
with `SendInput`; capture is the real WGC primary-monitor session at 30 fps.
Each test asserts that the UI state actually changed (click count, typed
count, drag x, scroll offset), so an input that never reached the window
cannot pass.

### 6.1 `p5t1_click_type_drag_scroll_return_new_frames` — PASS

Window client region: `Rect { x: 418, y: 385, width: 724, height: 497,
space: VirtualDesktop }`.

| Action | action_id | Baseline frame | Returned frame | latency_ms | Evidence |
|---|---|---:|---:|---:|---|
| Click | 1001 | 36 | 38 | 38.05 | click count increased; region pixels changed |
| Type (`Ph5!`) | 1002 | 50 | 51 | 6.31 | 4 `WM_CHAR`s; typed bar grew |
| Drag | 1003 | 63 | 64 | 15.73 | `drag_x` changed to 520; release shade changed |
| Scroll | 1004 | 70 | 72 | 65.78 | scroll offset changed |

For every action the test asserts:

- `action_id` and `action_type` match the submitted event;
- `baseline_basis == CompletionTimestamp`;
- `returned frame_id > baseline_frame_id > pre-action frame_id`;
- `frame` is present, BGRA8, with timestamp and receive time;
- `capture_source == MonitorOutput`;
- `event_to_frame_ms` is present;
- sampled pixel comparison of the pre-action frame and the returned frame over
  the action region reports at least one changed pixel (proving the returned
  pixels are not the pre-action bytes);
- sequential feedback frame ids strictly advance: `[38, 51, 64, 72]`.

### 6.2 `p5t2_old_frame_rejected_and_timeout_explicit` — PASS

- **Old-frame validation fails as required.** The current real frame (id 27)
  was used as the baseline and as the candidate; validation returned
  `PublishNotNewer { baseline: 27, candidate: 27 }`.
- **Static-desktop timeout.** After confirming no fresh compositor delivery
  for 350 ms, a deferred ticket was created and resolved with a 300 ms
  timeout. The capture loop published repeated frames with new frame ids but
  the same pre-action content; the wait returned
  `FeedbackError::Timeout`, with the newest candidate frame 46 rejected as
  `ContentNotNewer { baseline: 8, candidate: 8 }`. The old pixels were not
  returned as success. (The test would retry if an unrelated external screen
  change produced a genuinely new frame; no retry was needed.)
- **Action failure.** `submit_failed` returned `Ok(ActionFeedback)` with
  `success = false`, `frame = None`, `action_id = 2999`, and
  `FeedbackError::ActionFailed`; no capture was attempted.

### 6.3 `p5t3_stability_and_region_feedback` — PASS

Mode `Region` with the window client region `724x497 @ (418, 385)`, stability
enabled: `stable_duration = 100 ms`, `max_wait = 1500 ms`, poll 5 ms,
`sample_step = 2`, tolerance 0.

A real click on the animation zone started a 12-tick (≈360 ms) color
animation. The feedback:

- returned only the 724x497 region at (418, 385), exact dimensions/origin;
- frame id 50 vs baseline 36;
- `latency_ms = 472.0` (completion → frame);
- `StabilityReport { stable: true, timed_out: false, stable_for = 106.33 ms,
  comparisons = 13 }`;
- total wall time (including input injection) 561.7 ms, i.e. the animation
  completed and the UI stayed unchanged for the required duration;
- `animation_frame == 0` after return;
- a sampled center pixel equals the settled drag-area background
  `(30, 70, 90)` (BGRA `90, 70, 30`), proving the final static UI — not an
  animation frame — was captured.

### 6.4 `p5t4_deferred_feedback_and_sequential_correlation` — PASS

Two sequential clicks, each reported immediately, deferred 500 ms, then
resolved:

| action_id | Baseline frame | Returned frame | latency_ms | wait_ms |
|---|---:|---:|---:|---:|
| 4001 | 36 | 51 | 470.83 | 0.00 |
| 4002 | 59 | 74 | 471.60 | 0.00 |

Both feedbacks were successful and `deferred = true`; the returned frames
were strictly newer than their own baselines and than the pre-action frames;
pixel comparison over the action region showed changes. `wait_duration_ms`
was 0 because a qualifying post-action frame was already available when the
agent asked — the intended mailbox/deferred behavior. Because the click's
fresh delivery preceded the deferred ticket's visible-content baseline
selection in some cases, the resolved record can be a repeated publish whose
inherited `content_sequence` proves the pixels were delivered after the
baseline; this is exactly the provenance the anti-old-frame rule requires.

---

## 7. Evidence files (`results/phase5/`)

| File | Content |
|---|---|
| `real_tests.log` | Official final-source 4/4 real-test output (PowerShell UTF-16 redirect) |
| `real_tests_utf8.log` | UTF-8 copy of the same log |
| `real_test_notes.log` | One-line PASS notes with key numbers |
| `REAL_TESTS_EXIT.txt` | Runner exit code (`0`) |
| `build.log` | Clean workspace build log (0 warnings) |
| `unit_tests.log` | Core/feedback/windows unit-test summaries |

---

## 8. Build warnings

Clean rebuild (`cargo clean -p` for all workspace crates) recorded in
`results/phase5/build.log`:

```text
WARNINGS=0
Finished `dev` profile ... in 3.15s
```

The Phase 5 real-test target compiled with `warning` count 0.

---

## 9. NOT VERIFIED / limitations

1. **Window-targeted feedback (`Window` mode) is not implemented.** Phase 5
   implemented Full and Region as tasked. `ActionCompleted.target_window_id`
   exists for the integration contract, but feedback always comes from the
   session's monitor/region capture. No claim of independent window feedback
   is made.
2. **DXGI feedback is NOT VERIFIED on this machine.** Real tests use WGC.
   Phase 4 documented that this machine's DXGI duplication stopped delivering
   frames in the idle/away-mode environment; the feedback layer is
   backend-agnostic (it consumes the mailbox), but DXGI-driven feedback was
   not exercised.
3. **Multi-monitor feedback is NOT VERIFIED.** Session 1 exposes one display.
   The baseline/feedback logic is coordinate-space explicit and unit-tested;
   real feedback on a second monitor was not possible here.
4. **Full input-executor failure path is not exercised.** This project does
   not implement the input executor (per the specification). `ActionFailed`
   handling is verified by submitting a real failure event through the public
   API; the test does not induce a genuine OS input failure.
5. **Stability detection is sampled.** `sample_step` skips pixels in both
   axes, so a change confined to skipped pixels can be missed. The tolerance
   and sampling step are configurable; defaults are a trade-off, not a
   guarantee.
6. **Cross-process timestamps.** A completion timestamp from a different
   process clock cannot be compared with this process's monotonic clock. Such
   events automatically use `BaselineBasis::ReceiptTime` (capture after
   request). External executors that need strict completion synchronization
   should submit the event in-process or supply a shared-clock protocol.
7. **`latency_ms` includes publish time, not only compositor delivery.** It is
   measured to the returned record's mailbox receive time. Repeated publishes
   after a fresh delivery can therefore make `latency_ms` larger than the time
   at which the content first became available (seen in p5t4's ~460–470 ms
   values after a 500 ms deferral). The value is honest about when the
   returned frame was published.
8. **Stability `max_wait` is measured from the start of stability detection**
   (after the first verified new frame), not from action completion. The
   overall feedback timeout remains the outer bound.
9. **No Smart mode.** AI/change-region-driven full-vs-region selection is
   explicitly out of Phase 5 scope.
10. **No Phase 6 work.** No CLI commands, diagnostics, release packaging, or
    dependency-license report were started.

---

## 10. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

# Unit + compile checks (no interactive desktop required)
cargo test -p screenshot-feedback --offline
cargo test -p screenshot-core --offline
cargo test -p screenshot-windows --offline --lib
cargo build --workspace --offline

# Register and run the real tests with the interactive logon token.
$id = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument `
  '-NoProfile -ExecutionPolicy Bypass -File "C:\Users\weiyi\Temp\rust-screenshot\run_phase5_real_tests.ps1"'
$principal = New-ScheduledTaskPrincipal -UserId $id -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "ScreenshotPhase5Tests" -Action $action `
  -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotPhase5Tests"
Get-Content results\phase5\REAL_TESTS_EXIT.txt    # expected: 0
Get-Content results\phase5\real_test_notes.log
```

The offline flag is required because of the machine's stale global git proxy;
all crates are in the local cargo cache.

---

## 11. Phase 6 status

**Not started.** No CLI/diagnostics/release work, no benchmark command, and no
packaging was added. Phase 5 is complete pending acceptance of this report.
