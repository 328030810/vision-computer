# Phase 6 Report — CLI, Diagnostics, Tests, and Release

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: **Phase 6 only — the final phase.**
- Verdict: **PASS for all Phase 6 done-when criteria.** The workspace tests
  pass (217 passed, 0 failed, 27 ignored real-desktop tests/doctest), the clean
  release build has **0 warnings**, and every CLI command was executed in a
  real interactive desktop session with exit code `0`: `info`, `monitors`,
  `windows`, `capture` (primary monitor, explicit monitor, virtual desktop,
  region, window full, window client, window-client region), `doctor`, and
  `benchmark` (CLI and standalone binary). The release package was assembled,
  hash-verified, ZIP-archived, and smoke-tested from the package directory.
  **The project's six phases are complete.**

---

## 1. Summary

Phase 6 makes the engine usable from the command line and shippable:

- **`screenshot-cli`** implements `info`, `monitors`, `windows`, `capture`,
  `benchmark`, and `doctor`. Every command supports human-readable output, and
  the diagnostic/capture/benchmark commands support JSON where applicable.
- **`capture`** supports primary monitor, explicit monitor id, composed
  virtual desktop, full window, client-area window, virtual-desktop region,
  monitor-local region, and client-area-relative region. Output is BMP
  (32-bit BI_RGB) or PNG (8-bit RGBA), `--output`/`--format`/`--backend`, with
  explicit provenance in the metadata.
- **`screenshot-benchmark`** is now a library plus binary. It benchmarks WGC,
  DXGI, and GDI through real persistent capture sessions and reports fps,
  capture-latency P50/P95/P99, frame-wait and buffer-copy time, CPU, memory,
  fresh frames, and dropped frames, in both JSON and a table.
- **`doctor`** checks OS, GPU, logon-token type, DPI awareness, display
  topology, and performs one real capture with every backend, with exit-code
  semantics and remediation hints.
- **Documentation** was completed: README, user guide, API reference,
  changelog, release checklist, dependency/license inventory.
- **Release**: clean `cargo build --release --workspace` with 0 warnings,
  release-mode tests, packaged executables, SHA-256 checksums, ZIP archive, and
  a package smoke test.

