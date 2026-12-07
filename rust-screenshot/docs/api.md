# Windows Backend API (`screenshot-windows`)

Status: **Phases 2–4 implemented and verified on a real interactive desktop**
(window/region/DPI in Phase 2–3; persistent session, bounded mailbox, and
performance in Phase 4 — see `PHASE_4_REPORT.md`).

This crate implements the `screenshot_core::CaptureBackend` contract with three
real Windows capture paths:

| Backend | Type | Role |
|---|---|---|
| `WgcBackend` | Windows Graphics Capture | Primary: monitor, window, client-area, region capture |
| `DxgiBackend` | DXGI Desktop Duplication | Desktop/monitor fallback; **no window capture** |
| `GdiBackend` | GDI `BitBlt` | Last-resort compatibility; visible desktop only |

`WindowsCapture` selects one backend at construction time (WGC → DXGI → GDI by
default). It never silently switches backends during a capture, because a
backend change also changes semantics (window capture support, occlusion
behavior, provenance).

---

## 1. Runtime requirements

Screen-capture APIs require an **interactive logon token**:

- the console user's token (`NT AUTHORITY\INTERACTIVE` / `CONSOLE LOGON`), or
- a SYSTEM token.

A process that merely carries a Session 1 ID but holds a network/NTLM logon
token receives `E_ACCESSDENIED` from WGC, DXGI, and `BitBlt`. Proven launcher:
a per-user scheduled task with `LogonType=Interactive` (see
`PHASE_0_REPORT.md` §5.4 and `run_phase2_real_tests.ps1`).

Two advisory checks are exposed:

```rust
use screenshot_windows::winerror::{has_interactive_token, is_network_logon};

if !has_interactive_token() {
    eprintln!("warning: no interactive logon token; capture will fail");
}
```

`has_interactive_token` inspects the process token groups. It is advisory; the
capture call remains authoritative.

Every backend calls `screenshot_windows::dpi::ensure_per_monitor_v2()` during
`initialize()`. All coordinates and dimensions in this crate are **physical
pixels**.

---

## 2. Quick start

```rust
use screenshot_core::{
    CaptureBackend, Rect, WindowCaptureMode, WindowCaptureOptions,
};
use screenshot_windows::{enumerate_windows, WindowsCapture, BackendKind};

let mut capture = WindowsCapture::new_auto()?; // WGC, then DXGI, then GDI
assert_eq!(capture.backend_kind(), BackendKind::Wgc); // in an interactive session

// Full monitor capture.
let monitors = capture.enumerate_monitors()?;
let primary = monitors.iter().find(|m| m.is_primary).unwrap();
let frame = capture.capture_screen(primary.id)?;
println!("{}x{} stride {} {:?}", frame.width(), frame.height(), frame.stride(), frame.pixel_format());

// Find a window, never picking arbitrarily among several matches.
let candidates = enumerate_windows()?;
let matches: Vec<_> = candidates
    .into_iter()
    .filter(|w| w.title.contains("Notepad"))
    .collect();
let window = screenshot_windows::select_unique_window("title contains Notepad", matches)
    .map_err(|e| screenshot_core::Error::invalid_argument(e.to_string()))?;

// Full window (title bar + borders) and client area.
let full = capture.capture_window(window.id, WindowCaptureOptions::default())?;
let client = capture.capture_window(
    window.id,
    WindowCaptureOptions {
        mode: WindowCaptureMode::ClientArea,
        ..Default::default()
    },
)?;

// Region inside the client area, origin = client top-left, physical pixels.
let region = capture.capture_region(Rect::window_client(window.id, 10, 20, 200, 100))?;
println!("region provenance: {:?}", region.capture_source());
# Ok::<(), screenshot_core::Error>(())
```

Use a specific backend directly when the caller needs deterministic semantics:

```rust
use screenshot_windows::WgcBackend;
let mut wgc = WgcBackend::new();
wgc.initialize()?;
```

---

## 3. Capability matrix

`CaptureBackend::capabilities()` is truthful. Calling an unsupported operation
returns `Error::NotSupported`; it never fabricates a result.

| Capability | WGC | DXGI | GDI |
|---|:---:|:---:|:---:|
| Monitor enumeration | yes | yes | yes |
| `capture_screen` | yes | yes | yes |
| Region: virtual desktop | yes | yes | yes |
| Region: monitor | yes | yes | yes |
| Region: window client | yes | no | no |
| Window enumeration | yes | yes | yes |
| `FullWindow` capture | yes | no | no |
| `ClientArea` capture | yes | no | no |
| Capture by `HWND` | yes | no | no |
| HDR pixel formats | no (converted) | no (converted) | no |

