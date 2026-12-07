# Changelog

All notable changes to the Rust Screenshot Engine are recorded here.
This project uses [Semantic Versioning](https://semver.org/).

## [0.1.0] — 2026-12-06

First complete release. Windows 10/11 x64.

### Added

#### Core (`screenshot-core`)

- `Frame`, `FrameParams`, owned `FrameBuffer`, BGRA8/RGBA8/BGR8/RGB8/HDR
  formats, explicit stride validation and padding-free row access.
- `Rect` with explicit `CoordinateSpace` (`VirtualDesktop`, `Monitor`,
  `WindowClient`) in physical pixels; `MonitorInfo`, `MonitorId`,
  `virtual_desktop_bounds`.
- `WindowInfo`, `WindowId`, `WindowHandle`, `WindowCaptureMode`
  (`FullWindow`, `ClientArea`), `WindowCaptureOptions` (desktop fallback is
  opt-in and reported in provenance).
- Unified `Error` model and `CaptureBackend` contract with truthful
  `BackendCapabilities`.
- `LiveCaptureBackend` with per-call `CaptureTelemetry` (frame wait, buffer
  copy, fresh/repeated provenance, native-session creation).

#### Windows backends (`screenshot-windows`)

- WGC monitor, virtual-desktop, window (full/client), and region capture.
- DXGI Desktop Duplication monitor and region capture.
- GDI BitBlt compatibility capture.
- Top-level window enumeration and lookup by HWND, PID, exact title, and fuzzy
  title; ambiguous matches return candidates instead of an arbitrary choice.
- Physical-pixel DPI enforcement (Per-Monitor-V2) and physical/logical
  conversion helpers.
- Display topology snapshots, stale-frame rejection after topology changes,
  and clear lifecycle errors for minimized/closed/invalid windows.
- Advisory interactive-token and network-logon checks.

#### Resident capture and feedback (`screenshot-feedback`)

- `CaptureSession` on a dedicated thread with persistent native sessions,
  configurable frame wait and target FPS, error backoff, and topology recovery.
- Hard-bounded `LatestFrameMailbox` (3 frames by default) with content
  provenance (`content_sequence`).
- `PerformanceTracker` with lifetime counters and median/P95/P99 over a
  bounded recent window; optional process CPU/memory sampling.
- `ActionCompleted` / `ActionFailed` events with unique `action_id`.
- `ActionFeedbackSession` with completion-time baselines, strict new-frame
  validation, explicit timeout, Full and Region modes, optional stability
  detection, and deferred mailbox mode.
- Old-frame rejection: publish sequence, backend frame id, and compositor
  content order must all advance; stale republished pixels are never returned
  as success.

#### CLI (`screenshot-cli`)

- `info` — OS, token type, DPI awareness, monitors, GPU, virtual desktop,
  backend initialization, and capability matrix; optional JSON.
- `monitors` — monitor ids, names, origins, physical sizes, DPI, and scale;
  optional JSON.
- `windows` — top-level window ids, HWND, PID, title, bounds, client bounds,
  visibility, minimization, monitor; optional JSON, `--visible` filter.
- `capture` — primary monitor, explicit monitor, virtual desktop, window
  (full/client), window-client region, monitor-local region, and
  virtual-desktop region; `--output`, `--format bmp|png`, `--backend`,
  `--allow-desktop-fallback`, `--json` metadata.
- Built-in BMP (32-bit BI_RGB, bottom-up) and PNG (8-bit RGBA, stored deflate)
  encoders with no third-party codec dependencies.
- `benchmark` — runs WGC/DXGI/GDI and prints fps, P50/P95/P99 latency, frame
  wait, buffer copy, CPU, and memory; optional JSON report.
- `doctor` — checks OS, logon token, DPI, display topology, and performs a real
  capture with every backend; clear remediation hints; JSON output.
- Clear error hints for permission denial, unavailable backends, missing
  monitors/windows, unsupported operations, and topology changes.

#### Benchmark (`screenshot-benchmark`)

- Library and binary share one measurement path.
- Per-backend real capture benchmark with fps, capture-latency and frame-wait
  percentiles, buffer-copy time, process CPU, working-set memory, fresh frames,
  and dropped frames.
- Environment capture: Windows version/build from the registry, architecture,
  processor, logical CPU count, DXGI hardware adapters, and monitor geometry.
- Machine-readable JSON and a human-readable table.
- Backends that cannot initialize or capture are reported as
  unavailable/failed with their native error; no fake success.

### Documentation

- User guide, API reference, architecture and backend API documents, release
  checklist, dependency license list, phase reports, and reproducible test
  runners.

### Known limitations

- Window-targeted ActionFeedback (`Window` mode) is not implemented; feedback
  uses the session's monitor/region capture.
- Multi-monitor real capture is NOT VERIFIED on this machine (one display in
  the test session).
- DXGI sustained capture was NOT VERIFIED in the idle/away-mode environment;
  the backend reports its native error rather than substituting another path.
- PNG output uses uncompressed deflate (stored blocks): valid but larger files.
- `Smart` feedback mode is not implemented.