No mocks were added. Unit tests that use synthetic `PerformanceSnapshot`
values test report conversion/formatting only; every performance number and
capture result quoted below comes from the real interactive-desktop run.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Windows 11 Pro 26H2, build 10.0.26300 |
| Toolchain | rustc 1.100.1 / cargo 1.100.1, `stable-x86_64-pc-windows-msvc` |
| `windows` crate | 0.62.2 |
| CPU | AMD Ryzen 5 5600G (12 logical CPUs) |
| GPU | AMD Radeon(TM) Graphics (2 DXGI hardware adapters reported) |
| Display | `\\.\DISPLAY1`, 3840x2160 at (0,0), 288 DPI (300%), primary |
| Execution context | per-user scheduled task, `LogonType=Interactive`, `RunLevel=Limited` |
| Capture backend in real runs | WGC (`WindowsCapture::new_auto()`); DXGI and GDI tested separately |
| Release package | `dist\screenshot-engine-0.1.0-windows-x64\` |

The interactive token remains mandatory. All real Phase 6 commands ran under
the scheduled tasks `ScreenshotPhase6Tests` and
`ScreenshotPhase6PackageSmoke`.

---

## 3. Files created / modified

| Path | Purpose |
|---|---|
| `crates/screenshot-cli/Cargo.toml` | Dependencies on core, windows, benchmark |
| `crates/screenshot-cli/src/main.rs` | Entry point, dispatch, exit codes, error hints |
| `crates/screenshot-cli/src/args.rs` | Dependency-free argument parsing, target/format validation + 20 tests |
| `crates/screenshot-cli/src/commands.rs` | info/monitors/windows/capture/benchmark/doctor + tests |
| `crates/screenshot-cli/src/encode.rs` | BMP + PNG encoders, CRC-32/Adler-32, structural tests |
| `crates/screenshot-cli/src/json.rs` | JSON string escaping helpers + tests |
| `crates/screenshot-cli/src/output.rs` | Table/byte/scale formatting + tests |
| `crates/screenshot-cli/tests/cli_tests.rs` | Offline CLI contract tests (help/version/usage errors) |
| `crates/screenshot-benchmark/Cargo.toml` | Library + binary dependencies |
| `crates/screenshot-benchmark/src/lib.rs` | Public benchmark API and re-exports |
| `crates/screenshot-benchmark/src/runner.rs` | Real per-backend capture-session benchmark + conversion tests |
| `crates/screenshot-benchmark/src/report.rs` | Result model, JSON writer, table renderer + tests |
| `crates/screenshot-benchmark/src/environment.rs` | Registry OS version, DXGI GPUs, monitors + tests |
| `crates/screenshot-benchmark/src/sampler.rs` | Windows process CPU/working-set sampler |
| `crates/screenshot-benchmark/src/main.rs` | Standalone benchmark CLI |
| `README.md` | Rewritten for the complete 0.1.0 project |
| `docs/USER_GUIDE.md` | Full user guide, troubleshooting, limitations |
| `docs/API_REFERENCE.md` | API documentation for all five crates |
| `CHANGELOG.md` | 0.1.0 changelog |
| `RELEASE_CHECKLIST.md` | Release procedure and verification gates |
| `DEPENDENCIES.md` | Third-party dependency and license inventory |
| `run_phase6_real_tests.ps1` | Interactive-token CLI verification runner |
| `run_phase6_package_smoke.ps1` | Package hash check + doctor/capture/benchmark smoke test |
| `results/phase6/` | Logs, JSON reports, captures, image validation, build/test logs |
| `dist/` | Release package directory, checksums, ZIP |

Existing core/Windows/feedback crates were not modified in Phase 6. The
workspace `Cargo.lock` gained the benchmark crate's `windows` dependency
graph, which was already present in the local cache.

---

## 4. CLI implementation

### 4.1 Command surface

```
screenshot-cli info        [--json]
screenshot-cli monitors    [--json]
screenshot-cli windows     [--json] [--visible]
screenshot-cli capture     [--monitor ... | --window ...] [--region x,y,w,h]
                           [--window-mode full|client] [--allow-desktop-fallback]
                           [--output PATH] [--format bmp|png]
                           [--backend auto|wgc|dxgi|gdi] [--json]
screenshot-cli benchmark   [--duration SECS] [--backend all|wgc|dxgi|gdi]
                           [--fps N] [--frame-wait-ms N] [--json PATH|-]