Region captures never span more than one monitor. A region crossing monitor
boundaries returns `Error::InvalidArgument`; the engine does not composite
multiple monitors into one frame.

---

## 4. Frame output

All backends return `screenshot_core::Frame` with:

- `pixel_format = PixelFormat::Bgra8`
- top-down rows, `stride >= width * 4` (currently always `width * 4`)
- `origin_x`/`origin_y` = virtual-desktop physical origin of the captured
  rectangle
- `monitor_id` = monitor associated with the capture target
- `capture_source` = what the pixels actually are:
  - `MonitorOutput` — a monitor capture or a crop of one
  - `WindowSurface` — an independent window capture or a crop of one
  - `DesktopRegion` — an explicitly permitted desktop-crop fallback only
- `frame_id` strictly increasing per backend, never reused
- `timestamp_ns` from the crate-wide monotonic clock
  (`screenshot_windows::monotonic_now_ns`)

`Frame::row(y)` strips stride padding. Buffers are owned and move into the
frame without copying.

---

## 5. Monitor enumeration

```rust
let monitors: Vec<screenshot_core::MonitorInfo> = capture.enumerate_monitors()?;
```

- `width`/`height`/`origin_x`/`origin_y` are physical pixels.
- `dpi_x`/`dpi_y` come from `GetDpiForMonitor(MDT_EFFECTIVE_DPI)`; 96 = 100%.
- `is_primary` reflects `MONITORINFOF_PRIMARY`.
- `MonitorId::raw()` is the native `HMONITOR` bit pattern. Monitor ids are
  stable while the topology does not change and may differ after a topology
  change; re-enumerate before reusing an old id.

---

## 6. Window enumeration and lookup

```rust
use screenshot_windows::{
    enumerate_windows, find_windows_by_pid, find_windows_by_title_exact,
    find_windows_by_title_fuzzy, select_unique_window,
};
```

- `enumerate_windows()` lists top-level windows on the current desktop,
  including hidden windows and windows with empty titles. Each
  `WindowInfo` carries `id`, `handle`, `process_id`, `title`, `bounds`,
  `client_bounds`, `is_visible`, `is_minimized`, and `monitor_id`.
- `bounds` is `GetWindowRect` (includes invisible resize borders);
  `client_bounds` is the client rectangle in virtual-desktop physical pixels.
- `find_windows_by_pid(pid)` — exact process match.
- `find_windows_by_title_exact(title)` — case-sensitive equality.
- `find_windows_by_title_fuzzy(needle)` — case-insensitive substring match.
- `select_unique_window(query, candidates)` resolves a list:
  - empty → `WindowLookupError::NotFound`
  - one → `WindowInfo`
  - several → `WindowLookupError::Ambiguous { candidates }`

**The engine never picks one window arbitrarily.** Callers must resolve
ambiguity themselves (by handle, pid, or interaction with the user).

`WindowId` and `WindowHandle` both carry the native `HWND` bit pattern:

```rust
let handle = screenshot_windows::handle_from_hwnd(raw_hwnd_isize);
let id = screenshot_windows::window_id_from_hwnd(raw_hwnd_isize);
```

`window_info_by_handle(handle)` returns fresh metadata or
`Error::WindowNotFound` for a dead handle.

---

## 7. Window capture

### 7.1 Modes

- `WindowCaptureMode::FullWindow` (default): the complete visible window frame
  including title bar and borders.
- `WindowCaptureMode::ClientArea`: only the client area, excluding non-client
  chrome.

### 7.2 WGC geometry

WGC window capture returns the window's composited surface sized to the DWM
**extended frame bounds** (`DWMWA_EXTENDED_FRAME_BOUNDS`), not the larger
`GetWindowRect` rectangle that includes invisible resize borders. Verified on
the test machine:

```text
GetWindowRect      640x480 at (120,140)
DWM frame bounds   610x465 at (135,140)   <- WGC FullWindow frame
Client area        604x377 at (138,225)   <- WGC ClientArea frame
```

`ClientArea` is produced by cropping the captured window frame at
`client_origin - frame_origin`. The frame's `origin_x`/`origin_y` is the
client-area origin in virtual-desktop pixels. If the captured frame cannot
satisfy `FullWindow` (for example, WGC returned only the client area of a
window that has chrome), the backend returns `Error::OperationFailed` with a
clear explanation instead of mislabeling a client-only image.

### 7.3 Freshness and resize handling

