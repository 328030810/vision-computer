# API Reference

Version 0.1.0. All coordinates are **physical pixels** with a top-left origin,
x right, y down, unless stated otherwise. Time is monotonic; wall-clock time is
used only for report timestamps.

## Crate map

```
screenshot-core      platform-independent data model + backend contracts
    ↑
screenshot-windows   WGC / DXGI / GDI implementations (depends on core)
    ↑
screenshot-feedback  persistent session, mailbox, metrics, ActionFeedback
    ↑
screenshot-benchmark benchmark library (uses core, feedback, windows)
    ↑
screenshot-cli       diagnostic/capture CLI (uses all of the above)
```

`probe/` is a Phase 0 diagnostic package excluded from the workspace.

---

# 1. `screenshot-core`

Platform-independent. No Windows API, no external dependencies,
`#![forbid(unsafe_code)]`.

## 1.1 Frames

```rust
pub struct FrameParams {
    pub frame_id: u64,
    pub width: u32,
    pub height: u32,
    pub stride: u32,
    pub pixel_format: PixelFormat,
    pub timestamp_ns: u64,
    pub monitor_id: MonitorId,
    pub origin_x: i32,
    pub origin_y: i32,
    pub capture_source: CaptureSource,
}

pub struct FrameBuffer { /* owned Vec<u8> */ }
impl FrameBuffer {
    pub fn new(bytes: Vec<u8>) -> Self;              // no copy
    pub fn zeroed(len: usize) -> Self;
    pub fn copy_from_slice(source: &[u8]) -> Self;   // explicit copy
    pub fn as_slice(&self) -> &[u8];
    pub fn len(&self) -> usize;
    pub fn is_empty(&self) -> bool;
    pub fn into_vec(self) -> Vec<u8>;
}

pub struct Frame { /* owned metadata + buffer */ }
impl Frame {
    pub fn new(params: FrameParams, data: FrameBuffer) -> Result<Self, Error>;
    pub fn params(&self) -> FrameParams;
    pub fn frame_id(&self) -> u64;
    pub fn width(&self) -> u32;
    pub fn height(&self) -> u32;
    pub fn stride(&self) -> u32;
    pub fn pixel_format(&self) -> PixelFormat;
    pub fn timestamp_ns(&self) -> u64;
    pub fn monitor_id(&self) -> MonitorId;
    pub fn origin_x(&self) -> i32;
    pub fn origin_y(&self) -> i32;
    pub fn capture_source(&self) -> CaptureSource;
    pub fn origin_rect(&self) -> Rect;
    pub fn pixel_count(&self) -> u64;
    pub fn row_bytes(&self) -> usize;
    pub fn row(&self, y: u32) -> Option<&[u8]>;      // padding-free row
    pub fn data(&self) -> &FrameBuffer;
    pub fn bytes(&self) -> &[u8];                    // includes padding
    pub fn into_data(self) -> FrameBuffer;
}
```

- `stride >= width * bytes_per_pixel` is enforced; buffer length must be at
  least `stride * height`. Trailing bytes are allowed.
- `Frame` is immutable after construction. `FrameBuffer` is intentionally not
  `Clone`; share frames with `Arc<Frame>` instead of copying multi-megabyte
  buffers.
- `CaptureSource`: `MonitorOutput`, `DesktopRegion`, `WindowSurface`,
  `VirtualDesktopComposite` (non-exhaustive). It describes what was captured,
  not which backend did it.

## 1.2 Geometry

```rust
pub enum CoordinateSpace {
    VirtualDesktop,
    Monitor(MonitorId),
    WindowClient(WindowId),
}

pub struct Rect {
    pub x: i32, pub y: i32,
    pub width: u32, pub height: u32,
    pub space: CoordinateSpace,
}
impl Rect {
    pub const fn new(x: i32, y: i32, width: u32, height: u32, space: CoordinateSpace) -> Self;
    pub const fn virtual_desktop(x: i32, y: i32, width: u32, height: u32) -> Self;
    pub const fn monitor(id: MonitorId, x: i32, y: i32, width: u32, height: u32) -> Self;
    pub const fn window_client(id: WindowId, x: i32, y: i32, width: u32, height: u32) -> Self;
    pub const fn is_empty(&self) -> bool;
    pub const fn area(&self) -> u64;
    pub const fn right(&self) -> i64;
    pub const fn bottom(&self) -> i64;
    pub fn contains(&self, x: i32, y: i32) -> bool;
    pub fn intersection(&self, other: &Rect) -> Option<Rect>;
}
```

Rectangles from different coordinate spaces never intersect. Capture APIs
reject empty rectangles. A monitor-local `Rect` is relative to that monitor's
top-left; a window-client `Rect` is relative to the client-area top-left.

## 1.3 Monitors