screenshot-cli doctor      [--json]
```

Exit codes: `0` success/healthy, `1` runtime failure or unhealthy
doctor/benchmark, `2` usage error. `--help` is command-specific; `--version`
prints `screenshot-cli 0.1.0`.

### 4.2 Capture targeting

| Target | Implementation |
|---|---|
| none / `--monitor primary` | Resolve current primary, `capture_screen` |
| `--monitor all` | `capture_virtual_desktop` |
| `--monitor <id>` | `capture_screen(MonitorId)` |
| `--window <query>` | Window id/HWND/PID or title substring; full or client mode |
| `--region x,y,w,h` | `Rect::virtual_desktop`, physical pixels |
| `--monitor <id> --region ...` | `Rect::monitor`, monitor-local physical pixels |
| `--window <q> --region ...` | `Rect::window_client`, client-relative physical pixels |

Window queries never pick arbitrarily: zero matches is an error with
discovery hints, multiple matches list up to 10 candidates and fail.
`--allow-desktop-fallback` is accepted only for full window capture; if the
backend falls back, the CLI prints a warning and the frame metadata reports
`DesktopRegion`.

### 4.3 Output formats

- **BMP**: 32-bit BI_RGB, bottom-up, 72 DPI header, unpadded source rows.
- **PNG**: 8-bit RGBA, filter 0, valid zlib stream with stored deflate blocks,
  CRC-32 per chunk and Adler-32 per stream. A standard Windows GDI+ decoder
  successfully opened every PNG produced in the real run (see §9.3).
- Unsupported HDR frames are rejected explicitly rather than tone-mapped or
  silently written as garbage.
- Format resolution: explicit `--format` wins; otherwise `.bmp`/`.png`
  extension; otherwise PNG. Conflicting format/extension is a usage error.

### 4.4 Error guidance

Permission denial, unavailable backends, missing monitors/windows,
unsupported operations, device loss, and topology changes map to an error
message plus a remediation hint (interactive token, `doctor`, `monitors`,
`windows`, WGC for window capture, or retry).

---

## 5. Benchmark implementation

`screenshot-benchmark` is both a library (`run_benchmark`,
`run_backends`, `benchmark_backend`, report types, `to_json`,
`render_table`, `collect_environment`) and a binary with the same options as
the CLI command.

Per backend, the harness:

1. Collects environment metadata (registry Windows version/build,
   architecture, processor, logical CPUs, DXGI hardware adapters, monitors and
   DPI).
2. Starts a real `CaptureSession` targeting the primary monitor with the
   configured FPS and frame wait, plus a `WindowsProcessSampler`.
3. Runs for the requested duration, polling session state so a failed session
   is reported promptly.
4. Stops the session and converts the `PerformanceSnapshot` into
   milliseconds/MiB/percent fields.
5. Reports `completed`, `unavailable` (initialization failed), or `failed`
   (session failed or produced no frames). A failed backend keeps its native
   error text; no numbers are fabricated.

`dropped_frames` = mailbox overwrites + capture errors. The benchmark has no
consumer, so overwrites are expected and measure backpressure, not compositor
frame loss; `fresh_frames` identifies frames carrying new compositor content.

JSON uses `*_ms` for durations, `*_percent` for CPU, and MiB for memory. The
human table prints fps, P50/P95/P99 capture latency, P95 frame wait, P95
buffer copy, CPU, average/peak memory, frames, fresh frames, and dropped
frames, followed by any backend error.

---

## 6. Diagnostics (`doctor`)

Checks and statuses:

1. **Operating system** — registry version/build/architecture/CPU count.
2. **GPU** — DXGI hardware adapter enumeration.
3. **Logon token** — interactive groups vs network logon SID.
4. **DPI awareness** — enforces Per-Monitor-V2 and verifies the active context.
5. **Display topology** — monitors, virtual-desktop bounds, primary DPI/scale.
6. **WGC / DXGI / GDI** — initialize, enumerate, and perform a real
   `capture_screen`; validates buffer length against stride x height.

A backend that fails while another succeeds is downgraded to `WARN` (automatic
backend selection can still capture). If every backend fails, the failures stay
`FAIL`. Token/DPI/topology failures are `FAIL`. Exit code `0` means no `FAIL`
checks. JSON includes `healthy`, `failures`, `warnings`, `interactive_token`,
and every check with an optional hint.

Real result on this machine: all checks OK, 0 warnings, exit `0`.

---

## 7. Documentation

- `README.md` — quick start, workspace, requirements, commands, testing,
  platform note, verification status.
- `docs/USER_GUIDE.md` — install, launch with an interactive token, every
  command and flag, target/provenance rules, formats, JSON, benchmark
  interpretation, troubleshooting, known limitations.
- `docs/API_REFERENCE.md` — detailed API for `screenshot-core`,
  `screenshot-windows`, `screenshot-feedback`, `screenshot-benchmark`, and the
  CLI; threading/ownership and honesty rules.
- `CHANGELOG.md` — 0.1.0 feature list and limitations.
- `RELEASE_CHECKLIST.md` — release gates, packaging commands, rollback.
- `DEPENDENCIES.md` — 15 third-party crates with versions/licenses; project
  crates have no declared license yet.

---

## 8. Release package

| Item | Value |
|---|---|
| Directory | `dist\screenshot-engine-0.1.0-windows-x64\` (19 files) |
| Binaries | `screenshot-cli.exe` (724,480 B), `screenshot-benchmark.exe` (578,048 B) |
| Docs included | README, CHANGELOG, DEPENDENCIES, RELEASE_CHECKLIST, spec.md, PHASE_0…PHASE_6 reports, docs/{USER_GUIDE,API_REFERENCE,api,architecture}.md |
| Checksums | `SHA256SUMS.txt` inside package and `dist/SHA256SUMS.txt` |
| ZIP | `dist\screenshot-engine-0.1.0-windows-x64.zip` (675,450 B) |
| SHA-256 CLI | `2885c00e4fb39447827665f88d426087d64d27b45211b9838e94cd1332aa9a12` |
| SHA-256 benchmark | `16be1606ec735abce11008ff6888c9a0c38b210ed19533423d67a4c65f00874b` |

Package smoke test (interactive session, from the package directory):
`PACKAGE_HASHES_OK=True`, `PACKAGE_SMOKE_FAILURES=0`. `doctor` passed,
`info --json` passed, a 320x240 region capture produced a valid 307,528-byte
PNG, and the packaged standalone benchmark printed a real WGC table
(28.53 fps, P50 16.83 ms, 6/86 fresh frames, 158.4/186.0 MiB).

---

## 9. Done-when verification

### 9.1 `cargo test --workspace` — PASS

Both debug and release runs complete with exit code `0`. Logs:
`results/phase6/build/debug_tests.log`, `results/phase6/build/release_tests.log`.

```text
screenshot-benchmark lib:  15 passed
screenshot-benchmark bin:   0 passed
screenshot-cli bin:        35 passed
screenshot-cli integration: 7 passed
screenshot-core:           51 passed
screenshot-feedback:       59 passed
screenshot-windows lib:    47 passed
probe bins:                 0 passed
real-desktop suites:        0 passed; 7 + 6 + 4 + 9 ignored
doctests:                   3 passed; 1 ignored
------------------------------------------------
TOTAL: 217 passed; 0 failed; 27 ignored
```

Phase 6 added 60 passing tests: 15 benchmark (conversion/JSON/table/env),
35 CLI unit (parsing/encoding/formatting/capabilities/error hints), 7 CLI
integration (binary help/version/usage errors), and 3 doctests.

### 9.2 `cargo build --release` — PASS (0 warnings)

After `cargo clean` (3,258 files removed), a full offline release rebuild:

```text
Finished `release` profile [optimized] target(s) in 18.62s
WARNING_LINES=0
```

Log: `results/phase6/build/release_build.log`. Release-mode workspace tests
also passed (exit `0`).

### 9.3 CLI in a real desktop session — PASS (17/17 commands, exit 0)

Runner: `run_phase6_real_tests.ps1` executed as scheduled task
`ScreenshotPhase6Tests` (`LogonType=Interactive`), against the clean-built
release binaries. `results/phase6/PHASE6_EXIT.txt` =
`PHASE6_TEST_FAILURES=0`; `summary.txt` lists all 17 invocations with
`exit=0`:

```text
info-json, info, monitors-json, monitors, windows-json,
capture-primary-png, capture-monitor-bmp, capture-region,
capture-virtual-desktop, windows-with-target,
capture-window-full, capture-window-client, capture-window-region,
doctor-json, doctor, benchmark-cli, benchmark-standalone
```

**Environment** (from `info`):

```text
Windows 11 Pro 26H2 (build 26300), x86_64, 12 logical CPUs
GPU: AMD Radeon(TM) Graphics (2 adapters)
Logon token: interactive; network logon: no
DPI: initial unaware -> per-monitor-v2-aware (enforced)
Monitor: 0x500C80 \\.\DISPLAY1, 3840x2160 at (0,0), 288x288 DPI, 300%, primary
Virtual desktop: 0,0 3840x2160 across 1 monitor
Backends: wgc/dxgi/gdi all initialize; capabilities match the code matrix
```

**Captures** — all files were decoded by Windows GDI+ after the run; sampled
colors and known-pixel checks are in `results/phase6/image_validation.txt`.
The WinForms target window's client background (RGB 30,70,90) was found at the
center of the full, client, and client-region captures, proving real window
content.

| Capture | Backend | Size | Provenance | File bytes | Capture | Encode |
|---|---|---|---:|---:|---:|---:|
| primary monitor → PNG | wgc | 3840x2160 | MonitorOutput | 33,182,358 | 118.10 ms | 163.83 ms |
| explicit monitor → BMP | wgc | 3840x2160 | MonitorOutput | 33,177,654 | 102.39 ms | 6.39 ms |
| virtual-desktop region 0,0,640,480 → PNG | wgc | 640x480 | MonitorOutput | 1,229,438 | 116.93 ms | 6.27 ms |
| virtual desktop (all monitors) → PNG | wgc | 3840x2160 | VirtualDesktopComposite | 33,182,358 | 107.61 ms | 161.73 ms |
| window full frame → PNG | wgc | 1878x1419 | WindowSurface | 10,661,825 | 92.57 ms | 52.36 ms |
| window client area → PNG | wgc | 1872x1323 | WindowSurface | 9,908,770 | 80.25 ms | 48.01 ms |
| window client region 20,20 200x150 → PNG | wgc | 200x150 | WindowSurface | 120,223 | 99.46 ms | 0.72 ms |

All dimensions, strides (`width*4`), origins, monitor ids, and pixel format
(BGRA8) in the JSON metadata matched the files. For the window:
full origin (981,288), client origin (984,381), region origin (1004,401) =
client origin + (20,20). The BMP/PNG files are valid for a standard decoder;
sampled colors were 128/130/74/130/23/3/2 across the seven images,
respectively, so none is a blank buffer.

**Doctor** (`results/phase6/doctor.log`): all eight checks `OK`, 0 warnings,
exit `0`, including a real 3840x2160 BGRA8 capture with each backend:

| Backend | Doctor capture | Capabilities |
|---|---:|---|
| wgc | 92.36 ms | monitors, screen, virtual desktop, region[desktop,monitor,client], window list, window[full,client], hwnd |
| dxgi | 113.30 ms | monitors, screen, virtual desktop, region[desktop,monitor], window list |
| gdi | 86.79 ms | monitors, screen, virtual desktop, region[desktop,monitor], window list |

**Benchmark** (`benchmark-cli.log`, `benchmark-cli.json`; 5 s per backend,
target 30 fps, 3840x2160 @ 300%):

| Backend | Status | FPS | P50 ms | P95 ms | P99 ms | Wait P95 | Copy P95 | CPU % | Mem avg/peak MiB | Frames | Fresh |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| wgc | completed | 29.01 | 16.35 | 23.73 | 27.18 | 19.30 | 9.28 | 6.0 | 168.9 / 185.5 | 146 | 10 |
| dxgi | completed | 28.98 | 15.28 | 22.45 | 31.90 | 18.46 | 10.63 | 21.5 | 259.6 / 281.8 | 146 | 10 |
| gdi | completed | 14.97 | 65.86 | 69.75 | 81.68 | 0.00 | 69.75 | 42.9 | 263.8 / 276.5 | 75 | 75 |

DXGI completed a real 5-second capture run in this session. GDI is limited to
~15 fps at 4K; its `fresh_frames` equals captures because BitBlt has no
compositor delivery wait. `dropped_frames` is high because the benchmark does
not consume the mailbox and it holds only 3 frames (143/143/72); this is
documented as backpressure, not compositor frame loss.

### 9.4 Report — this file

### 9.5 Project complete

Phases 0–6 are all implemented and verified. The engine now includes the
core data model, WGC/DXGI/GDI backends, multi-monitor/DPI semantics, resident
capture with bounded memory, strict ActionFeedback, CLI/diagnostics/benchmarks,
documentation, and a release package.

---

## 10. Evidence files (`results/phase6/`)

| File | Content |
|---|---|
| `summary.txt` | 17/17 command exit codes |
| `PHASE6_EXIT.txt` | `PHASE6_TEST_FAILURES=0` |
| `info.log`, `info-json.log` | Environment/backend/capability output |
| `monitors.log`, `monitors-json.log` | Monitor table and JSON |
| `windows-json.log`, `windows-with-target.log` | Window list, including the test window |
| `capture-*.log` | Capture metadata JSON for all seven targets |
| `capture-*.png`, `capture-monitor.bmp` | Real captured images |
| `doctor.log`, `doctor-json.log` | Diagnostics, all OK |
| `benchmark-cli.log`, `benchmark-cli.json` | CLI benchmark table/JSON |
| `benchmark-standalone.log`, `benchmark-standalone.json` | Standalone JSON run |
| `image_validation.txt` | GDI+ decode + sampled colors + known-pixel checks |
| `build/release_build.log` | Clean release build, 0 warnings |
| `build/release_tests.log`, `build/debug_tests.log` | Full test logs |
| `package/` | Package hash check, doctor/info/capture/benchmark smoke evidence |
| `artifacts.txt` | File sizes |

Release artifacts: `dist/screenshot-engine-0.1.0-windows-x64/`,
`dist/screenshot-engine-0.1.0-windows-x64.zip`, `dist/SHA256SUMS.txt`.

---

## 11. NOT VERIFIED / limitations

1. **Multi-monitor real capture is NOT VERIFIED.** The interactive session
   exposes one 3840x2160 display. Virtual-desktop composition, multi-monitor
   bounds, and per-monitor DPI are unit-tested (Phases 1–3), but no second
   physical display was available for a real Phase 6 capture.
2. **DXGI long-duration stability is NOT VERIFIED.** DXGI completed the
   5-second benchmark and the doctor capture; Phase 4 observed duplication
   stopping in an idle/away-mode session. The backend reports its native error
   rather than substituting another path. Sustained Phase 6 DXGI capture
   beyond 5 s was not run.
3. **DXGI/GDI window capture remains unsupported by design** and returns
   `NotSupported`. Only WGC provides window semantics.
4. **Window-targeted ActionFeedback (`Window` mode) is not implemented.**
   Full and Region feedback use the session's monitor/region capture.
5. **`Smart` feedback mode is not implemented** (out of scope since Phase 5).
6. **HDR encoding is not supported.** Backends convert HDR composition frames
   to BGRA8; the CLI rejects any `R16G16B16A16Float` frame for BMP/PNG output.
7. **PNG output is uncompressed** (stored deflate). Files are valid but large
   (33 MB for a 4K frame). No third-party codec is used.
8. **Binaries are unsigned and have no installer.** The release is a portable
   directory/ZIP. SmartScreen or organizational signing policy may warn.
9. **The package was tested only on this Windows 11 26H2 machine.** Other
   Windows builds, DPI scales, and display topologies were not exercised in
   Phase 6 (DPI/scale logic was unit-tested in Phase 3).
10. **Window capture was verified with a WinForms test window.** Other window
    classes, protected content, and minimized-window failures were covered in
    Phases 2/5 but not re-exercised in Phase 6.
11. **The 30-minute continuous-run requirement was verified in Phase 4**, not
    repeated in Phase 6; Phase 6 benchmark runs are 5 s per backend.
12. **`screenshot-cli` and `screenshot-benchmark` have no library API.**
    Integration is through `screenshot-core`, `screenshot-windows`, and
    `screenshot-feedback`; the binaries are presentation layers.

---

## 12. Reproduction

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
cd C:\Users\weiyi\Temp\rust-screenshot

# Offline tests/build.
cargo test --workspace --offline
cargo test --workspace --release --offline
cargo build --release --workspace --offline

# Real-desktop CLI verification (interactive logon token).
$id = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument `
  '-NoProfile -ExecutionPolicy Bypass -File "C:\Users\weiyi\Temp\rust-screenshot\run_phase6_real_tests.ps1"'
