# User Guide

Rust Screenshot Engine 0.1.0 — Windows 10/11 x64.

This guide covers installation, the `screenshot-cli` commands, capture
semantics, diagnostics, benchmarking, and troubleshooting. For Rust APIs see
[API_REFERENCE.md](API_REFERENCE.md); for backend internals see
[api.md](api.md) and [architecture.md](architecture.md).

---

## 1. Requirements

- Windows 10 or Windows 11, x64.
- An **interactive logon token**. This is the key runtime requirement:
  WGC, DXGI Desktop Duplication, and GDI all return `E_ACCESSDENIED` when the
  process holds a network/NTLM logon token, even with a Session 1 id.
- The engine sets Per-Monitor-V2 DPI awareness. A host process that already
  created windows with a different DPI awareness cannot use the engine in that
  process; the CLI sets it at startup.
- No GPU vendor SDK, OpenCV, CUDA, or external codec is required.

### Launching with an interactive token

Run the CLI from the console user's desktop, or launch it through a per-user
scheduled task with an interactive logon type:

```powershell
$id = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument `
  '-NoProfile -ExecutionPolicy Bypass -Command "C:\path\screenshot-cli.exe doctor"'
$principal = New-ScheduledTaskPrincipal -UserId $id -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "ScreenshotDiag" -Action $action -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotDiag"
```

`run_phase6_real_tests.ps1` in the repository root is a complete example.

---

## 2. Installation

Build the release binaries:

```powershell
cargo build --release --workspace
```

They are written to `target\release\`:

| Binary | Purpose |
|---|---|
| `screenshot-cli.exe` | Diagnostics, capture, benchmark commands |
| `screenshot-benchmark.exe` | Standalone benchmark harness |

The release package directory `dist\screenshot-engine-0.1.0-windows-x64\`
contains both executables and the documentation. No installer or registry
changes are needed. Add the directory to `PATH` if desired.

---

## 3. Command overview

```
screenshot-cli info        OS, DPI, monitors, backends, capabilities
screenshot-cli monitors    monitor list
screenshot-cli windows     top-level window list
screenshot-cli capture     capture to BMP or PNG
screenshot-cli benchmark   measure fps, latency, CPU, memory
screenshot-cli doctor      environment checks + one capture per backend
```

Global flags: `--help` / `-h`, `--version` / `-V`. Every command prints help
with `screenshot-cli <command> --help`.

Exit codes:

| Code | Meaning |
|---:|---|
| `0` | Command completed successfully |
| `1` | Runtime failure, or `doctor`/`benchmark` found an unhealthy result |
| `2` | Usage error (unknown flag, invalid value, conflicting targets) |

### 3.1 `info`

Shows:

- Windows version/build, architecture, processor, logical CPUs, DXGI GPUs
- interactive-token status and network-logon detection
- DPI awareness before/after enforcement
- monitor geometry and virtual-desktop bounds
- each backend's initialization status and real capabilities

```powershell
screenshot-cli info
screenshot-cli info --json
```

An `available` backend in `info` means **initialization succeeded**. It does
not prove a capture works; `doctor` performs a real capture per backend.

### 3.2 `monitors`

Lists monitor id (decimal and hex), device name, primary flag, virtual-desktop
origin, physical size, DPI, and scale.

```powershell
screenshot-cli monitors
screenshot-cli monitors --json
```

All geometry is **physical pixels**. Ids are `HMONITOR` bit patterns and are
stable while the display topology is unchanged.

### 3.3 `windows`

Lists top-level windows with id/HWND, PID, title, full bounds, client bounds,
visibility, minimized state, and monitor.

```powershell
screenshot-cli windows
screenshot-cli windows --visible
screenshot-cli windows --json
```

Use a window's id (hex) with `capture --window <id>`. Titles are matched as a
case-insensitive substring. A numeric query matches a window id, HWND, or PID.
If more than one window matches, the command prints the candidates and fails;
the engine never picks one arbitrarily.

### 3.4 `capture`

```powershell
screenshot-cli capture [TARGET] [OUTPUT OPTIONS]
```

Targets (choose at most one of `--monitor` / `--window`):

| Flags | Captured area | Coordinate space |
|---|---|---|
| *(none)* | Primary monitor | — |
| `--monitor primary` | Primary monitor | — |
| `--monitor all` | All monitors composed | virtual desktop |
| `--monitor <ID>` | One monitor by decimal or `0x` id | — |
| `--window <QUERY>` | Full window (default) | window |
| `--window <QUERY> --window-mode client` | Client area | window client |
| `--region x,y,w,h` | Virtual-desktop region | virtual desktop, physical px |
| `--monitor <ID> --region x,y,w,h` | Monitor-local region | monitor, physical px |
| `--window <QUERY> --region x,y,w,h` | Client-area-relative region | window client, physical px |

Output options:

| Flag | Meaning |
|---|---|
| `--output <PATH>` | Output file. Default `capture.<format>` |
| `--format bmp\|png` | Encoding. Inferred from a `.bmp`/`.png` extension, otherwise PNG |
| `--backend auto\|wgc\|dxgi\|gdi` | Backend selection. Default `auto` = WGC → DXGI → GDI |
| `--allow-desktop-fallback` | Window capture only: permit an explicit desktop-crop fallback |
| `--json` | Print frame/file metadata as JSON to stdout |

`--format` and a conflicting output extension are rejected rather than
silently renamed. If `--output` has no extension, the format's extension is
appended.

Examples:

```powershell
screenshot-cli capture
screenshot-cli capture --monitor primary --output screen.png
screenshot-cli capture --monitor all --output desktop.png
screenshot-cli capture --region 0,0,1920,1080 --output region.bmp
screenshot-cli capture --window "Untitled - Notepad" --output notepad.png
screenshot-cli capture --window Notepad --window-mode client --output client.png
screenshot-cli capture --window Notepad --region 10,10,400,300 --output part.png
screenshot-cli capture --backend gdi --output gdi.png
```

The human output reports dimensions, pixel format, stride, backend, target,
capture time, frame id, origin, provenance, encoding time, and the written
path. `--json` replaces that with a machine-readable object.

#### Provenance

Every frame carries a `capture_source`:

- `MonitorOutput` — direct monitor capture
- `VirtualDesktopComposite` — composed from independent monitor captures
- `WindowSurface` — independent window surface
- `DesktopRegion` — pixels cropped from the desktop

A desktop crop is never presented as an independent window capture. If
`--allow-desktop-fallback` is used and the backend falls back, the CLI prints a
warning and the frame reports `DesktopRegion`.

#### Encoding

- **BMP**: uncompressed 32-bit BI_RGB, bottom-up rows.
- **PNG**: 8-bit RGBA with valid CRCs and a zlib stream using stored
  (uncompressed) deflate blocks. It is a standards-compliant PNG but larger
  than a compressed encoder would produce. This avoids third-party codec
  dependencies.

HDR (`R16G16B16A16Float`) frames cannot be written as BMP/PNG; the CLI reports
an explicit error. Windows capture paths currently deliver BGRA8.

### 3.5 `benchmark`

Runs real persistent capture sessions for WGC, DXGI, and GDI and reports:

- fps over the measurement window
- capture-call latency: average, P50, P95, P99, min, max
- compositor frame-wait and buffer-copy time
- process CPU percentage
- process working-set memory average and peak
- frames captured, fresh frames, dropped frames (mailbox overwrites + errors)
- per-backend error text when a backend is unavailable or fails

```powershell
screenshot-cli benchmark --duration 5
screenshot-cli benchmark --duration 10 --backend wgc --fps 60
screenshot-cli benchmark --duration 30 --json benchmark.json
```

`--json <PATH>` writes the report; `--json -` prints it to stdout.

The standalone binary offers the same measurements:

```powershell
screenshot-benchmark --duration 5 --backend all --json benchmark.json
screenshot-benchmark --duration 5 --no-table --json - 
```

A backend that cannot initialize is reported as `unavailable`; one that
initializes but fails or produces no frames is `failed`. Statistics are never
invented. The process exits `0` when at least one backend completed.

The report also records the environment (Windows version, CPU, GPU, monitors,
DPI) so measurements can be compared.

### 3.6 `doctor`

Checks, in order:

1. Operating system and architecture
2. GPU adapter enumeration (DXGI)
3. Interactive vs network logon token
4. DPI awareness enforcement (Per-Monitor-V2)
5. Display topology and primary monitor
6. A **real capture** with WGC, DXGI, and GDI

```powershell
screenshot-cli doctor
screenshot-cli doctor --json
```

Exit code `0` means no check failed. A backend that fails while another works
is downgraded to `WARN`, because automatic backend selection can still capture;
all-backend failure remains `FAIL`. Token, DPI, and topology failures are
`FAIL`. Each failure includes a hint.

JSON output:

```json
{
  "healthy": true,
  "failures": 0,
  "warnings": 1,
  "interactive_token": true,
  "checks": [
    { "name": "Backend wgc", "status": "ok", "detail": "...", "hint": null }
  ]
}
```

---

## 4. JSON output

`info`, `monitors`, `windows`, `capture`, `doctor`, and `benchmark` can emit
JSON. Schema highlights:

- All geometry is physical pixels; `origin_x`/`origin_y` are virtual-desktop
  coordinates and may be negative.
- `scale` is `dpi / 96` (3.0 at 300%).
- `capture` reports `capture_source` as a stable identifier
  (`MonitorOutput`, `DesktopRegion`, `WindowSurface`,
  `VirtualDesktopComposite`).
- `benchmark` reports latency metrics in milliseconds and memory in MiB.

JSON is written with standard escaping. The CLI does not parse JSON.

---

## 5. Troubleshooting

### `permission denied ... E_ACCESSDENIED`

The process does not hold an interactive logon token. Launch from the
interactive desktop or through a scheduled task with `LogonType=Interactive`.
`doctor` confirms the token type. A network logon token cannot capture, even in
Session 1.

### `backend 'windows' is unavailable: no capture backend initialized`

All three backends failed initialization. The detail lists each native error.
The usual cause is the token problem above. On Windows Server or a locked
session, verify that a real desktop session exists.

### `DPI awareness ... per-monitor-v2`

The process cannot change DPI awareness after creating a window. Start the host
with a PerMonitorV2 manifest, or call
`screenshot_windows::dpi::ensure_per_monitor_v2()` before creating windows. The
CLI does this at startup.

### `monitor not found`

The monitor was disconnected or the id is stale. Run
`screenshot-cli monitors` and retry with a current id. `--monitor primary`
resolves the current primary each run.

### `window not found` / `matched N windows`

The window may have closed, minimized, or become uncapturable. Run
`screenshot-cli windows --visible` and pass the exact window id. Multiple
matches are an error by design; choose one id.

### Window capture is unsupported

Only WGC captures windows. `--backend dxgi` and `--backend gdi` return an
explicit `not supported` error; they never silently crop the desktop. Use
`--backend auto` or `--backend wgc`.

### DXGI is unavailable or produces no frames

DXGI Desktop Duplication may stop delivering frames in an idle/away-mode or
remote session. The backend reports its native error; it does not substitute
another backend. WGC is the primary backend and is the recommended default.

### PNG files are very large

The CLI's PNG encoder uses uncompressed deflate stored blocks. This is a valid
PNG, but a 4K frame is tens of megabytes. Use BMP for smaller/faster output, or
compress the PNG afterwards with another tool.

### Benchmark numbers look low

Capture rate is bounded by `--fps`, the compositor frame wait, and the cost of
the backend. GDI at 4K is slow. DXGI/WGC on a static desktop republish the last
delivered pixels; `fresh_frames` shows how many frames carried new compositor
content. Report the environment block with the numbers; do not compare across
machines without it.

---

## 6. Known limitations / NOT VERIFIED

1. **Multi-monitor real capture is NOT VERIFIED on this machine.** The test
   session exposes one display. Virtual-desktop composition, multi-monitor
   geometry, and per-monitor DPI are unit-tested; real second-display capture
   was not possible here.
2. **DXGI sustained capture is NOT VERIFIED in this environment.** The Phase 4
   investigation found DXGI duplication stopped delivering frames in the
   idle/away-mode session. DXGI is implemented and reports honest errors.
3. **Window-targeted ActionFeedback (`Window` mode) is not implemented.**
   Feedback captures the session's monitor/region. `target_window_id` is part
   of the event contract only.
4. **`Smart` feedback mode is not implemented.** Full and Region are.
5. **No OCR, AI, automation executor, or business logic.** The engine provides
   capture and feedback; an external executor injects input.
6. **BMP/PNG encoders are basic.** PNG is uncompressed; HDR frames are
   rejected rather than tone-mapped.
7. **Occluded window capture depends on the window.** WGC behavior was tested
   in Phases 2 and 5; protected content and some special windows may still
   fail, with an explicit error.
8. **Full input-executor failure paths** are outside this project. ActionFailed
   handling is verified through the public API.

All unverified items are marked NOT VERIFIED rather than claimed as working.
See `PHASE_6_REPORT.md` for the full list.