```rust
pub struct MonitorId(u64);  // MonitorId::VIRTUAL_DESKTOP = 0
impl MonitorId { pub const fn new(raw: u64) -> Self; pub const fn raw(self) -> u64; }

pub struct MonitorInfo {
    pub id: MonitorId,
    pub name: String,
    pub width: u32, pub height: u32,
    pub origin_x: i32, pub origin_y: i32,
    pub dpi_x: u32, pub dpi_y: u32,
    pub is_primary: bool,
}
impl MonitorInfo {
    pub fn bounds(&self) -> Rect;
    pub fn scale_x(&self) -> f32;  // dpi / 96
    pub fn scale_y(&self) -> f32;
}

pub fn virtual_desktop_bounds(monitors: &[MonitorInfo]) -> Option<Rect>;
```

`MonitorInfo` origins are virtual-desktop physical pixels and may be negative.
Monitor ids are backend-assigned; the Windows implementation uses `HMONITOR`
bit patterns.

## 1.4 Windows

```rust
pub struct WindowId(u64);
pub struct WindowHandle(u64);
pub struct WindowInfo {
    pub id: WindowId,
    pub handle: WindowHandle,
    pub process_id: u32,
    pub title: String,
    pub bounds: Rect,          // virtual-desktop physical pixels
    pub client_bounds: Rect,   // virtual-desktop physical pixels
    pub is_visible: bool,
    pub is_minimized: bool,
    pub monitor_id: Option<MonitorId>,
}

pub enum WindowCaptureMode { FullWindow, ClientArea }   // default FullWindow
pub struct WindowCaptureOptions {
    pub mode: WindowCaptureMode,
    pub allow_desktop_fallback: bool,                   // default false
}
```

`allow_desktop_fallback = true` permits a backend to crop the desktop when
native window capture is unavailable; the returned frame must then report
`CaptureSource::DesktopRegion`. The default forbids fallback.

## 1.5 Errors

```rust
pub enum Error {  // non-exhaustive
    BackendUnavailable { backend: &'static str, detail: String },
    PermissionDenied { operation: &'static str, detail: String },
    DeviceLost { backend: &'static str, detail: String },
    InvalidArgument { detail: String },
    Timeout { operation: &'static str, timeout: Duration },
    NotSupported { backend: &'static str, capability: &'static str },
    WindowNotFound { detail: String },
    MonitorNotFound { detail: String },
    DisplayTopologyChanged { detail: String },
    OperationFailed { backend: &'static str, operation: &'static str, detail: String },
}
```

Constructors (`Error::permission_denied`, `Error::not_supported`, …) are
provided. `Error` implements `Display + std::error::Error`. Callers should match
variants, not parse `detail` strings.

## 1.6 Backend contract

```rust
pub struct BackendCapabilities {
    pub monitor_enumeration: bool,
    pub screen_capture: bool,
    pub virtual_desktop_capture: bool,
    pub region_capture_virtual_desktop: bool,
    pub region_capture_monitor: bool,
    pub region_capture_window_client: bool,
    pub window_enumeration: bool,
    pub window_capture_full: bool,
    pub window_capture_client: bool,
    pub window_capture_by_handle: bool,
    pub hdr_pixel_formats: bool,
}
impl BackendCapabilities {
    pub const fn none() -> Self;
    pub const fn supports_region_space(&self, space: CoordinateSpace) -> bool;
    pub const fn supports_window_mode(&self, mode: WindowCaptureMode) -> bool;
    pub const fn supports_window_capture(&self) -> bool;
}

pub trait CaptureBackend {
    fn name(&self) -> &'static str;
    fn capabilities(&self) -> BackendCapabilities;
    fn initialize(&mut self) -> Result<(), Error>;
    fn enumerate_monitors(&mut self) -> Result<Vec<MonitorInfo>, Error>;
    fn capture_screen(&mut self, monitor_id: MonitorId) -> Result<Frame, Error>;
    fn capture_virtual_desktop(&mut self) -> Result<Frame, Error>;
    fn capture_region(&mut self, region: Rect) -> Result<Frame, Error>;
    fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error>;
    fn capture_window(&mut self, window_id: WindowId, options: WindowCaptureOptions)
        -> Result<Frame, Error>;
    fn capture_window_by_hwnd(&mut self, hwnd: WindowHandle, options: WindowCaptureOptions)
        -> Result<Frame, Error>;
    fn shutdown(&mut self) -> Result<(), Error>;
}
```

Semantics:

- `initialize` is idempotent; `shutdown` is idempotent and safe at any time.
- After shutdown, operations return `BackendUnavailable` until reinitialized.
- Unsupported operations return `NotSupported`; they are never emulated except
  the explicit, opt-in desktop-crop fallback described above.
- Every frame has a strictly increasing `frame_id` and monotonic
  `timestamp_ns`. Capture methods return the newest available content; a
  repeated delivery of old pixels is still metadata-distinguishable (the
  feedback layer enforces the stricter rule).