$principal = New-ScheduledTaskPrincipal -UserId $id -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "ScreenshotPhase6Tests" -Action $action -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotPhase6Tests"
Get-Content results\phase6\PHASE6_EXIT.txt     # PHASE6_TEST_FAILURES=0

# Package smoke test (same interactive task pattern).
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument `
  '-NoProfile -ExecutionPolicy Bypass -File "C:\Users\weiyi\Temp\rust-screenshot\run_phase6_package_smoke.ps1"'
Register-ScheduledTask -TaskName "ScreenshotPhase6PackageSmoke" -Action $action -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotPhase6PackageSmoke"
Get-Content results\phase6\package\PACKAGE_EXIT.txt   # PACKAGE_SMOKE_FAILURES=0
```

The offline flag is used because of the machine's stale global git proxy; all
crates are in the local Cargo cache.

---

## 13. Final verdict

All Phase 6 done-when criteria are met:

1. ✅ `cargo test --workspace` passes: 217 passed, 0 failed, 27 ignored.
2. ✅ `cargo build --release` succeeds with 0 warnings (clean build).
3. ✅ `info`, `monitors`, `windows`, `capture`, `benchmark`, and `doctor` all
   returned correct results in a real interactive desktop session (17/17 exit
   0; real images, real backend captures, real benchmark numbers).
4. ✅ This report records files, results, and artifacts.
5. ✅ All six phases are complete; the release package is ready to ship.
