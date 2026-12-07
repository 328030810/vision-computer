# Phase 0 Report — Windows Screenshot Backend Validation

- Date: 2026-12-06 (local, UTC+8)
- Project: `C:\Users\weiyi\Temp\rust-screenshot\`
- Scope: Phase 0 only. No workspace, no Phase 1 modules were created.
- Machine: ASUS desktop, AMD Ryzen 5 5600G, 31.3 GiB RAM, Windows build 10.0.26300.9974 (DisplayVersion 26H2).
- Verdict: **PASS** — all three backends (WGC, DXGI Desktop Duplication, GDI BitBlt) capture the real Session 1 desktop **when the process holds an interactive logon token**. The ACCESS_DENIED failures of "new processes" are caused by the agent's **network (NTLM) logon token**, not by the session, the desktop, the display, or DXGI itself.

---

## 1. Bottom line

**Root cause of DXGI/BitBlt/WGC "Access Denied" for new processes:** the agent shell runs in Session 0 under a **network logon token** (`NT AUTHORITY\NETWORK` S-1-5-2 + `NT AUTHORITY\NTLM Authentication` S-1-5-64-10). Process injection into Session 1 (PsExec `-i 1`) changes the session ID but keeps that token. Windows screen-capture APIs require access to the interactive desktop and return `E_ACCESSDENIED` (`0x80070005`, Win32 5) for a network logon token. A process launched with the logged-on user's **interactive token** (`NT AUTHORITY\INTERACTIVE` S-1-5-4 + `CONSOLE LOGON` S-1-2-1) captures successfully; a SYSTEM token in Session 1 also succeeds.

DesktopDriver Lite works because it runs with the interactive console logon token, and its bounds (3840x2160, PerMonitorV2) match the DXGI output. Its `/screens` endpoint confirms 3840x2160, and our interactive-token DXGI probe succeeds in exactly that context.

**Recommendation:** WGC as the Phase 1/2 primary backend (also the only viable window-capture backend), DXGI as the high-rate desktop fallback (with first-frame discard and HDR/FP16 handling), GDI as last-resort compatibility. The capture worker must be launched with an interactive user token in the console session — proven via a per-user scheduled task with `LogonType=Interactive`.

---

## 2. Environment

| Item | Value |
|---|---|
| OS | Microsoft Windows NT 10.0.26300.0 (64-bit) |
| Product name (registry) | `Windows 10 Pro` (ProductName string on this 26H2 build; OS is Windows 11-era build 26300) |
| DisplayVersion / UBR | 26H2 / 9974 |
| Session layout | `services` session 0 (agent shell), `console` session 1 active, user `weiyi` |
| CPU | AMD Ryzen 5 5600G, 6 cores / 12 threads, 3.9 GHz |
| RAM | 33,603,653,632 bytes (31.3 GiB) |
| GPU | AMD Radeon(TM) Graphics, driver 31.0.21925.1001 |
| Display adapters present | GameViewer Virtual Display Adapter 15.6.5.199; Virtual Display Driver 11.30.4.434; Microsoft Remote Display Adapter 10.0.26100.9818 |
| Active desktop | 3840x2160 on `\\.\DISPLAY1` (attached DXGI output), virtual display adapter |
| DPI | 300% effective scaling (DPI-unaware processes see 1280x720; PerMonitorV2 processes see 3840x2160) |
| Rust | rustc 1.100.1 (2026-11-25), cargo 1.100.1, rustup 1.29.3, `stable-x86_64-pc-windows-msvc`, minimal profile (installed during Phase 0; Rust was absent) |
| MSVC | Visual Studio 2022 Build Tools, toolset 14.44.35207, link.exe 14.44.35229 |
| Windows SDK | 10.0.26100.0 |
| windows crate | 0.62.2 (latest published: 0.101.0, 2026-11-30) |

Environment note: Cargo honored a stale global git proxy (`http.proxy=http://127.0.0.1:7897`, no listener), so builds were run with `git config --global --unset http.proxy/https.proxy` temporarily; both values were restored afterwards.

---

## 3. Test program and method