- `capture_virtual_desktop` composes real per-monitor captures; uncovered
  gaps are opaque black. If the topology changes mid-capture, the frame is
  discarded and `DisplayTopologyChanged` is returned.

## 1.7 Live capture

```rust
pub enum LiveCaptureTarget {
    Monitor(MonitorId),
    Region(Rect),
}

pub struct CaptureTelemetry {
    pub frame_wait: Duration,
    pub buffer_copy: Duration,
    pub fresh_frame: bool,
    pub native_session_created: bool,
}

pub trait LiveCaptureBackend: CaptureBackend {
    fn capture_live(&mut self, target: LiveCaptureTarget)
        -> Result<(Frame, CaptureTelemetry), Error>;
    fn set_frame_wait(&mut self, wait: Duration) -> Result<(), Error>;
}
```

`fresh_frame = false` means no new compositor frame arrived within the wait and
the backend returned its most recently delivered pixels. This is the newest
available content, not a fabricated frame. `native_session_created` proves that
a persistent session was reused rather than recreated per call.

---

# 2. `screenshot-windows`

Windows-only implementation. Requires an interactive logon token for real
capture.

## 2.1 Backend selection

```rust
pub enum BackendKind { Wgc, Dxgi, Gdi }
impl BackendKind {
    pub const fn name(self) -> &'static str;   // "wgc" | "dxgi" | "gdi"
}

pub struct WindowsCapture { /* one active backend */ }
impl WindowsCapture {
    pub fn new(preference: &[BackendKind]) -> Result<Self, Error>;
    pub fn new_auto() -> Result<Self, Error>;  // WGC, DXGI, GDI
    pub fn backend_kind(&self) -> BackendKind;
}
// implements CaptureBackend + LiveCaptureBackend
```

Selection happens once at construction: the first backend that initializes
wins. A later capture failure is returned to the caller and is **not** silently
retried on another backend, because backend changes alter semantics (window
capture support, occlusion behavior, provenance). If no backend initializes,
`BackendUnavailable` lists every native failure.

## 2.2 Direct backends

```rust
pub struct WgcBackend;   impl WgcBackend { pub fn new() -> Self; }
pub struct DxgiBackend;  impl DxgiBackend { pub fn new() -> Self; }
pub struct GdiBackend;   impl GdiBackend { pub fn new() -> Self; }
```

Each implements `CaptureBackend + LiveCaptureBackend + Default`.

| Capability | WGC | DXGI | GDI |
|---|:---:|:---:|:---:|
| Monitor enumeration | yes | yes | yes |
| Monitor / virtual-desktop capture | yes | yes | yes |
| Region: desktop / monitor | yes | yes | yes |
| Region: window client | yes | no | no |
| Window enumeration | yes | yes | yes |
| Window capture (full/client, HWND) | yes | no | no |
| HDR pixel formats | no (BGRA8 conversion) | no (BGRA8 conversion) | no |

GDI captures only visible desktop pixels; it cannot capture occluded or
minimized content and has no window semantics.

## 2.3 Monitor and window helpers

```rust
pub fn enumerate_monitors() -> Result<Vec<MonitorInfo>, Error>;

pub fn enumerate_windows() -> Result<Vec<WindowInfo>, Error>;
pub fn find_windows_by_pid(process_id: u32) -> Result<Vec<WindowInfo>, Error>;
pub fn find_windows_by_title_exact(title: &str) -> Result<Vec<WindowInfo>, Error>;
pub fn find_windows_by_title_fuzzy(needle: &str) -> Result<Vec<WindowInfo>, Error>;
pub fn window_info_by_handle(handle: WindowHandle) -> Result<WindowInfo, Error>;
pub fn select_unique_window(query: &str, candidates: Vec<WindowInfo>)
    -> Result<WindowInfo, WindowLookupError>;

pub enum WindowLookupError {
    NotFound { query: String },
    Ambiguous { query: String, candidates: Vec<WindowInfo> },
}

pub fn handle_from_hwnd(hwnd: isize) -> WindowHandle;
pub fn hwnd_from_handle(handle: WindowHandle) -> isize;
pub fn window_id_from_hwnd(hwnd: isize) -> WindowId;
pub fn hwnd_from_window_id(id: WindowId) -> isize;
```

Window ids and handles both carry the `HWND` bit pattern in this implementation.
Ambiguous lookups return candidates; the engine never chooses arbitrarily.

## 2.4 DPI

