# Rust Screenshot Engine

A Windows screenshot engine with real WGC, DXGI Desktop Duplication, and GDI
backends, a bounded resident-capture layer, action-completion screenshot
feedback for automation agents, a diagnostic CLI, and a benchmark harness.

**Current status: Phase 6 complete — version 0.1.0.** All six phases are
implemented and the release workspace builds with 0 warnings. Real-desktop
verification was performed with the console user's interactive logon token;
see `PHASE_0_REPORT.md` through `PHASE_6_REPORT.md` and `results/phase6/`.

## Features

- **WGC** — Windows Graphics Capture: monitors, virtual desktop, window
  (full frame and client area), and window-client regions. Primary backend.
- **DXGI Desktop Duplication** — monitor and desktop-region capture fallback.
  No independent window capture.
- **GDI BitBlt** — last-resort compatibility capture of the visible desktop.
- Raw owned BGRA8 frames with explicit stride, physical-pixel coordinates,
  monotonic timestamps, frame ids, and capture provenance. PNG/JPEG are not in
  the capture hot path.
- Persistent capture sessions, a hard-bounded latest-frame mailbox, frame
  reuse, performance tracking, and display-topology recovery.
- Action-completion feedback with a strict new-frame rule: a returned frame
  must be newer in publish order, backend frame id, **and compositor content
  order**. Stale pixels republished with new frame ids are rejected.
- Full, Region, and deferred mailbox feedback modes; optional stability
  detection; explicit timeouts and action-failure results.
- `screenshot-cli`: `info`, `monitors`, `windows`, `capture`, `benchmark`,
  `doctor`, with human-readable and JSON output.
- `screenshot-benchmark`: real per-backend fps, latency P50/P95/P99, frame
  wait, buffer-copy time, CPU, and memory, as a table and JSON.

## Workspace

| Crate | Phases | Contents |
|---|---|---|
| `screenshot-core` | 1, 4 | Platform-independent frame, geometry, monitor, window, error, backend, and live-capture contracts. No Windows dependency. |
| `screenshot-windows` | 2–4 | WGC, DXGI, GDI, monitor/DPI enumeration, window enumeration/geometry, backend selection. |
| `screenshot-feedback` | 4–5 | Persistent capture session, bounded mailbox, metrics, ActionFeedback synchronizer, stability detection. |
| `screenshot-cli` | 6 | Diagnostic and capture CLI; BMP/PNG writers. |
| `screenshot-benchmark` | 6 | Benchmark library and binary; environment collection and JSON/table reports. |

## Requirements

- Windows 10/11 x64
- Rust 1.100.1 (tested), stable MSVC toolchain
- In practice: an **interactive logon token** for real capture (see below)

## Quick start

```powershell
cargo build --release --workspace

# Diagnose the environment and test one real capture per backend.
target\release\screenshot-cli.exe doctor

# Show OS, monitors, DPI, backends, and capabilities.
target\release\screenshot-cli.exe info

# Capture the primary monitor.
target\release\screenshot-cli.exe capture --output screen.png

# Capture a region of the virtual desktop, or a window.
target\release\screenshot-cli.exe capture --region 0,0,800,600 --output region.bmp
target\release\screenshot-cli.exe capture --window Notepad --output notepad.png

# Benchmark WGC, DXGI, and GDI for 5 seconds each.
target\release\screenshot-cli.exe benchmark --duration 5 --json benchmark.json
```

Run `screenshot-cli <command> --help` for every option. The full command
reference is in [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Installation

Release binaries are produced in `target\release\`:

- `screenshot-cli.exe`
- `screenshot-benchmark.exe`

Copy those two executables anywhere and run them. The release package created
for this project is under `dist\screenshot-engine-0.1.0-windows-x64\`. No
installer, service, or registry changes are used.

## Testing

```powershell
cargo test --workspace --offline
cargo build --release --workspace --offline
```

Real-desktop tests are `#[ignore]` by default because they require the console
user's interactive token. They are launched by scheduled tasks:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase6_real_tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase5_real_tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase4_real_tests.ps1
```

## Documentation

- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — installation, commands, capture
  targets, formats, diagnostics, troubleshooting, limitations
- [docs/API_REFERENCE.md](docs/API_REFERENCE.md) — Rust API for all crates
- [docs/api.md](docs/api.md) — Windows backend semantics and limitations
- [docs/architecture.md](docs/architecture.md) — core design and coordinate
  conventions
- [CHANGELOG.md](CHANGELOG.md) — version 0.1.0
- [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md) — release procedure and
  verification record
- [DEPENDENCIES.md](DEPENDENCIES.md) — dependency licenses
- `PHASE_0_REPORT.md` … `PHASE_6_REPORT.md` — phase verification records
- [spec.md](spec.md) — full project specification

## Platform note

Windows screen capture requires the console user's **interactive logon token**.
A process launched with the agent's network/NTLM logon token receives
`E_ACCESSDENIED` from WGC, DXGI, and GDI even when it has a Session 1 id. The
proven launcher is a per-user scheduled task with `LogonType=Interactive`; see
`PHASE_0_REPORT.md` §5 and [docs/USER_GUIDE.md](docs/USER_GUIDE.md#troubleshooting).

## Verification status

Items that could not be exercised on this machine are marked NOT VERIFIED in
`PHASE_6_REPORT.md` and [docs/USER_GUIDE.md](docs/USER_GUIDE.md#known-limitations).
They include multi-monitor real capture (this session exposes one display),
sustained DXGI capture in an idle/away-mode session, and `Smart` feedback mode
(not implemented). The phase reports are included in the release package; the
full verification logs and captured samples are in the source tree under
`results/phase6/`.