WGC delivers frames when the target changes. Capture calls therefore behave as
follows:

- A new session waits up to **2 s** for its first frame.
- An established session waits up to **300 ms** for a new frame.
- If no new frame arrives and the target size is unchanged, the most recently
  delivered pixels are returned with a **new frame id and timestamp**. The
  pixels are the newest content the compositor has delivered; they are never
  synthesized. A static target therefore returns identical content on repeated
  calls.
- If `GraphicsCaptureItem::Size()` changed (window resize, maximize, monitor
  mode change), the session is destroyed and recreated; a fresh first frame is
  required. Old-size pixels are never served for a resized target.
- If the item is closed, capture fails with `Error::WindowNotFound`.

### 7.4 Minimized, hidden, closed, invalid

| State | Behavior |
|---|---|
| Minimized | `Error::OperationFailed` with "is minimized and cannot be captured; restore it first" |
| Hidden (`IsWindowVisible == false`) | `Error::OperationFailed` with "is not visible" |
| Closed / destroyed HWND | `Error::WindowNotFound` |
| Never-valid HWND | `Error::WindowNotFound` |
| Size changed between calls | Session recreated; frame dimensions follow the new size |
| Moved window | Frame origin follows the new client/window origin |

A minimized window is rejected even when `allow_desktop_fallback` is `true`:
the desktop does not contain the minimized window's content, so a crop would be
a fake result.

### 7.5 Desktop-crop fallback (explicit opt-in only)

`WindowCaptureOptions::allow_desktop_fallback` defaults to `false`. When it is
`true` and native WGC window capture fails for a reason other than
"window closed" or invalid input, the backend may crop the window rectangle
from a monitor capture. Such a frame is always labeled
`CaptureSource::DesktopRegion`. It is never labeled `WindowSurface` and never
presented as an independent window capture. The crop is clipped to the
window's monitor; a fully off-screen window produces an error.

---

## 8. Region capture

`capture_region(Rect)` uses the rectangle's `CoordinateSpace`:

| Space | Origin | WGC | DXGI | GDI |
|---|---|---|---|---|
| `VirtualDesktop` | virtual-desktop top-left | yes | yes | yes |
| `Monitor(id)` | monitor top-left | yes | yes | yes |
| `WindowClient(id)` | client-area top-left | yes | no | no |

- Coordinates are **physical pixels**, top-left origin, `+x` right, `+y` down.
- Empty rectangles fail with `Error::InvalidArgument`.
- Rectangles outside the image or crossing a monitor boundary fail with
  `Error::InvalidArgument`; they are not clamped.
- `WindowClient` regions are measured from the client top-left (excluding
  title bar and borders). The returned frame's origin is the corresponding
  virtual-desktop position, and `capture_source` is `WindowSurface`.
- Monitor/virtual-desktop regions are crops of a monitor frame and report
  `MonitorOutput`.

Verified: a `(10,10,120x80)` client region equaled the same crop of the
client-area frame pixel-for-pixel (`max_diff = 0`, `mean_diff = 0.000`).

---

## 9. DPI and coordinates

The core API accepts physical pixels only. Helpers for callers that must
translate UI/logical coordinates:

```rust
use screenshot_windows::dpi::{
    ensure_per_monitor_v2, dpi_awareness, DpiAwareness,
    dpi_for_window, dpi_for_monitor, physical_to_logical, logical_to_physical,
    physical_point_to_logical, logical_point_to_physical,
    physical_rect_to_logical, logical_rect_to_physical, scale_factor,
    STANDARD_SCALES,
};
```

- `ensure_per_monitor_v2()` is idempotent, but it **verifies** the actual
  context: an already-set Per-Monitor-V2 context is accepted; any other
  context (unaware, system-aware, PMv1, GDI-scaled) returns an error, because
  `GetMonitorInfo` would report virtualized logical coordinates instead of
  physical pixels.
- `dpi_awareness()` reports the real context. `enumerate_monitors()` enforces
  PMv2 and returns an error rather than reporting a fake 96 DPI when
  `GetDpiForMonitor` fails.
- `dpi_for_window(hwnd: isize)` / `dpi_for_monitor(hmonitor: isize)` return 96
  when the handle is invalid.
- Scalar, point and rectangle conversions round to the nearest pixel (halves
  away from zero). Rectangles convert both edges and derive width/height from
  them; round trips are exact on DPI-grid-aligned edges and may shift one edge
  by half a logical pixel otherwise.
- `STANDARD_SCALES` covers 100/125/150/175/200/250% = 96/120/144/168/192/240
  DPI.