```rust
pub const DEFAULT_DPI: u32 = 96;
pub const STANDARD_SCALES: &[(u32, u32)];  // (percent, dpi)

pub enum DpiAwareness { Unaware, SystemAware, PerMonitorAware,
                        PerMonitorAwareV2, UnawareGdiScaled, Unknown(i32) }
pub fn dpi_awareness() -> DpiAwareness;
pub fn ensure_per_monitor_v2() -> Result<(), Error>;

pub fn dpi_for_window(hwnd: isize) -> u32;
pub fn dpi_for_monitor(hmonitor: isize) -> (u32, u32);
pub fn physical_to_logical(value: i32, dpi: u32) -> i32;
pub fn logical_to_physical(value: i32, dpi: u32) -> i32;
pub fn scale_factor(dpi: u32) -> f32;
pub fn physical_point_to_logical(x: i32, y: i32, dpi_x: u32, dpi_y: u32) -> (i32, i32);
pub fn logical_point_to_physical(x: i32, y: i32, dpi_x: u32, dpi_y: u32) -> (i32, i32);
pub fn physical_rect_to_logical(rect: Rect, dpi_x: u32, dpi_y: u32) -> Rect;
pub fn logical_rect_to_physical(rect: Rect, dpi_x: u32, dpi_y: u32) -> Rect;
```

`ensure_per_monitor_v2` must run before windows are created in the host
process. It succeeds if the context is already Per-Monitor-V2 and returns a
clear error for any other context.

## 2.5 Token checks

```rust
pub fn has_interactive_token() -> bool;  // advisory
pub fn is_network_logon() -> bool;       // advisory
pub fn monotonic_now_ns() -> u64;        // process-wide monotonic clock
```

The token checks inspect process token groups. The capture call remains
authoritative.

## 2.6 Example

```rust
use screenshot_core::{CaptureBackend, WindowCaptureMode, WindowCaptureOptions};
use screenshot_windows::{enumerate_windows, WindowsCapture};

let mut capture = WindowsCapture::new_auto()?;
let monitors = capture.enumerate_monitors()?;
let frame = capture.capture_screen(monitors[0].id)?;
println!("{}x{} {}", frame.width(), frame.height(), frame.pixel_format());

let windows = enumerate_windows()?;
if let Some(window) = windows.iter().find(|w| w.title.contains("Notepad")) {
    let client = capture.capture_window(
        window.id,
        WindowCaptureOptions { mode: WindowCaptureMode::ClientArea, ..Default::default() },
    )?;
    println!("client {}x{}", client.width(), client.height());
}
# Ok::<(), screenshot_core::Error>(())
```

---

# 3. `screenshot-feedback`

Platform-neutral (`#![forbid(unsafe_code)]`), depends only on
`screenshot-core`.

## 3.1 Capture session

```rust
pub enum SessionTarget {
    PrimaryMonitor,
    Monitor(MonitorId),
    Region(Rect),
}

pub struct CaptureSessionConfig {
    pub target: SessionTarget,
    pub target_fps: u32,                 // default 30
    pub frame_wait: Duration,            // default 5 ms
    pub mailbox: MailboxConfig,          // default 3 frames
    pub max_consecutive_errors: u32,     // default 20
    pub error_backoff: Duration,         // default 25 ms
    pub process_sample_interval: Duration, // default 1 s
}
impl CaptureSessionConfig { pub fn validate(&self) -> Result<(), Error>; }

pub enum SessionState {
    Starting,
    Running { target: LiveCaptureTarget },
    Stopped { reason: StopReason },
    Failed { error: Error },
}

pub struct SessionSnapshot {
    pub state: SessionState,
    pub backend: Option<&'static str>,
    pub last_error: Option<Error>,
    pub performance: PerformanceSnapshot,
    pub mailbox: MailboxStats,
}

pub struct CaptureSession { /* dedicated capture thread */ }
impl CaptureSession {
    pub fn start<B, F>(config: CaptureSessionConfig, factory: F) -> Result<Self, Error>
    where B: LiveCaptureBackend + 'static, F: FnOnce() -> Result<B, Error> + Send + 'static;
    pub fn start_with_sampler<B, F>(config: CaptureSessionConfig, factory: F,
        sampler: Option<Box<dyn ProcessSampler>>) -> Result<Self, Error>
    where B: LiveCaptureBackend + 'static, F: FnOnce() -> Result<B, Error> + Send + 'static;
    pub fn stop(&mut self) -> SessionSnapshot;
    pub fn snapshot(&self) -> SessionSnapshot;
    pub fn mailbox(&self) -> &Arc<LatestFrameMailbox>;
    pub fn is_running(&self) -> bool;
}
```

`start` returns after backend initialization and target resolution. Backend
creation and use happen on the capture thread; the backend never crosses
threads. Capture failures are retried with backoff; topology errors
re-enumerate the display and resume (or stop for a vanished explicit monitor).
Dropping the session stops and joins the capture thread.

## 3.2 Mailbox