- Single-file Rust probe: `probe/src/main.rs` (release build), using `windows` 0.62.2.
- Commands: `probe.exe ctx | token | gdi | dxgi | wgc --out <dir>`.
- Each run writes a `.log` with exact HRESULT/Win32 codes plus BMP + raw BGRA samples, and process CPU/working-set figures.
- The probe calls `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` and `CoInitializeEx(MTA)` before any capture.
- Launch contexts tested in Session 1:
  1. `PsExec.exe -i 1` (inherits the agent's token)
  2. `PsExec.exe -i 1 -s` (SYSTEM)
  3. Per-user Scheduled Task with `LogonType=Interactive`, `RunLevel=Limited` (interactive logon token; this is the proven launch method)
  4. Per-user Scheduled Task with `LogonType=Interactive`, `RunLevel=Highest` (elevated interactive token, DXGI only)
- Session 0 baseline: PowerShell GDI probe and the probe's `token`/`ctx` commands.

---

## 4. Results matrix

| Context | Token groups / session | GDI BitBlt | DXGI DuplicateOutput | WGC CreateForMonitor |
|---|---|---|---|---|
| Session 0, direct shell | NETWORK S-1-5-2, NTLM S-1-5-64-10, High IL, session 0 | **FAIL** (PowerShell probe: BitBlt FALSE, GetLastError=6; window station `Service-0x1-4747a91c$`, desktop `Default`) | not run | not run |
| Session 1, `PsExec -i 1` | NETWORK S-1-5-2, NTLM S-1-5-64-10, High IL, session 1, WinSta0\Default | **FAIL** `HRESULT=0x80070005 win32=5` | **FAIL** `HRESULT=0x80070005 win32=5` (Access denied) | **FAIL** `HRESULT=0x80070005 win32=5` ("You do not have permission to capture the given monitor.") |
| Session 1, `PsExec -i 1 -s` | SYSTEM, System IL, session 1 | not run | **PASS** (DuplicateOutput OK 1.143 ms; first frame black/FP16, subsequent frames valid BGRA8) | not run |
| Session 1, Scheduled Task Interactive Limited | INTERACTIVE S-1-5-4, CONSOLE LOGON S-1-2-1, S-1-5-64-36, Medium IL, session 1 | **PASS** (BitBlt TRUE, 149.0 ms) | **PASS** (DuplicateOutput OK 0.804 ms; 20 valid BGRA8 frames) | **PASS** (first frame 46.8 ms) |
| Session 1, Scheduled Task Interactive Highest | interactive, High IL | not run | **PASS** | not run |

Additional control: DesktopDriver Lite (PID 14220, Session 1) `/screens` reports `[{x:0,y:0,width:3840,height:2160}]`; `/screenshot` returns a real-content 1280x720 JPEG (its `MaxScreenshotWidth=1280` downscales the 3840x2160 capture). It was not modified. Its capture pipeline tries DXGI first and falls back to BitBlt on exception.

Key negative results (reproducing the reported failures exactly):
- `DUPLICATEOUTPUT` HRESULT `0x80070005` with Win32 code 5 under the inherited agent token, even though the process is in **Session 1 / WinSta0\Default** and `OpenInputDesktop` succeeds.
- `IGraphicsCaptureItemInterop::CreateForMonitor` returns the same `0x80070005`.
- `BitBlt` returns FALSE with Win32 code 5.
- `PsExec -i 1 -l` could not be evaluated: the launched process dies with `0xC0000142` (STATUS_DLL_INIT_FAILED) in this environment.

---

## 5. Root cause analysis

### 5.1 Token evidence

`whoami /groups` captured from each launch context:

| Context | Session | Distinguishing groups |
|---|---|---|
| Agent shell (session 0) | 0 | `S-1-5-2` NETWORK, `S-1-5-64-10` NTLM Authentication, `S-1-16-12288` High IL |
| `PsExec -i 1` | 1 | `S-1-5-2` NETWORK, `S-1-5-64-10` NTLM, High IL — **same token, only the session ID changed** |
| `PsExec -i 1 -s` | 1 | SYSTEM (`S-1-5-18` implied), System IL |
| Scheduled Task Interactive | 1 | `S-1-5-4` INTERACTIVE, `S-1-2-1` CONSOLE LOGON, `S-1-5-64-36`, `S-1-16-8192` Medium IL |

### 5.2 Why capture fails for new processes

- The agent's shell token is a **network logon** token (S-1-5-2 + NTLM). It was created for a remote/agent connection, not for the console logon.
- PsExec's `-i 1` sets the child token's session ID to 1 and places it on `WinSta0\Default`, but the token remains a network logon token. Basic desktop access still works (`OpenInputDesktop` succeeds), yet the capture APIs apply stricter interactive-desktop checks and return `E_ACCESSDENIED`.
- The **interactive logon token** (S-1-5-4 INTERACTIVE + S-1-2-1 CONSOLE LOGON) has full interactive desktop access; all three backends succeed.
- **SYSTEM** also succeeds (it is granted desktop access by default).
- Integrity level is **not** the cause: High-IL network token fails, High-IL interactive token passes, Medium-IL interactive token passes.
- Session ID is **not** the cause: the failing process is genuinely in Session 1 on the input desktop.
- The display/GPU is **not** the cause: all backends capture real 3840x2160 content under an interactive token.
- "An old DXGI handle" is **not** the cause: brand-new `DuplicateOutput` calls succeed repeatedly under an interactive token, including while DesktopDriver Lite is running.

### 5.3 Why DesktopDriver Lite works

DesktopDriver Lite was started in the logged-on console session, so it holds the user's interactive logon token. Its `/screens` bounds (3840x2160) match the DXGI output, and our interactive-token DXGI probe demonstrates that `DuplicateOutput` succeeds in exactly that context. Therefore it can use DXGI; its visible 1280x720 output is a downscale by `MaxScreenshotWidth`.

### 5.4 Operational consequence

"Run the capture engine in Session 1" is necessary but **not sufficient**. It must run under the console user's **interactive logon token** (or SYSTEM, not recommended). Proven launch mechanism:

```powershell
$action = New-ScheduledTaskAction -Execute "C:\path\screenshot-engine.exe" -Argument "..."
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "ScreenshotEngine" -Action $action -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotEngine"
```

Alternatives for production: a per-user logon launcher (Startup folder/Run key), or a service using `WTSQueryUserToken` + `CreateProcessAsUser` to start a capture worker in the console session. Do not rely on PsExec, service tokens, or network logon tokens.

---

## 6. DXGI first-frame anomaly (must be handled in Phase 2)

In every DXGI run, the **first** `AcquireNextFrame` after `DuplicateOutput` returned:

- texture format `DXGI_FORMAT_R16G16B16A16_FLOAT` (10), `RowPitch=30720` (8 bytes/pixel)
- all-zero pixels (black frame)
- `AccumulatedFrames=0`

All **subsequent** frames returned:

- `DXGI_FORMAT_B8G8R8A8_UNORM` (87), `RowPitch=15360` (4 bytes/pixel)
- real desktop content (256 distinct byte values, mean ~97–111)

This was consistent across four DXGI runs. Likely related to an initialization/advanced-color (HDR) frame from the virtual display adapter. Phase 2 must discard the first frame or validate format/content, and must implement an FP16 `R16G16B16A16_FLOAT` → BGRA8 conversion path for HDR desktops. The display topology also changed between runs (`\\.\DISPLAY6` → `\\.\DISPLAY1`), so `DXGI_ERROR_ACCESS_LOST` (0x887A0026) recovery and duplication re-creation are mandatory.

WGC and GDI did **not** show this anomaly: their first frames were BGRA8 with real content.

---

## 7. Measurements (final runs, interactive token)

Caveat: single-machine, small-sample measurements. Probe CPU/working-set figures include the probe's own test overhead (writing 33 MB BMP + 33 MB raw BGRA and hashing every pixel); they are upper bounds, not a benchmark. Phase 4 will measure properly.

| Backend | Capture size | Stride | Format | Key latency | Continuous capture | Working set / peak | CPU user / kernel (whole process) |
|---|---|---|---|---|---|---|---|
| WGC | 3840x2160 | 15360 | BGRA8 (`B8G8R8A8_UNORM`) | `CreateFreeThreaded` 1.045 ms; first frame 46.806 ms; total capture path 84.234 ms | 4 additional frames within 1 s | 58.3 / 121.5 MB | 109.4 / 62.5 ms |
| DXGI | 3840x2160 | first 30720 (FP16), then 15360 | first `R16G16B16A16_FLOAT`, then BGRA8 | `DuplicateOutput` 0.804 ms; first `AcquireNextFrame` 0.568 ms (black) | 20 frames: acquire min 1.625 / avg 17.144 / p95 21.105 / max 21.105 ms | 141.4 / 209.8 MB | 796.9 / 250.0 ms |
| GDI | 3840x2160 | 15360 | BGRA8 | `BitBlt` 149.028 ms; `GetDIBits` returned 2160 lines | not benchmarked | 39.3 / 102.5 MB | 62.5 / 125.0 ms |

Interpretation: DXGI's ~17 ms steady-state acquire at 4K is consistent with a 60 Hz desktop present cadence; WGC delivers frames on desktop changes; GDI's full-frame BitBlt at 4K is ~149 ms per call on this virtual display and is only a compatibility fallback.

---

## 8. Real screenshot samples

All samples are on the real Session 1 desktop (interactive token), 3840x2160, BGRA8:

| Sample | Path | Size |
|---|---|---|
| WGC, valid content | `results/final_wgc/wgc_3840x2160.bmp` (+ `.bgra`) | 33,177,654 B |
| GDI, valid content | `results/final_gdi/gdi_3840x2160.bmp` (+ `.bgra`) | 33,177,654 B |
| DXGI, valid frame (frame 2+) | `results/final_dxgi/dxgi_late_3840x2160.bmp` (+ `.bgra`) | 33,177,654 B |
| DXGI, black first frame (evidence of the anomaly) | `results/final_dxgi/dxgi_3840x2160.bmp` | 33,177,654 B |
| DD Lite control capture (real content, downscaled) | `results/previews/ddlite_screenshot.jpg` | 103,210 B |
| 1280x720 previews | `results/previews/final_{wgc,gdi,dxgi_late,dxgi_first}_preview.png` | — |

Raw logs with exact codes: `results/s1_dxgi/dxgi.log`, `results/s1_wgc/wgc.log`, `results/s1_gdi/gdi.log`, `results/final_*/`, `results/tk_*`, `results/s1_ps_s/dxgi.log`.

---

## 9. Candidate crates — maintenance and licenses

| Crate | Latest | Last update | Downloads (all / recent 90d) | License | Assessment |
|---|---|---|---|---|---|
| `windows` (used, pinned 0.62.2) | 0.101.0 | 2026-11-30 | 446,215,912 / 130,382,437 | MIT OR Apache-2.0 | Microsoft-maintained, very active. 0.62.2 is the API line used for Phase 0; evaluate 0.101.0 before Phase 1 or pin 0.62.2. |
| `windows-capture` | 2.0.1 | 2026-08-08 | 3,506,076 / 2,401,017 | MIT | Active WGC wrapper; convenient but hides capture details; optional evaluation only. |
| `scap` | 0.0.8 | 2025-08-04 | 83,393 / 46,889 | MIT | Pre-1.0, low adoption; not recommended for the core. |
| `xcap` | 0.9.11 | 2026-11-28 | 3,356,318 / 1,604,425 | Apache-2.0 | Actively maintained, cross-platform; useful as a reference/benchmark, not chosen (needs full control of WGC/DXGI). |
| `screenshots` | 0.8.10 | 2024-03-01 | 507,453 / 91,410 | Apache-2.0 | Stale; crate description says "Move to XCap". Not recommended. |
| `dxgi` | 0.1.7 | 2019-02-24 | 116,872 / 7,519 | MIT | Unmaintained since 2019; not recommended. |
| `desktop-duplication` | — | — | — | — | No crates.io package (404). |

Transitive dependencies of the probe (`windows-core`, `windows-result`, `windows-strings`, `windows-interface`, `windows-implement`, `windows-link`, `windows-numerics`, `windows-collections`, `windows-future`, `windows-threading`, `proc-macro2`, `quote`, `syn`, `unicode-ident`) are all `MIT OR Apache-2.0`; `unicode-ident` additionally `Unicode-3.0`. No copyleft license was found in the dependency tree.

---

## 10. Recommendation for Phase 1 / Phase 2

1. **Primary backend: WGC.**
   - Works reliably with the interactive token, 3840x2160 BGRA8, no first-frame anomaly observed.
   - It is the only backend that can satisfy the spec's per-window capture requirements (`capture_window`, `capture_window_by_hwnd`, FullWindow/ClientArea).
   - First-frame latency 46.8 ms at 4K in this environment; suitable for action-feedback (not a per-frame video pipeline).

2. **Fallback: DXGI Desktop Duplication.**
   - Excellent for continuous full-desktop capture (~17 ms/frame at 4K on this display) but:
     - **Discard or validate the first frame** after each `DuplicateOutput`.
     - Implement `R16G16B16A16_FLOAT` → BGRA8 conversion for HDR/advanced-color frames.
     - Handle `DXGI_ERROR_ACCESS_LOST` and display topology changes (observed `DISPLAY6` → `DISPLAY1`).
   - DXGI cannot capture individual windows; do not use it for window mode.

3. **Compatibility fallback: GDI BitBlt.**
   - ~149 ms per 4K frame, cannot capture occluded/minimized content, no window semantics.
   - Keep only as a last-resort backend with explicit capability flags and honest `capture_source` reporting.

4. **Runtime requirement (critical): interactive logon token.**
   - Add a startup self-check that reports session ID, logon-type group SIDs, DPI awareness, and desktop name, and fails fast with a clear error if the token is not interactive.
   - Ship a launcher that starts the capture worker in the console session (per-user interactive scheduled task, logon launcher, or `WTSQueryUserToken` + `CreateProcessAsUser` from a service).
   - Never rely on `PsExec -i`, service/network logon tokens, or bare session-ID injection.

5. **DPI and coordinates.**
   - Embed PerMonitorV2 DPI awareness in the binary manifest (the API call can fail if awareness is already set by the host/manifest).
   - Physical vs logical sizes differ by 3x here (3840x2160 vs 1280x720); Phase 3 DPI work must not assume 100% scaling.

6. **Keep the probe as a diagnostic tool.**
   - It is a working, dependency-light `doctor`/`benchmark` reference (`probe/src/main.rs`) that can be carried into the workspace as `screenshot-cli info` / integration-test infrastructure.

---

## 11. NOT VERIFIED / limitations

- CPU and memory figures are per-run upper bounds that include test overhead (66 MB of file writes and full-frame hashing); no 30-minute soak test was run.
- Latency numbers are small samples from one machine; they are not a statistically robust benchmark.
- Only one attached desktop output was present during capture (3840x2160 virtual display). Multi-monitor, mixed-DPI, and monitor-origin tests were not performed.
- HDR/advanced-color state was not explicitly queried; the FP16 first frame is an observation, not a diagnosed driver behavior.
- WGC window capture, `capture_region`, minimized/occluded/protected windows, and `DXGI_ERROR_ACCESS_LOST` recovery were not tested (Phase 2 scope).
- Only DXGI was tested under SYSTEM; WGC/GDI under SYSTEM were not tested.
- `PsExec -i 1 -l` fails with `0xC0000142` (STATUS_DLL_INIT_FAILED) on this machine, so a restricted network token could not be evaluated.
- DesktopDriver Lite's token was not dumped directly; the conclusion is based on its launch context, its `/screens` output, and the proven behavior of our interactive-token probe. DesktopDriver Lite was not modified (only `/screens` and `/screenshot` were queried).
- mss/PIL failures reported in Session 1 earlier were not re-run (they are covered by the same GDI/BitBlt ACCESS_DENIED root cause).
- The report's registry `ProductName` is `Windows 10 Pro` while the build (26300, 26H2) is Windows 11-line; both are recorded verbatim.

---

## 12. Reproduction

```
Build:
  cd C:\Users\weiyi\Temp\rust-screenshot\probe
  cargo build --release

Run as the interactive console user (Session 1):
  probe.exe wgc  --out <dir>
  probe.exe dxgi --out <dir>
  probe.exe gdi  --out <dir>
  probe.exe ctx  --out <dir>
  probe.exe token --out <dir>

Direct run from the agent shell (Session 0, network token) is expected to fail
with HRESULT 0x80070005 / Win32 5 — this is the confirmed root cause, not a bug
in the probe.

Proven launcher: per-user scheduled task with
  -LogonType Interactive -RunLevel Limited
(see section 5.4).
```

Artifacts: `probe/src/main.rs`, `probe/Cargo.toml`, `results/` (logs + BMP/BGRA samples + 1280x720 previews), this report. No Phase 1 workspace or core modules were created.