- On the test machine the only display is 3840x2160 at 288 DPI (300%): a
  DPI-unaware child process sees 1280x720 while a Per-Monitor-V2 process sees
  3840x2160, verified in the Phase 3 real tests.

Real multi-monitor layouts and real system scaling at 100%–250% are not
available on this machine; see `PHASE_3_REPORT.md` §8. Negative-origin,
stacked-layout, gap and scale-matrix behavior are unit-tested.

---

## 10. DXGI Desktop Duplication semantics

- Captures the desktop image of a monitor. Each monitor gets its own
  duplication session and D3D11 device, created on the matching adapter.
- **Initial blank frame handling:** after `DuplicateOutput`, the first frame
  can be blank. Phase 0 observed a black `R16G16B16A16_FLOAT` frame; Phase 2
  observed a black BGRA8 frame. The backend discards up to **two** all-black
  initial frames (any format) and awaits real content. If no subsequent frame
  arrives within the timeout it returns a clear `Error::OperationFailed`
  instead of the blank initialization frame.
- **HDR conversion:** `R16G16B16A16_FLOAT` (scRGB) frames are converted to
  BGRA8 using a clamp + sRGB transfer. This is display-referred, not a
  color-managed HDR tone map; `capture_source` stays `MonitorOutput` and the
  frame format is BGRA8.
- **`DXGI_ERROR_ACCESS_LOST`:** the duplication session is destroyed,
  recreated, and the capture retried once. A second consecutive access loss
  returns `Error::DeviceLost`.
- **Protected content:** a frame with `ProtectedContentMaskedOut` returns
  `Error::PermissionDenied`; the masked pixels are not presented as real.
- **Static desktop:** `AcquireNextFrame` only returns on desktop change. When
  cached pixels exist, the backend waits 100 ms and then returns the cached
  content with a new frame id/timestamp. Repeated static captures therefore
  cost at most ~100 ms rather than timing out.
- **No window capture.** `capture_window`, `capture_window_by_hwnd`, and
  window-client regions return `Error::NotSupported`. DXGI does not crop the
  desktop and call it a window.

---

## 11. GDI BitBlt semantics

- Captures the **visible** desktop; occluded content, minimized windows, and
  protected content are not recoverable.
- `GetDC(NULL)` + `CreateCompatibleBitmap` + `BitBlt(SRCCOPY | CAPTUREBLT)` +
  `GetDIBits`, top-down 32-bit BI_RGB.
- GDI commonly leaves the alpha byte at 0. Treat alpha as unused; RGB bytes are
  valid.
- Measured at ~149 ms per 3840x2160 frame in Phase 0; use only as a fallback.
- Multi-monitor source coordinates are passed as virtual-desktop coordinates
  to the screen DC. Negative-origin monitor behavior was not systematically
  tested (Phase 3).
- Window capture returns `Error::NotSupported`; it never returns a desktop crop
  as a window.

---

## 12. Error mapping

Native failures are translated to `screenshot_core::Error`:

| Native | Core error |
|---|---|
| `E_ACCESSDENIED` / Win32 5 | `PermissionDenied` |
| `DXGI_ERROR_ACCESS_LOST` | `DeviceLost` |
| `DXGI_ERROR_WAIT_TIMEOUT` | `Timeout` |
| `E_INVALIDARG` | `InvalidArgument` |
| `E_HANDLE` / Win32 1400 (invalid window handle) | `WindowNotFound` |
| `E_NOTIMPL` / `DXGI_ERROR_UNSUPPORTED` | `NotSupported` |
| `DXGI_ERROR_NOT_CURRENTLY_AVAILABLE` | `BackendUnavailable` |
| anything else | `OperationFailed` (includes HRESULT and message) |

Backend code never swallows an error into a success. A capture that cannot
produce real pixels returns an error.

---

## 13. Provenance rules

1. Only a native window-surface capture is labeled `WindowSurface`.
2. A crop of a monitor/desktop capture is labeled `MonitorOutput` (for region
   capture) or `DesktopRegion` (for the explicit window fallback).
3. `DesktopRegion` can only be produced with
   `allow_desktop_fallback = true`.
4. No path returns a desktop crop as `FullWindow`/`ClientArea` window surface.

---

## 14. Testing

### Unit tests (no interactive desktop required)

```powershell
cargo test -p screenshot-windows
```

Covers crop geometry, padded stride, HDR half-float → sRGB conversion, DPI
conversion, error mapping, lookup ambiguity, capability declarations, and
window-origin math. The real-desktop tests are `#[ignore]` and are listed as
ignored.