```rust
pub const DEFAULT_MAILBOX_CAPACITY: usize = 3;

pub struct MailboxConfig { pub max_frames: usize }
pub struct FrameRecord {
    pub frame: Arc<Frame>,
    pub sequence: u64,
    pub received_at_ns: u64,
    pub region: Rect,
    pub fresh: bool,
    pub content_sequence: u64,
}
pub struct MailboxStats {
    pub capacity: usize, pub len: usize,
    pub published: u64, pub overwritten: u64,
    pub total_bytes: usize, pub max_total_bytes: usize,
}

pub struct LatestFrameMailbox { /* Mutex<VecDeque<FrameRecord>> */ }
impl LatestFrameMailbox {
    pub fn new(config: MailboxConfig) -> Result<Self, Error>;
    pub fn publish(&self, frame: Arc<Frame>, region: Rect, fresh: bool) -> PublishOutcome;
    pub fn latest(&self) -> Option<FrameRecord>;
    pub fn snapshot(&self) -> Vec<FrameRecord>;
    pub fn len(&self) -> usize;
    pub fn is_empty(&self) -> bool;
    pub fn capacity(&self) -> usize;
    pub fn total_bytes(&self) -> usize;
    pub fn stats(&self) -> MailboxStats;
}
```

The mailbox is hard-bounded. Publishing when full evicts the oldest frame and
never blocks or grows. `content_sequence` is the publish sequence of the most
recent **fresh** compositor delivery; repeated publishes inherit it. This is
the provenance that lets feedback reject old pixels republished with new frame
ids.

## 3.3 Metrics

```rust
pub struct DistributionSummary {
    pub count: u64,
    pub avg: f64, pub median: f64, pub p95: f64, pub p99: f64,
    pub min: f64, pub max: f64,
}

pub struct FrameTiming {
    pub frame_wait: Duration,
    pub capture_latency: Duration,
    pub buffer_copy: Duration,
    pub fresh: bool,
    pub overwritten: bool,
    pub native_session_created: bool,
}

pub struct PerformanceSnapshot {
    pub elapsed: Duration,
    pub frames_captured: u64, pub frames_published: u64,
    pub fresh_frames: u64, pub frames_overwritten: u64,
    pub capture_errors: u64, pub topology_events: u64, pub recoveries: u64,
    pub native_sessions_created: u64, pub frame_wait_configured: bool,
    pub process_sample_errors: u64,
    pub fps: f64,
    pub frame_wait_ns: DistributionSummary,
    pub capture_latency_ns: DistributionSummary,
    pub buffer_copy_ns: DistributionSummary,
    pub cpu_percent: Option<DistributionSummary>,
    pub memory_bytes: Option<DistributionSummary>,
}
impl PerformanceSnapshot { pub fn frames_dropped(&self) -> u64; }

pub struct PerformanceTracker;
impl PerformanceTracker {
    pub fn new() -> Self;
    pub fn record_frame(&mut self, timing: FrameTiming);
    pub fn record_capture_error(&mut self);
    pub fn record_topology_event(&mut self);
    pub fn record_recovery(&mut self);
    pub fn record_process(&mut self, sample: ProcessSample);
    pub fn record_process_error(&mut self);
    pub fn snapshot(&self) -> PerformanceSnapshot;
}
```

Percentiles use the nearest-rank method over the most recent
`RECENT_SAMPLE_CAPACITY` (10,000) samples; lifetime accumulators stay bounded
in memory. Durations are nanoseconds; CPU is percent of one logical CPU; memory
is bytes.

## 3.4 Process sampling

```rust
pub struct ProcessSample { pub cpu_percent: f64, pub memory_bytes: u64 }
pub trait ProcessSampler: Send {
    fn sample(&mut self) -> Result<ProcessSample, Error>;
}
```

The session counts sampler errors; it never stops capture because sampling
failed.

## 3.5 Action events

```rust
pub struct ActionId(u64);
impl ActionId { pub const fn new(raw: u64) -> Self; pub const fn raw(self) -> u64; }

pub enum ActionKind { Click, Type, Drag, Scroll, Other }  // non-exhaustive

pub struct ActionCompleted {
    pub action_id: ActionId,
    pub action_type: ActionKind,
    pub completed_at_ns: u64,
    pub target_region: Option<Rect>,       // virtual-desktop physical pixels
    pub target_window_id: Option<WindowId>,
    pub result_summary: Option<String>,
}
impl ActionCompleted {
    pub fn new(action_id: ActionId, action_type: ActionKind) -> Self;
    pub fn at(action_id: ActionId, action_type: ActionKind, completed_at_ns: u64) -> Self;
    pub fn with_target_region(self, region: Rect) -> Self;
    pub fn with_target_window(self, window_id: WindowId) -> Self;
    pub fn with_summary(self, summary: impl Into<String>) -> Self;
}

pub struct ActionFailed {
    pub action_id: ActionId,
    pub action_type: ActionKind,
    pub error_code: String,
    pub error_message: String,
    pub failed_at_ns: u64,
}
impl ActionFailed {
    pub fn new(action_id: ActionId, action_type: ActionKind,
               error_code: impl Into<String>, error_message: impl Into<String>) -> Self;
    pub fn at(action_id: ActionId, action_type: ActionKind,
              error_code: impl Into<String>, error_message: impl Into<String>,
              failed_at_ns: u64) -> Self;
}
```