### Real-desktop tests (interactive Session 1)

Run via the per-user interactive scheduled task (Phase 0's proven launcher):

```powershell
# Registers and starts the task; writes results under results/phase2/
powershell -NoProfile -ExecutionPolicy Bypass -File run_phase2_real_tests.ps1
```

Or manually in an interactive shell:

```powershell
cargo test -p screenshot-windows --test real_desktop --offline -- `
    --ignored --nocapture --test-threads=1
```

Coverage:

| Test | Verifies |
|---|---|
| `t1_wgc_capture_screen` | WGC monitor capture, size/stride/format, real content |
| `t2_dxgi_capture_screen` | DXGI capture, blank-first-frame discard, real content |
| `t3_gdi_capture_screen` | GDI capture, size/stride/format, real content |
| `t4_window_enumeration_and_lookup` | HWND/PID/title/rect/client rect/state, pid/title lookups, ambiguity |
| `t5_wgc_window_full_and_client` | FullWindow vs ClientArea geometry and pixels |
| `t6_wgc_region_in_client` | client-relative region coordinates and pixel equality |
| `t7_window_lifecycle_and_resize` | move/resize/maximize/minimize/close/invalid HWND, DXGI/GDI no fake window capture |
| `t8_occlusion_behavior` | occluded window captured by WGC; desktop capture shows the occluder |
| `t9_backend_selection` | `WindowsCapture::new_auto` selects WGC |

Samples and metadata land in `results/phase2/` (`*.bmp`, `*.txt`,
`real_test_run.log`).

Diagnostics: set `SCREENSHOT_WINDOWS_DEBUG=1` to print DXGI acquisition and
blank-frame decisions to stderr.

---

## 15. Known limitations / NOT VERIFIED (Phase 2 scope)

- **Multi-monitor and mixed-DPI matrices are Phase 3.** Only one 3840x2160
  monitor at 288 DPI was attached during verification. Monitor-origin,
  monitor-left/above, and mixed-scale region tests are not claimed.
- Protected-content capture was not exercised on a real protected stream; the
  code path returns `PermissionDenied` by design.
- Exotic window types (UWP, elevated processes, console hosts, DirectComposition
  surfaces) were not individually validated. WGC item creation failures surface
  as errors or, only with explicit opt-in, a `DesktopRegion` fallback.
- The `allow_desktop_fallback` path was not triggered in the Phase 2 real run
  because WGC succeeded for every test window; it is implemented but not
  exercised by a forced native-capture failure.
- WGC session caching is a single-session cache. Switching capture targets
  recreates the session (~tens of ms). Continuous multi-target capture and
  mailboxes are Phase 4.
- GDI multi-monitor negative-origin behavior is not systematically verified.
- HDR conversion is an approximate sRGB encode, not color management.
- Performance is not benchmarked in Phase 2; Phase 0 numbers are indicative
  only.

---

## 16. Phase 3: virtual desktop, topology and DPI

### 16.1 Virtual-desktop capture

`CaptureBackend::capture_virtual_desktop()` (capability
`virtual_desktop_capture`) captures every monitor independently and composes
one frame covering `virtual_desktop_bounds(all monitors)`:

- frame origin is the union origin, which may be negative;
- `Frame::monitor_id` is `MonitorId::VIRTUAL_DESKTOP` (raw 0, never a real
  monitor);
- `Frame::capture_source` is `CaptureSource::VirtualDesktopComposite`;
- positions inside the bounding rectangle not covered by a monitor are opaque
  black; all other pixels come from real monitor captures;
- if the topology changes during composition the frame is discarded with
  `Error::DisplayTopologyChanged`.

WGC, DXGI and GDI all implement it. WGC recreates its session per monitor;
DXGI reuses its per-monitor duplications; GDI performs one BitBlt per monitor.
Phase 4 will add persistent sessions and a latest-frame mailbox.

### 16.2 Topology changes and monitor errors

Every monitor-space capture (`capture_screen`, monitor/virtual-desktop
`capture_region`, virtual-desktop capture) snapshots the topology before
pixel acquisition and re-enumerates afterwards.

- A monitor id that is not present returns `Error::MonitorNotFound`. This
  includes stale ids from before a disconnect and monitor-space rectangles
  that name a missing monitor.
- A monitor that moved, resized, changed DPI, connected, or disconnected
  during the capture returns `Error::DisplayTopologyChanged`; the frame is
  discarded rather than reported under stale metadata.
- Both errors are recoverable: call `enumerate_monitors()` again and retry.
  WGC/DXGI/GDI remain usable after the error (verified in Phase 3).

Backends no longer treat a closed monitor capture item as a window error: WGC
maps it to `MonitorNotFound`. DXGI refines native failures with the current
topology and prunes duplications for absent outputs.

### 16.3 Coordinate spaces

Every `Rect` keeps its `CoordinateSpace`:

- `WindowClient(id)` — client-local physical pixels;
- `Monitor(id)` — monitor-local physical pixels, translated by the monitor
  origin;
- `VirtualDesktop` — global physical pixels, negative origins allowed.

`capture_region` accepts all three (backend capability permitting) and reports
the absolute virtual-desktop origin in the returned frame. A region that is
not fully inside one monitor is rejected with `InvalidArgument`; use
`capture_virtual_desktop` for a multi-monitor frame. Phase 3 real tests verify
that the same physical rectangle expressed in all three spaces produces the
same origin and the same marked pixels.

---

## 17. API index

Crate root re-exports:

- `WgcBackend`, `DxgiBackend`, `GdiBackend`
- `WindowsCapture`, `BackendKind`
- `enumerate_monitors`
- `enumerate_windows`, `find_windows_by_pid`,
  `find_windows_by_title_exact`, `find_windows_by_title_fuzzy`,
  `select_unique_window`, `WindowLookupError`
- `handle_from_hwnd`, `hwnd_from_handle`, `window_id_from_hwnd`,
  `hwnd_from_window_id`
- `monotonic_now_ns`

Modules:

- `device` — internal D3D11 device and texture readback (public module for
  documentation, not intended as a stable API)
- `display` — monitor enumeration and id/handle helpers
- `dpi` — DPI awareness and logical/physical conversion
- `dxgi`, `gdi`, `wgc` — backends
- `image` — internal BGRA8 buffer type
- `manager` — backend selection
- `window` — enumeration, lookup, geometry
- `winerror` — HRESULT mapping and token checks

---

## 18. Phase 4: persistent capture, mailbox, and performance

Phase 4 adds a platform-neutral resident-capture layer in
`screenshot-feedback` plus a live-capture contract in `screenshot-core`.

### 18.1 Live capture contract (`screenshot-core`)

`LiveCaptureBackend: CaptureBackend` adds:

- `capture_live(LiveCaptureTarget) -> (Frame, CaptureTelemetry)`;
- `set_frame_wait(Duration)`.

`LiveCaptureTarget` is `Monitor(MonitorId)` or `Region(Rect)`.

`CaptureTelemetry` reports:

| Field | Meaning |
|---|---|
| `frame_wait` | time spent waiting for a newly delivered compositor frame |
| `buffer_copy` | GPU→CPU readback plus any crop copy time |
| `fresh_frame` | `false` when no new frame arrived and the backend returned its most recently delivered pixels |
| `native_session_created` | `true` only when this call created a new WGC session / DXGI duplication |

WGC and DXGI keep one native capture session/duplication per target across
calls. `set_frame_wait` changes only the wait for established sessions; the
first frame of a new native session may use a longer internal timeout. GDI has
no native session or frame wait; it accepts the setting and reports its whole
capture-call duration (topology checks, `BitBlt`, `GetDIBits`, frame
construction) as `buffer_copy`, because it has no separable readback stage.

WGC's callback-to-consumer frame channel is bounded to two frames. If the
consumer is behind, the newly arrived frame is closed immediately instead of
being queued, so a slow consumer cannot grow an unbounded internal queue.

### 18.2 Persistent session (`screenshot-feedback::CaptureSession`)

`CaptureSession::start(config, factory)` (or `start_with_sampler`) creates the
backend **on the capture thread**, initializes it, resolves the target, and
returns after the session is running. Initialization and target-resolution
failures are returned directly from `start`.

`CaptureSessionConfig`:

| Field | Default |
|---|---|
| `target` (`PrimaryMonitor`, `Monitor(id)`, `Region(rect)`) | `PrimaryMonitor` |
| `target_fps` | 30 |
| `frame_wait` | 5 ms |
| `mailbox` | 3 frames |
| `max_consecutive_errors` | 20 |
| `error_backoff` | 25 ms |
| `process_sample_interval` | 1 s |

`PrimaryMonitor` is re-resolved after a topology change, so the session can
survive a resolution change or monitor reconnect. An explicit `Monitor(id)`
that disappears stops the session with `Error::MonitorNotFound`. A `Region`
target is revalidated by the backend; repeated failures stop the session with
the backend's error.

Session status: `Starting`, `Running { target }`, `Stopped { reason }`, or
`Failed { error }`. `stop()` joins the capture thread and returns the final
`SessionSnapshot`; dropping the session also stops and joins it.

### 18.3 Mailbox and frame cache (`LatestFrameMailbox`)

The mailbox is a hard-bounded cache of recent frames. `MailboxConfig` has one
field, `max_frames` (default and hard default 3, zero rejected). Publishing
when full evicts the oldest frame and increments an overwrite counter, so
memory is bounded by `max_frames * frame_size` and a slow consumer can never
create a backlog.

Each `FrameRecord` stores:

- `frame: Arc<Frame>` (pixels + frame id, timestamp, monitor id, origin);
- `sequence` — strictly increasing mailbox sequence;
- `received_at_ns` — monotonic mailbox receive time;
- `captured_at_ns` — monotonic time at which the capture call started, stamped
  by the capture session before the backend call;
- `region: Rect` — the frame's absolute virtual-desktop area;
- `fresh` — whether the pixels came from a newly delivered compositor frame;
- `content_sequence` — publish sequence of the most recent fresh delivery at
  or before this record. Repeated publishes inherit it, which proves which
  compositor delivery produced their pixels even after the fresh record has
  been evicted from the bounded mailbox.

`latest()` returns the newest record; `snapshot()` returns oldest→newest;
`stats()` returns capacity, length, published/overwritten counts, and retained
and peak byte totals.

### 18.4 Performance tracking

`PerformanceTracker` records per successful frame:

- frame-wait time, full capture latency, buffer-copy time;
- fresh vs repeated pixels, mailbox overwrites, capture errors;
- topology events and recoveries, native-session creations;
- optional process CPU percent and memory bytes from a `ProcessSampler`.

Every metric keeps lifetime `count`/`avg`/`min`/`max` and a fixed
10,000-sample recent window for `median`/`P95`/`P99` (nearest-rank). Memory is
therefore bounded regardless of session duration. `PerformanceSnapshot::fps`
is published frames divided by session elapsed time. `frames_dropped()` is
mailbox overwrites plus capture errors.

Process sampling is platform-specific: the Windows real-desktop test supplies
`GetProcessTimes` + `GetProcessMemoryInfo` (private bytes) through the
`ProcessSampler` trait. A session with no sampler reports `None` for the CPU
and memory distributions.

### 18.5 Action events and feedback (`screenshot-feedback`)

The action-feedback loop is a Rust API in `screenshot-feedback`. It does not
execute input actions; an external executor performs the action and submits
`ActionCompleted` or `ActionFailed`.

```rust
use screenshot_feedback::{
    ActionCompleted, ActionFeedbackConfig, ActionFeedbackSession, ActionId, ActionKind,
};
use std::sync::Arc;
use std::time::Duration;

let feedback = ActionFeedbackSession::new(
    Arc::clone(session.mailbox()),
    ActionFeedbackConfig {
        new_frame_timeout: Duration::from_secs(2),
        ..Default::default()
    },
)?;

// The executor clicks, types, drags, or scrolls, then reports completion
// immediately with a unique action id.
let event = ActionCompleted::new(ActionId::new(42), ActionKind::Click)
    .with_target_region(region);
let result = feedback.submit_completed(event)?;

assert!(result.success);
println!(
    "action 42 -> frame {:?}, baseline {:?}, {:.1} ms",
    result.frame_id, result.baseline_frame_id, result.latency_ms
);
# Ok::<(), screenshot_feedback::FeedbackError>(())
```

`ActionCompleted` carries `action_id`, `action_type`, `completed_at_ns`,
optional `target_region` (virtual-desktop physical pixels), optional
`target_window_id` (checked by `FeedbackMode::Window`), and an optional
executor summary. `ActionFailed` carries `action_id`, `action_type`,
`error_code`, `error_message`, and `failed_at_ns`.

`ActionFeedback` carries `action_id`, `action_type`, `success`,
`action_result` (`Completed` or `Failed`), `frame: Option<Arc<Frame>>`,
`frame_id`, `frame_timestamp_ns`, `frame_received_at_ns`,
`frame_captured_at_ns`, `frame_region`, `baseline_frame_id`, `baseline_basis`,
`latency_ms`, `wait_duration_ms`, `event_to_frame_ms`, `feedback_mode`,
`freshness`, `capture_source`, optional `stability`, `deferred`, and `error`.

#### Baseline and newness rule

The baseline is the frame current when the action completed:

- when `completed_at_ns` is usable on the feedback process's monotonic clock
  (non-zero, not in the future, at most 60 s old), the baseline is the newest
  retained mailbox record received at or before that timestamp
  (`BaselineBasis::CompletionTimestamp`), and the capture barrier is exactly
  `completed_at_ns`;
- otherwise the baseline is the newest frame at event receipt
  (`BaselineBasis::ReceiptTime`), and the capture barrier is the receipt time.
  Such feedback is only "capture after request" synchronized and says so.

Every candidate must have a strictly greater mailbox publish `sequence`, a
strictly greater backend `frame_id`, and must not have been received before the
baseline. `ActionFeedbackConfig::freshness` then selects one of two rules:

| Policy | Additional rule | Use |
|---|---|---|
| `PostActionCapture` (default) | The frame's `captured_at_ns` must be at or after the capture barrier. Unchanged pixels are accepted. | The post-action screenshot required by an automation loop: a new capture happened after the action, even if the screen did not change. |
| `NewContent` | The frame's `content_sequence` must be strictly greater than the baseline's (a compositor delivery after the baseline). | Strict change detection on a static target. |

`PostActionCapture` is the anti-old-frame guard for the integration: a record
whose capture started before the action completed is rejected by its earlier
`captured_at_ns`, even if it is published afterwards. `NewContent` is the
stricter historical rule: WGC republishes the last delivered pixels with a new
frame id and timestamp when the target is static, and those records are
rejected.

When the timeout expires the result is `FeedbackError::Timeout` with the
baseline, last rejected candidate, and rejection reason. An old frame is never
returned as a success.

#### Modes, timeouts, failures, and deferred feedback

- `FeedbackMode::Full` returns the complete frame produced by the capture
  session (the full monitor for the default session).
- `FeedbackMode::Region` crops the returned frame to the action's
  `target_region`. The region must be in virtual-desktop physical pixels and
  fully contained in the frame; otherwise `RegionOutOfBounds` is returned.
- `new_frame_timeout` defaults to 2 s and is configurable. Expiry is
  `FeedbackError::Timeout`; there is no silent fallback.
- `submit_failed` returns `Ok(ActionFeedback { success: false, frame: None,
  error: Some(FeedbackError::ActionFailed { .. }), .. })` immediately. It never
  captures or fabricates a frame.
- `begin_deferred(event)` records the completion baseline and returns a
  `DeferredAction` ticket without blocking. `resolve(&ticket)` waits for a
  qualifying frame later. This is the mailbox/deferred mode: the capture
  session keeps running, and a record whose `captured_at_ns` proves the
  capture happened after completion is acceptable under the default policy
  even after the fresh record was evicted.

`latency_ms` measures action completion to the returned frame's mailbox
receive time; `wait_duration_ms` measures from the start of the feedback wait
(submission, or `resolve` for deferred feedback) to that frame.
`event_to_frame_ms` is present only when the event timestamp is usable on the
feedback clock. All timing uses monotonic clocks.

#### Optional stability detection

`StabilityConfig` (disabled by default) waits after the first verified new
frame until the selected region stops changing for `stable_duration`:

| Field | Default | Meaning |
|---|---|---|
| `enabled` | false | Opt in |
| `stable_duration` | 100 ms | Required unchanged time |
| `max_wait` | 1500 ms | Maximum stability wait |
| `poll_interval` | 5 ms | Comparison cadence |
| `region` | none (whole frame) | Virtual-desktop physical pixels |
| `changed_fraction_tolerance` | 0.0 | Allowed sampled-pixel change fraction |
| `sample_step` | 8 | Compare every Nth pixel in both axes |

A region change resets the stable clock. If `max_wait` expires first, the
newest verified post-action frame is returned with `StabilityReport { stable:
false, timed_out: true, .. }`; this is an explicit policy result, not a
successful stabilization and not an old frame. Stability runs on the consumer
side and never blocks the capture thread.

#### Concurrency rules

`ActionFeedbackSession` shares only the `Arc<LatestFrameMailbox>` and an
immutable configuration; it is safe to use from multiple threads. Each
submission captures its own baseline and keeps its own `action_id`. Concurrent
or overlapping actions do not serialize; both may receive the same frame
content if they complete close together. The feedback layer does not reorder
frames or invent per-action frames.

#### Not implemented

Smart (AI-driven) full-vs-region selection is out of scope; `Smart` is a later
phase. Window-targeted feedback (`FeedbackMode::Window`) returns full window
frames from a window-targeted capture session and validates the frame's window
identity; it does not crop arbitrary regions inside a window.