`ActionCompleted::new` uses `screenshot_feedback::monotonic_now_ns()`, the same
process clock as the mailbox. Timestamps from another process's clock cannot be
compared and cause a receipt-time baseline.

## 3.6 Feedback session

```rust
pub enum FeedbackMode { Full, Region }  // default Full

pub struct ActionFeedbackConfig {
    pub new_frame_timeout: Duration,  // default 2 s
    pub poll_interval: Duration,      // default 2 ms
    pub mode: FeedbackMode,
    pub stability: StabilityConfig,
}
impl ActionFeedbackConfig { pub fn validate(&self) -> Result<(), FeedbackError>; }

pub struct ActionFeedbackSession;
impl ActionFeedbackSession {
    pub fn new(mailbox: Arc<LatestFrameMailbox>, config: ActionFeedbackConfig)
        -> Result<Self, FeedbackError>;
    pub fn config(&self) -> &ActionFeedbackConfig;
    pub fn mailbox(&self) -> &Arc<LatestFrameMailbox>;
    pub fn submit_completed(&self, event: ActionCompleted)
        -> Result<ActionFeedback, FeedbackError>;
    pub fn submit_failed(&self, event: ActionFailed) -> ActionFeedback;
    pub fn begin_deferred(&self, event: ActionCompleted)
        -> Result<DeferredAction, FeedbackError>;
    pub fn resolve(&self, deferred: &DeferredAction)
        -> Result<ActionFeedback, FeedbackError>;
}

pub struct ActionFeedback {
    pub action_id: ActionId,
    pub action_type: ActionKind,
    pub success: bool,
    pub action_result: ActionOutcome,
    pub frame: Option<Arc<Frame>>,
    pub frame_id: Option<u64>,
    pub frame_timestamp_ns: Option<u64>,
    pub frame_received_at_ns: Option<u64>,
    pub frame_region: Option<Rect>,
    pub baseline_frame_id: Option<u64>,
    pub baseline_basis: BaselineBasis,
    pub latency_ms: f64,
    pub wait_duration_ms: f64,
    pub event_to_frame_ms: Option<f64>,
    pub feedback_mode: FeedbackMode,
    pub capture_source: Option<CaptureSource>,
    pub stability: Option<StabilityReport>,
    pub deferred: bool,
    pub error: Option<FeedbackError>,
}

pub enum ActionOutcome {  // non-exhaustive
    Completed { summary: Option<String> },
    Failed { error_code: String, error_message: String, failed_at_ns: u64 },
}
```

### Feedback errors

`FeedbackError` (non-exhaustive) includes:

- `InvalidArgument { detail }`
- `Timeout { action_id, timeout, baseline_frame_id, baseline_basis,
  last_candidate_frame_id, last_rejected }`
- `StaleFrame { action_id, baseline_frame_id, candidate_frame_id, reason }`
- `RegionOutOfBounds { action_id, ... }`
- `ActionFailed { ... }`
- configuration errors delegated from stability

Timeout and stale-frame results are distinct: "nothing new happened" is not
reported as success, and a failed action is not reported as a capture timeout.

### Strict newness rule

`FrameBaseline::validate(&record)` requires all of:

1. `record.sequence > baseline.sequence` (publish order)
2. `record.frame_id() > baseline.frame_id` (backend frame id)
3. `record.content_sequence > baseline.content_sequence` (compositor content)
4. `record.received_at_ns >= baseline.received_at_ns`

Rule 3 rejects WGC/DXGI republication of pre-action pixels on a static target.
`wait_for_new_frame` ignores rejected candidates and keeps waiting; a final
validation before returning maps any failure to `StaleFrame`. There is no path
that returns an old frame as success.

### Baselines

```rust
pub const MAX_COMPLETION_AGE_NS: u64 = 60_000_000_000;

pub enum BaselineBasis { CompletionTimestamp, ReceiptTime }

pub struct FrameBaseline {
    pub frame_id: Option<u64>,
    pub sequence: Option<u64>,
    pub content_sequence: Option<u64>,
    pub received_at_ns: Option<u64>,
    pub basis: BaselineBasis,
}
impl FrameBaseline {
    pub fn capture(mailbox: &LatestFrameMailbox) -> Self;
    pub fn capture_at(mailbox: &LatestFrameMailbox, completed_at_ns: u64) -> Self;
    pub fn from_record(record: Option<&FrameRecord>) -> Self;
    pub fn is_empty(&self) -> bool;
    pub fn validate(&self, candidate: &FrameRecord) -> Result<(), StaleFrameReason>;
}

pub enum StaleFrameReason {  // non-exhaustive
    PublishNotNewer { baseline: u64, candidate: u64 },
    FrameIdNotNewer { baseline: u64, candidate: u64 },
    ContentNotNewer { baseline: u64, candidate: u64 },
    ReceivedBeforeBaseline { baseline_ns: u64, candidate_ns: u64 },
}
```

A completion timestamp is usable only when non-zero, not in the future on the
local monotonic clock, and at most 60 s old. Otherwise the baseline is the
newest frame at receipt, explicitly reported as `ReceiptTime` ("capture after
request").

### Modes

- `Full` returns `Arc::clone` of the session frame.
- `Region` requires `event.target_region` in `CoordinateSpace::VirtualDesktop`,
  fully contained in the frame. It copies only the requested rows, preserving
  frame id, timestamp, monitor, and provenance. Invalid/out-of-bounds regions
  are errors, never silent clipping.
- Deferred mode: `begin_deferred` records the baseline without blocking;
  `resolve` performs the wait later. Content that arrived while deferred is
  returned immediately when it passes the rule.

### Stability

```rust
pub struct StabilityConfig {
    pub enabled: bool,                        // default false
    pub stable_duration: Duration,            // default 100 ms
    pub max_wait: Duration,                   // default 1500 ms
    pub poll_interval: Duration,              // default 5 ms
    pub region: Option<Rect>,                 // default whole frame
    pub changed_fraction_tolerance: f64,      // default 0.0
    pub sample_step: usize,                   // default 8
}

pub struct PixelDiff {
    pub sampled_pixels: u64,
    pub changed_pixels: u64,
    pub geometry_changed: bool,
}
impl PixelDiff { pub fn changed_fraction(&self) -> f64; }

pub struct StabilityReport {
    pub stable: bool,
    pub timed_out: bool,
    pub elapsed: Duration,
    pub stable_for: Duration,
    pub comparisons: u64,
    pub last_changed_fraction: f64,
    pub region: Option<Rect>,
}

pub fn compare_frames(a: &Frame, b: &Frame, region: Option<Rect>, sample_step: usize)
    -> Result<PixelDiff, StabilityError>;
```

Stability runs on the consumer side; it never blocks the capture thread.
`max_wait` expiry returns the newest verified post-action frame with
`stable = false, timed_out = true` rather than claiming stabilization.

### Example

```rust
use screenshot_feedback::{
    ActionCompleted, ActionFeedbackConfig, ActionFeedbackSession, ActionId, ActionKind,
    LatestFrameMailbox, MailboxConfig, StabilityConfig,
};
use std::sync::Arc;
use std::time::Duration;

let mailbox = Arc::new(LatestFrameMailbox::new(MailboxConfig::default())?);
let session = ActionFeedbackSession::new(
    Arc::clone(&mailbox),
    ActionFeedbackConfig {
        new_frame_timeout: Duration::from_secs(2),
        stability: StabilityConfig { enabled: true, ..Default::default() },
        ..Default::default()
    },
)?;

let event = ActionCompleted::new(ActionId::new(1001), ActionKind::Click);
match session.submit_completed(event) {
    Ok(feedback) => {
        assert!(feedback.success);
        assert!(feedback.frame_id > feedback.baseline_frame_id);
        println!("frame {} latency {:.2} ms", feedback.frame_id.unwrap(), feedback.latency_ms);
    }
    Err(error) => println!("no verified post-action frame: {error}"),
}
# Ok::<(), screenshot_feedback::FeedbackError>(())
```

---

# 4. `screenshot-benchmark`

Library + `screenshot-benchmark` binary.

## 4.1 Running

```rust
pub struct BenchmarkConfig {
    pub duration: Duration,                     // default 5 s
    pub target_fps: u32,                        // default 30
    pub frame_wait: Duration,                   // default 5 ms
    pub process_sample_interval: Duration,      // default 500 ms
}
impl BenchmarkConfig { pub fn validate(&self) -> Result<(), screenshot_core::Error>; }

pub fn run_benchmark(config: &BenchmarkConfig) -> BenchmarkReport;          // WGC, DXGI, GDI
pub fn run_backends(kinds: &[BackendKind], config: &BenchmarkConfig) -> BenchmarkReport;
pub fn benchmark_backend(kind: BackendKind, config: &BenchmarkConfig) -> BackendBenchmark;
```

`run_benchmark` collects the environment before starting capture, then runs one
real `CaptureSession` per backend for `duration`. A backend that cannot
initialize is `Unavailable`; one that fails or produces no frames is `Failed`.
No statistics are fabricated.

## 4.2 Report

```rust
pub enum BenchmarkStatus { Completed, Unavailable, Failed }

pub struct Dist {
    pub samples: u64,
    pub avg: f64, pub median: f64, pub p95: f64, pub p99: f64,
    pub min: f64, pub max: f64,
}
pub struct MemoryStats { pub samples: u64, pub avg_mib: f64, pub max_mib: f64 }

pub struct BackendBenchmark {
    pub backend: &'static str,
    pub status: BenchmarkStatus,
    pub error: Option<String>,
    pub measured_secs: f64,
    pub frames_captured: u64,
    pub fresh_frames: u64,
    pub dropped_frames: u64,
    pub fps: f64,
    pub latency: Dist,
    pub frame_wait: Dist,
    pub buffer_copy: Dist,
    pub cpu_percent: Option<Dist>,
    pub memory: Option<MemoryStats>,
}

pub struct BenchmarkReport {
    pub tool_version: String,
    pub generated_at_unix_ms: u64,
    pub requested_duration_secs: f64,
    pub target_fps: u32,
    pub environment: EnvironmentInfo,
    pub backends: Vec<BackendBenchmark>,
}
impl BenchmarkReport { pub fn any_completed(&self) -> bool; }

pub fn to_json(report: &BenchmarkReport) -> String;
pub fn render_table(report: &BenchmarkReport) -> String;
```

`Dist` values are milliseconds for latency/frame-wait/buffer-copy and percent
for CPU. JSON keys are `*_ms` for durations and `*_percent` for CPU, and memory
is in MiB.

`dropped_frames` is mailbox overwrites plus capture errors. In a benchmark
there is no consumer, so overwrites are expected; it measures backpressure, not
compositor frame loss. `fresh_frames` counts frames whose pixels came from a
new compositor delivery.

## 4.3 Environment

```rust
pub struct MonitorSummary {
    pub name: String,
    pub width: u32, pub height: u32,
    pub origin_x: i32, pub origin_y: i32,
    pub dpi_x: u32, pub dpi_y: u32,
    pub scale: f32,
    pub is_primary: bool,
}

pub struct EnvironmentInfo {
    pub os_version: String,
    pub windows_build: Option<String>,
    pub architecture: String,
    pub processor: String,
    pub logical_processors: usize,
    pub gpus: Vec<String>,
    pub gpu_error: Option<String>,
    pub monitors: Vec<MonitorSummary>,
    pub monitor_error: Option<String>,
}

pub fn collect_environment() -> EnvironmentInfo;
```

`collect_environment` never fails; each unavailable value carries its own error
string. Windows 11 builds (>= 22000) are named Windows 11 even though the
registry still reports `ProductName = "Windows 10 ..."`. GPU names come from
DXGI hardware adapters.

`WindowsProcessSampler` implements `ProcessSampler` using `GetProcessTimes` and
`GetProcessMemoryInfo` (working set).

---

# 5. `screenshot-cli`

Binary only. See [USER_GUIDE.md](USER_GUIDE.md) for full usage.

| Command | Purpose |
|---|---|
| `info [--json]` | OS, token, DPI, monitors, GPU, backend capabilities |
| `monitors [--json]` | Monitor geometry and scale |
| `windows [--json] [--visible]` | Top-level windows |
| `capture [target] [--output] [--format] [--backend] [--json]` | BMP/PNG capture |
| `benchmark [--duration] [--backend] [--fps] [--frame-wait-ms] [--json]` | Backend measurements |
| `doctor [--json]` | Environment checks + one real capture per backend |

Exit codes: `0` success/healthy, `1` runtime failure or unhealthy
doctor/benchmark, `2` usage error.

The CLI contains no capture implementation of its own; it calls
`screenshot-windows` and `screenshot-feedback` through the public APIs. The only
self-contained logic is argument parsing, BMP/PNG encoding, and JSON/table
presentation.

---

# 6. Threading and ownership

- `FrameBuffer` owns its allocation and is not `Clone`. `Frame` is immutable.
- The mailbox shares frames as `Arc<Frame>`; holding a record does not copy
  pixels.
- `CaptureSession` owns the backend on its own thread. Consumers only touch the
  mailbox.
- `ActionFeedbackSession` is `Send + Sync` and holds only an `Arc` mailbox plus
  immutable configuration. Concurrent actions keep independent `action_id`s and
  baselines; overlapping actions may receive the same frame content.
- Mailbox memory is bounded by `max_frames * frame_size`. Capture performance
  history is bounded by `RECENT_SAMPLE_CAPACITY` per metric.

# 7. Error and honesty rules

- No capture API returns a frame it did not obtain from the real backend.
- Unsupported operations return `NotSupported`; they are not emulated (the only
  exception is the explicit `allow_desktop_fallback` window-capture option,
  which reports `CaptureSource::DesktopRegion`).
- Feedback never returns a frame that is not strictly newer than its baseline.
- Timeouts and action failures are explicit; success is never synthesized.
- Diagnostics and benchmark reports mark unavailable values/backends with their
  native error text.

# 8. Version

All crates share `version = "0.1.0"` from `[workspace.package]`. Public APIs
marked `#[non_exhaustive]` (errors, action kinds, capture source, statuses) may
gain variants in a compatible minor release; exhaustive matching should include
a wildcard arm.
