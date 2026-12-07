//! PyO3 extension module for the VC screenshot engine.
//!
//! This crate is the native half of the `vc_screenshot` Python package. It
//! keeps the Python surface deliberately small and owned:
//!
//! * Python never sees a backend object, COM object, or raw pointer.
//! * Frames are immutable `Arc<Frame>` handles; `Frame.to_bytes()` copies the
//!   owned buffer into `bytes`. Zero-copy views are intentionally not exposed
//!   in Phase 2.
//! * Every blocking operation (session start/stop, frame waits, action waits)
//!   releases the GIL through [`Python::detach`].
//! * Action completion events are stamped here, inside Rust, with the same
//!   monotonic clock used by the capture mailbox. Python cannot supply a
//!   wall-clock timestamp.
//!
//! The public Python API lives in `python/vc_screenshot/__init__.py`; the
//! underscore module is an implementation detail.

use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyNotImplementedError, PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use screenshot_core::{
    CaptureSource, Error, Frame, LiveCaptureTarget, MonitorId, PixelFormat, Rect, WindowId,
    WindowInfo,
};
use screenshot_feedback::{
    ActionCompleted, ActionFeedback, ActionFeedbackConfig, ActionFeedbackSession, ActionId,
    ActionKind, CaptureSession as RustCaptureSession, CaptureSessionConfig, DeferredAction,
    FeedbackError, FeedbackMode, FrameRecord, FreshnessPolicy, LatestFrameMailbox, MailboxConfig,
    SessionState, SessionTarget, WindowSessionTarget,
};
use screenshot_windows::{window_id_from_hwnd, BackendKind, WindowsCapture};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, Weak};
use std::time::{Duration, Instant};

// ---------------------------------------------------------------------------
// Python exceptions
// ---------------------------------------------------------------------------

create_exception!(
    _native,
    ScreenshotError,
    PyException,
    "Base class for VC screenshot engine errors."
);
create_exception!(
    _native,
    CaptureError,
    ScreenshotError,
    "A capture backend or capture session failed."
);
create_exception!(
    _native,
    WindowError,
    ScreenshotError,
    "A window could not be resolved, captured, or proven unchanged."
);
create_exception!(
    _native,
    FrameTimeoutError,
    ScreenshotError,
    "A frame or action-feedback wait timed out."
);

fn map_core_error(error: Error) -> PyErr {
    match &error {
        Error::InvalidArgument { .. } => PyValueError::new_err(error.to_string()),
        Error::PermissionDenied { .. } => PyPermissionError::new_err(error.to_string()),
        Error::NotSupported { .. } => PyNotImplementedError::new_err(error.to_string()),
        Error::WindowNotFound { .. }
        | Error::WindowIdentityChanged { .. }
        | Error::WindowMinimized { .. } => WindowError::new_err(error.to_string()),
        // BackendUnavailable, DeviceLost, OperationFailed, Timeout,
        // MonitorNotFound, DisplayTopologyChanged.
        _ => CaptureError::new_err(error.to_string()),
    }
}

fn map_feedback_error(error: FeedbackError) -> PyErr {
    match &error {
        FeedbackError::InvalidArgument { .. } => PyValueError::new_err(error.to_string()),
        FeedbackError::Timeout { .. } => FrameTimeoutError::new_err(error.to_string()),
        FeedbackError::WindowMismatch { .. } | FeedbackError::WindowFrameMismatch { .. } => {
            WindowError::new_err(error.to_string())
        }
        // StaleFrame, RegionOutOfBounds, ActionFailed.
        _ => CaptureError::new_err(error.to_string()),
    }
}

// ---------------------------------------------------------------------------
// Options
// ---------------------------------------------------------------------------

const ENGINE_OPTION_KEYS: &[&str] = &["backend"];
const SESSION_OPTION_KEYS: &[&str] = &[
    "target_fps",
    "frame_wait_ms",
    "mailbox_max_frames",
    "monitor_id",
    "allow_desktop_fallback",
    "feedback_timeout_ms",
    "freshness",
    "first_frame_timeout_ms",
];

#[derive(Debug, Clone)]
struct SessionOptions {
    target_fps: u32,
    frame_wait: Duration,
    mailbox_max_frames: usize,
    monitor_id: Option<u64>,
    allow_desktop_fallback: bool,
    feedback_timeout: Duration,
    freshness: FreshnessPolicy,
    first_frame_timeout: Duration,
}

impl Default for SessionOptions {
    fn default() -> Self {
        Self {
            target_fps: 30,
            frame_wait: Duration::from_millis(5),
            mailbox_max_frames: screenshot_feedback::DEFAULT_MAILBOX_CAPACITY,
            monitor_id: None,
            allow_desktop_fallback: false,
            feedback_timeout: Duration::from_secs(2),
            freshness: FreshnessPolicy::PostActionCapture,
            first_frame_timeout: Duration::from_secs(3),
        }
    }
}

fn default_backend_preference() -> Vec<BackendKind> {
    vec![BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi]
}

fn parse_backend_preference(name: &str) -> Result<Vec<BackendKind>, String> {
    match name {
        "auto" => Ok(default_backend_preference()),
        "wgc" => Ok(vec![BackendKind::Wgc]),
        "dxgi" => Ok(vec![BackendKind::Dxgi]),
        "gdi" => Ok(vec![BackendKind::Gdi]),
        other => Err(format!(
            "unknown backend '{other}'; expected 'auto', 'wgc', 'dxgi', or 'gdi'"
        )),
    }
}

fn parse_window_mode(name: &str) -> Result<screenshot_core::WindowCaptureMode, String> {
    use screenshot_core::WindowCaptureMode;
    match name {
        "client_area" | "client" | "clientarea" => Ok(WindowCaptureMode::ClientArea),
        "full_window" | "full" | "window" | "fullwindow" => Ok(WindowCaptureMode::FullWindow),
        other => Err(format!(
            "unknown window mode '{other}'; expected 'client_area' or 'full_window'"
        )),
    }
}

fn parse_freshness(name: &str) -> Result<FreshnessPolicy, String> {
    match name {
        "post_action_capture" | "post_action" => Ok(FreshnessPolicy::PostActionCapture),
        "new_content" | "newcontent" => Ok(FreshnessPolicy::NewContent),
        other => Err(format!(
            "unknown freshness policy '{other}'; expected 'post_action_capture' or 'new_content'"
        )),
    }
}

fn ensure_known_keys(
    dict: &Bound<'_, PyDict>,
    allowed: &[&str],
    context: &str,
) -> PyResult<()> {
    for (key, _value) in dict.iter() {
        let key = key.extract::<String>().map_err(|_| {
            PyValueError::new_err(format!("{context} option keys must be strings"))
        })?;
        if !allowed.contains(&key.as_str()) {
            return Err(PyValueError::new_err(format!(
                "unknown {context} option '{key}'; allowed options: {}",
                allowed.join(", ")
            )));
        }
    }
    Ok(())
}

fn opt_u64(dict: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<u64>> {
    match dict.get_item(key)? {
        Some(value) => value.extract::<u64>().map(Some).map_err(|_| {
            PyValueError::new_err(format!("option '{key}' must be a non-negative integer"))
        }),
        None => Ok(None),
    }
}

fn opt_f64(dict: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<f64>> {
    match dict.get_item(key)? {
        Some(value) => value.extract::<f64>().map(Some).map_err(|_| {
            PyValueError::new_err(format!("option '{key}' must be a number"))
        }),
        None => Ok(None),
    }
}

fn opt_bool(dict: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<bool>> {
    match dict.get_item(key)? {
        Some(value) => value
            .extract::<bool>()
            .map(Some)
            .map_err(|_| PyValueError::new_err(format!("option '{key}' must be a bool"))),
        None => Ok(None),
    }
}

fn opt_string(dict: &Bound<'_, PyDict>, key: &str) -> PyResult<Option<String>> {
    match dict.get_item(key)? {
        Some(value) => value
            .extract::<String>()
            .map(Some)
            .map_err(|_| PyValueError::new_err(format!("option '{key}' must be a string"))),
        None => Ok(None),
    }
}

fn parse_engine_options(dict: &Bound<'_, PyDict>) -> PyResult<Vec<BackendKind>> {
    ensure_known_keys(dict, ENGINE_OPTION_KEYS, "engine")?;
    let backend = opt_string(dict, "backend")?.unwrap_or_else(|| "auto".to_string());
    parse_backend_preference(&backend).map_err(PyValueError::new_err)
}

fn parse_session_options(dict: &Bound<'_, PyDict>) -> PyResult<SessionOptions> {
    ensure_known_keys(dict, SESSION_OPTION_KEYS, "capture")?;
    let mut options = SessionOptions::default();

    if let Some(target_fps) = opt_u64(dict, "target_fps")? {
        options.target_fps = u32::try_from(target_fps)
            .map_err(|_| PyValueError::new_err("option 'target_fps' is too large"))?;
        if options.target_fps == 0 {
            return Err(PyValueError::new_err(
                "option 'target_fps' must be at least 1",
            ));
        }
    }
    if let Some(frame_wait_ms) = opt_f64(dict, "frame_wait_ms")? {
        if !frame_wait_ms.is_finite() || frame_wait_ms < 0.0 {
            return Err(PyValueError::new_err(
                "option 'frame_wait_ms' must be a finite non-negative number",
            ));
        }
        options.frame_wait = Duration::from_secs_f64(frame_wait_ms / 1000.0);
    }
    if let Some(max_frames) = opt_u64(dict, "mailbox_max_frames")? {
        options.mailbox_max_frames = usize::try_from(max_frames)
            .map_err(|_| PyValueError::new_err("option 'mailbox_max_frames' is too large"))?;
        if options.mailbox_max_frames == 0 {
            return Err(PyValueError::new_err(
                "option 'mailbox_max_frames' must be at least 1",
            ));
        }
    }
    if let Some(monitor_id) = opt_u64(dict, "monitor_id")? {
        options.monitor_id = Some(monitor_id);
    }
    if let Some(allow) = opt_bool(dict, "allow_desktop_fallback")? {
        options.allow_desktop_fallback = allow;
    }
    if let Some(timeout_ms) = opt_u64(dict, "feedback_timeout_ms")? {
        options.feedback_timeout = Duration::from_millis(timeout_ms);
    }
    if let Some(freshness) = opt_string(dict, "freshness")? {
        options.freshness = parse_freshness(&freshness).map_err(PyValueError::new_err)?;
    }
    if let Some(timeout_ms) = opt_u64(dict, "first_frame_timeout_ms")? {
        options.first_frame_timeout = Duration::from_millis(timeout_ms);
    }

    Ok(options)
}

fn parse_session_options_arg(options: Option<&Bound<'_, PyAny>>) -> PyResult<SessionOptions> {
    match options {
        Some(options) => {
            let dict = options.cast::<PyDict>().map_err(|_| {
                PyValueError::new_err("capture options must be a dict or None")
            })?;
            parse_session_options(dict)
        }
        None => Ok(SessionOptions::default()),
    }
}

// ---------------------------------------------------------------------------
// Value conversion helpers
// ---------------------------------------------------------------------------

fn pixel_format_name(format: PixelFormat) -> &'static str {
    match format {
        PixelFormat::Bgra8 => "bgra8",
        PixelFormat::Rgba8 => "rgba8",
        PixelFormat::Bgr8 => "bgr8",
        PixelFormat::Rgb8 => "rgb8",
        PixelFormat::R16G16B16A16Float => "r16g16b16a16_float",
    }
}

fn capture_source_name(source: CaptureSource) -> &'static str {
    match source {
        CaptureSource::MonitorOutput => "monitor_output",
        CaptureSource::DesktopRegion => "desktop_region",
        CaptureSource::WindowSurface => "window_surface",
        CaptureSource::VirtualDesktopComposite => "virtual_desktop_composite",
        _ => "unknown",
    }
}

fn rect_tuple(rect: Rect) -> (i32, i32, u32, u32) {
    (rect.x, rect.y, rect.width, rect.height)
}

/// A captured frame. The Python object only holds an `Arc<Frame>`; the pixel
/// buffer stays owned by Rust until `to_bytes()` is called.
#[pyclass(name = "Frame", module = "_native", frozen)]
pub struct PyFrame {
    inner: Arc<Frame>,
}

#[pymethods]
impl PyFrame {
    #[getter]
    fn frame_id(&self) -> u64 {
        self.inner.frame_id()
    }

    #[getter]
    fn width(&self) -> u32 {
        self.inner.width()
    }

    #[getter]
    fn height(&self) -> u32 {
        self.inner.height()
    }

    #[getter]
    fn stride(&self) -> u32 {
        self.inner.stride()
    }

    #[getter]
    fn row_bytes(&self) -> usize {
        self.inner.row_bytes()
    }

    #[getter]
    fn nbytes(&self) -> usize {
        self.inner.bytes().len()
    }

    #[getter]
    fn pixel_format(&self) -> &'static str {
        pixel_format_name(self.inner.pixel_format())
    }

    #[getter]
    fn timestamp_ns(&self) -> u64 {
        self.inner.timestamp_ns()
    }

    #[getter]
    fn monitor_id(&self) -> u64 {
        self.inner.monitor_id().raw()
    }

    #[getter]
    fn origin_x(&self) -> i32 {
        self.inner.origin_x()
    }

    #[getter]
    fn origin_y(&self) -> i32 {
        self.inner.origin_y()
    }

    #[getter]
    fn rect(&self) -> (i32, i32, u32, u32) {
        rect_tuple(self.inner.origin_rect())
    }

    #[getter]
    fn capture_source(&self) -> &'static str {
        capture_source_name(self.inner.capture_source())
    }

    #[getter]
    fn window_id(&self) -> Option<u64> {
        self.inner.window_id().map(|window| window.raw())
    }

    #[getter]
    fn window_handle(&self) -> Option<u64> {
        self.inner.window_identity().map(|window| window.handle.raw())
    }

    /// Returns the owned pixel buffer as `bytes` (including stride padding).
    fn to_bytes<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new(py, self.inner.bytes())
    }

    fn __repr__(&self) -> String {
        format!(
            "Frame(id={}, {}x{}, {})",
            self.inner.frame_id(),
            self.inner.width(),
            self.inner.height(),
            pixel_format_name(self.inner.pixel_format())
        )
    }
}

/// A verified post-action frame plus its action/frame correlation metadata.
#[pyclass(name = "ActionFrame", module = "_native", frozen)]
pub struct PyActionFrame {
    frame: Arc<Frame>,
    action_id: u64,
    action_type: &'static str,
    baseline_frame_id: Option<u64>,
    frame_id: u64,
    frame_captured_at_ns: u64,
    frame_received_at_ns: u64,
    latency_ms: f64,
    wait_duration_ms: f64,
    capture_source: Option<CaptureSource>,
    window_id: Option<u64>,
    region: Rect,
}

#[pymethods]
impl PyActionFrame {
    #[getter]
    fn frame(&self) -> PyFrame {
        PyFrame {
            inner: Arc::clone(&self.frame),
        }
    }

    #[getter]
    fn action_id(&self) -> u64 {
        self.action_id
    }

    #[getter]
    fn action_type(&self) -> &'static str {
        self.action_type
    }

    #[getter]
    fn baseline_frame_id(&self) -> Option<u64> {
        self.baseline_frame_id
    }

    #[getter]
    fn frame_id(&self) -> u64 {
        self.frame_id
    }

    #[getter]
    fn frame_captured_at_ns(&self) -> u64 {
        self.frame_captured_at_ns
    }

    #[getter]
    fn frame_received_at_ns(&self) -> u64 {
        self.frame_received_at_ns
    }

    #[getter]
    fn latency_ms(&self) -> f64 {
        self.latency_ms
    }

    #[getter]
    fn wait_duration_ms(&self) -> f64 {
        self.wait_duration_ms
    }

    #[getter]
    fn capture_source(&self) -> Option<&'static str> {
        self.capture_source.map(capture_source_name)
    }

    #[getter]
    fn window_id(&self) -> Option<u64> {
        self.window_id
    }

    #[getter]
    fn region(&self) -> (i32, i32, u32, u32) {
        rect_tuple(self.region)
    }

    fn __repr__(&self) -> String {
        format!(
            "ActionFrame(action_id={}, frame_id={}, {}x{})",
            self.action_id,
            self.frame_id,
            self.frame.width(),
            self.frame.height()
        )
    }
}

fn action_frame_from_feedback(feedback: ActionFeedback) -> PyResult<PyActionFrame> {
    let frame = feedback
        .frame
        .clone()
        .ok_or_else(|| CaptureError::new_err("action feedback reported success without a frame"))?;
    let region = feedback.frame_region.unwrap_or_else(|| frame.origin_rect());
    Ok(PyActionFrame {
        action_id: feedback.action_id.raw(),
        action_type: feedback.action_type.as_str(),
        baseline_frame_id: feedback.baseline_frame_id,
        frame_id: feedback.frame_id.unwrap_or_else(|| frame.frame_id()),
        frame_captured_at_ns: feedback.frame_captured_at_ns.unwrap_or(0),
        frame_received_at_ns: feedback.frame_received_at_ns.unwrap_or(0),
        latency_ms: feedback.latency_ms,
        wait_duration_ms: feedback.wait_duration_ms,
        capture_source: feedback.capture_source.or(Some(frame.capture_source())),
        window_id: feedback
            .target_window_id
            .or_else(|| frame.window_id())
            .map(WindowId::raw),
        region,
        frame,
    })
}

// ---------------------------------------------------------------------------
// Session internals
// ---------------------------------------------------------------------------

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// Waits for a mailbox record newer than `after_frame_id` (or any record when
/// `None`) until `timeout` elapses. Runs without the GIL.
fn wait_for_record(
    mailbox: &LatestFrameMailbox,
    after_frame_id: Option<u64>,
    timeout: Duration,
) -> Option<FrameRecord> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(record) = mailbox.latest() {
            if after_frame_id.is_none_or(|after| record.frame_id() > after) {
                return Some(record);
            }
        }

        let now = Instant::now();
        if now >= deadline {
            return None;
        }
        std::thread::sleep(Duration::from_millis(1).min(deadline - now));
    }
}

struct SessionInner {
    mailbox: Arc<LatestFrameMailbox>,
    window: Option<screenshot_core::WindowIdentity>,
    feedback_config: ActionFeedbackConfig,
    capture: Mutex<Option<RustCaptureSession>>,
    pending: Mutex<HashMap<u64, DeferredAction>>,
    first_frame_timeout: Duration,
}

impl SessionInner {
    fn feedback_session(&self, timeout: Option<Duration>) -> PyResult<ActionFeedbackSession> {
        let mut config = self.feedback_config.clone();
        if let Some(timeout) = timeout {
            config.new_frame_timeout = timeout;
        }
        let result = match self.window {
            Some(window) => {
                ActionFeedbackSession::new_for_window(Arc::clone(&self.mailbox), config, window)
            }
            None => ActionFeedbackSession::new(Arc::clone(&self.mailbox), config),
        };
        result.map_err(map_feedback_error)
    }

    fn stop(&self) {
        let capture = lock(&self.capture).take();
        if let Some(mut capture) = capture {
            let _ = capture.stop();
        }
    }

    fn failure_error(&self) -> Option<Error> {
        let guard = lock(&self.capture);
        match guard.as_ref().map(|capture| capture.snapshot().state) {
            Some(SessionState::Failed { error }) => Some(error),
            _ => None,
        }
    }
}

/// A running capture session. The session owns the resident backend; no new
/// WGC session is created per screenshot.
#[pyclass(name = "CaptureSession", module = "_native")]
pub struct PyCaptureSession {
    inner: Arc<SessionInner>,
}

#[pymethods]
impl PyCaptureSession {
    /// Returns the newest retained frame, waiting briefly for the first frame
    /// when the session has just started.
    fn get_latest_frame(&self, py: Python<'_>) -> PyResult<Option<PyFrame>> {
        if let Some(record) = self.inner.mailbox.latest() {
            return Ok(Some(PyFrame {
                inner: Arc::clone(&record.frame),
            }));
        }

        let mailbox = Arc::clone(&self.inner.mailbox);
        let timeout = self.inner.first_frame_timeout;
        if let Some(record) = py.detach(move || wait_for_record(&mailbox, None, timeout)) {
            return Ok(Some(PyFrame {
                inner: Arc::clone(&record.frame),
            }));
        }

        if let Some(error) = self.inner.failure_error() {
            return Err(map_core_error(error));
        }
        Ok(None)
    }

    /// Waits for a frame whose backend frame id is strictly greater than
    /// `after_frame_id`. Releases the GIL while waiting.
    #[pyo3(signature = (after_frame_id, timeout_ms=2000))]
    fn wait_next_frame(
        &self,
        py: Python<'_>,
        after_frame_id: u64,
        timeout_ms: u64,
    ) -> PyResult<PyFrame> {
        let timeout = Duration::from_millis(timeout_ms);
        let mailbox = Arc::clone(&self.inner.mailbox);
        match py.detach(move || wait_for_record(&mailbox, Some(after_frame_id), timeout)) {
            Some(record) => Ok(PyFrame {
                inner: Arc::clone(&record.frame),
            }),
            None => {
                if let Some(error) = self.inner.failure_error() {
                    return Err(map_core_error(error));
                }
                Err(FrameTimeoutError::new_err(format!(
                    "no frame with frame_id greater than {after_frame_id} arrived within \
                     {timeout_ms} ms"
                )))
            }
        }
    }

    /// Records an action completion and stamps it with Rust's monotonic clock.
    ///
    /// The event is kept until `wait_action_frame(action_id)` consumes it.
    /// `target_id` is the opaque window id returned by `list_windows()` for
    /// window-targeted workflows.
    #[pyo3(signature = (action_id, target_id=None))]
    fn notify_action_completed(&self, action_id: u64, target_id: Option<u64>) -> PyResult<()> {
        let feedback = self.inner.feedback_session(None)?;
        let mut event = ActionCompleted::new(ActionId::new(action_id), ActionKind::Other);
        if let Some(target_id) = target_id {
            event = event.with_target_window(WindowId::new(target_id));
        }
        let ticket = feedback
            .begin_deferred(event)
            .map_err(map_feedback_error)?;

        let mut pending = lock(&self.inner.pending);
        if pending.contains_key(&action_id) {
            return Err(ScreenshotError::new_err(format!(
                "action_id {action_id} was already notified and has not been consumed"
            )));
        }
        pending.insert(action_id, ticket);
        Ok(())
    }

    /// Waits for the verified post-action frame for `action_id`. Releases the
    /// GIL while waiting. `timeout_ms=None` uses the session's configured
    /// feedback timeout (2 seconds by default).
    #[pyo3(signature = (action_id, timeout_ms=None))]
    fn wait_action_frame(
        &self,
        py: Python<'_>,
        action_id: u64,
        timeout_ms: Option<u64>,
    ) -> PyResult<PyActionFrame> {
        let ticket = {
            let mut pending = lock(&self.inner.pending);
            pending.remove(&action_id).ok_or_else(|| {
                ScreenshotError::new_err(format!(
                    "no pending action completion for action_id {action_id}; call \
                     notify_action_completed first"
                ))
            })?
        };

        let timeout = timeout_ms.map(Duration::from_millis);
        let feedback = self.inner.feedback_session(timeout)?;
        let result = py.detach(move || feedback.resolve(&ticket));
        action_frame_from_feedback(result.map_err(map_feedback_error)?)
    }

    /// Stops the capture thread and releases the resident backend. Idempotent.
    fn stop(&self, py: Python<'_>) {
        py.detach(|| self.inner.stop());
    }

    fn __repr__(&self) -> String {
        format!(
            "CaptureSession(pending_actions={})",
            lock(&self.inner.pending).len()
        )
    }
}

// ---------------------------------------------------------------------------
// Engine
// ---------------------------------------------------------------------------

struct EngineInner {
    prefs: Vec<BackendKind>,
    sessions: Mutex<Vec<Weak<SessionInner>>>,
    closed: AtomicBool,
}

impl EngineInner {
    fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    fn stop_all(&self) {
        let sessions: Vec<Weak<SessionInner>> = {
            let mut sessions = lock(&self.sessions);
            std::mem::take(&mut *sessions)
        };
        for weak in sessions {
            if let Some(session) = weak.upgrade() {
                session.stop();
            }
        }
    }
}

impl Drop for EngineInner {
    fn drop(&mut self) {
        self.closed.store(true, Ordering::SeqCst);
        self.stop_all();
    }
}

/// Owns the backend preference and the sessions started through it.
#[pyclass(name = "Engine", module = "_native")]
pub struct Engine {
    inner: Arc<EngineInner>,
}

impl Engine {
    fn start_capture(
        &self,
        py: Python<'_>,
        target: SessionTarget,
        mode: FeedbackMode,
        options: &SessionOptions,
        require_window: bool,
    ) -> PyResult<PyCaptureSession> {
        if self.inner.is_closed() {
            return Err(ScreenshotError::new_err("engine is closed"));
        }

        let config = CaptureSessionConfig {
            target,
            target_fps: options.target_fps,
            frame_wait: options.frame_wait,
            mailbox: MailboxConfig {
                max_frames: options.mailbox_max_frames,
            },
            ..Default::default()
        };
        config.validate().map_err(map_core_error)?;

        let mut feedback_config = ActionFeedbackConfig::default();
        feedback_config.mode = mode;
        feedback_config.freshness = options.freshness;
        feedback_config.new_frame_timeout = options.feedback_timeout;
        feedback_config.validate().map_err(map_feedback_error)?;

        let prefs = self.inner.prefs.clone();
        let session = py
            .detach(move || {
                RustCaptureSession::start(config, move || WindowsCapture::new(&prefs))
            })
            .map_err(map_core_error)?;

        let window_identity = match session.snapshot().state {
            SessionState::Running {
                target: LiveCaptureTarget::Window(target),
            } => Some(target.identity),
            _ => None,
        };
        if require_window && window_identity.is_none() {
            let mut session = session;
            let _ = session.stop();
            return Err(CaptureError::new_err(
                "window-targeted capture did not resolve a window identity",
            ));
        }

        let mailbox = Arc::clone(session.mailbox());
        let inner = Arc::new(SessionInner {
            mailbox,
            window: window_identity,
            feedback_config,
            capture: Mutex::new(Some(session)),
            pending: Mutex::new(HashMap::new()),
            first_frame_timeout: options.first_frame_timeout,
        });
        lock(&self.inner.sessions).push(Arc::downgrade(&inner));
        Ok(PyCaptureSession { inner })
    }
}

#[pymethods]
impl Engine {
    #[new]
    #[pyo3(signature = (options=None))]
    fn new(options: Option<&Bound<'_, PyAny>>) -> PyResult<Self> {
        let prefs = match options {
            Some(options) => {
                let dict = options
                    .cast::<PyDict>()
                    .map_err(|_| PyValueError::new_err("engine options must be a dict or None"))?;
                parse_engine_options(dict)?
            }
            None => default_backend_preference(),
        };
        Ok(Self {
            inner: Arc::new(EngineInner {
                prefs,
                sessions: Mutex::new(Vec::new()),
                closed: AtomicBool::new(false),
            }),
        })
    }

    /// Enumerates top-level windows. Filtering is case-insensitive for titles.
    #[pyo3(signature = (pid=None, title=None, visible_only=false))]
    fn list_windows<'py>(
        &self,
        py: Python<'py>,
        pid: Option<u32>,
        title: Option<String>,
        visible_only: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        if self.inner.is_closed() {
            return Err(ScreenshotError::new_err("engine is closed"));
        }

        let windows = py
            .detach(screenshot_windows::enumerate_windows)
            .map_err(map_core_error)?;
        let needle = title.map(|title| title.to_lowercase());
        let list = PyList::empty(py);
        for info in windows {
            if let Some(pid) = pid {
                if info.process_id != pid {
                    continue;
                }
            }
            if visible_only && !info.is_visible {
                continue;
            }
            if let Some(needle) = &needle {
                if !info.title.to_lowercase().contains(needle) {
                    continue;
                }
            }
            list.append(window_info_to_dict(py, &info)?)?;
        }
        Ok(list)
    }

    /// Starts a resident desktop capture session (primary monitor unless
    /// `monitor_id` is supplied).
    #[pyo3(signature = (options=None))]
    fn start_desktop_capture(
        &self,
        py: Python<'_>,
        options: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<PyCaptureSession> {
        let options = parse_session_options_arg(options)?;
        let target = match options.monitor_id {
            Some(id) => SessionTarget::Monitor(MonitorId::new(id)),
            None => SessionTarget::PrimaryMonitor,
        };
        self.start_capture(py, target, FeedbackMode::Full, &options, false)
    }

    /// Starts a resident window capture session from a native HWND.
    #[pyo3(signature = (hwnd, mode="client_area", options=None))]
    fn start_window_capture(
        &self,
        py: Python<'_>,
        hwnd: isize,
        mode: &str,
        options: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<PyCaptureSession> {
        if hwnd == 0 {
            return Err(PyValueError::new_err(
                "hwnd must be a non-zero native window handle",
            ));
        }
        let options = parse_session_options_arg(options)?;
        let capture_mode = parse_window_mode(mode).map_err(PyValueError::new_err)?;
        let window_id = window_id_from_hwnd(hwnd);
        let target = SessionTarget::Window(
            WindowSessionTarget::new(window_id)
                .with_mode(capture_mode)
                .with_desktop_fallback(options.allow_desktop_fallback),
        );
        self.start_capture(py, target, FeedbackMode::Window, &options, true)
    }

    /// Stops every session started by this engine and rejects new sessions.
    fn close(&self, py: Python<'_>) {
        self.inner.closed.store(true, Ordering::SeqCst);
        py.detach(|| self.inner.stop_all());
    }

    fn __repr__(&self) -> String {
        format!(
            "Engine(closed={}, sessions={})",
            self.inner.is_closed(),
            lock(&self.inner.sessions).len()
        )
    }
}

fn window_info_to_dict<'py>(
    py: Python<'py>,
    info: &WindowInfo,
) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("id", info.id.raw())?;
    dict.set_item("hwnd", info.handle.raw())?;
    dict.set_item("process_id", info.process_id)?;
    dict.set_item("process_creation_time", info.process_creation_time)?;
    dict.set_item("class_name", &info.class_name)?;
    dict.set_item("title", &info.title)?;
    dict.set_item("bounds", rect_tuple(info.bounds))?;
    dict.set_item("client_bounds", rect_tuple(info.client_bounds))?;
    dict.set_item("is_visible", info.is_visible)?;
    dict.set_item("is_minimized", info.is_minimized)?;
    dict.set_item("monitor_id", info.monitor_id.map(|id| id.raw()))?;
    Ok(dict)
}

// ---------------------------------------------------------------------------
// Module definition
// ---------------------------------------------------------------------------

#[pymodule]
mod _native {
    #[pymodule_export]
    use super::{
        CaptureError, Engine, FrameTimeoutError, PyActionFrame, PyCaptureSession, PyFrame,
        ScreenshotError, WindowError,
    };

    /// Claims Per-Monitor-V2 DPI awareness as early as possible.
    ///
    /// The engine works exclusively in physical pixels and every backend
    /// verifies this context. Importing `vc_screenshot` normally happens before
    /// the VC host creates its first window, which is the only moment the
    /// process can still upgrade. The call is best-effort: if the host already
    /// fixed a different context, backend initialization still fails with the
    /// explicit, actionable error rather than panicking at import time.
    #[pymodule_init]
    fn init() {
        let _ = ::screenshot_windows::dpi::ensure_per_monitor_v2();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backend_preferences_parse() {
        assert_eq!(default_backend_preference().len(), 3);
        assert_eq!(parse_backend_preference("auto"), Ok(default_backend_preference()));
        assert_eq!(parse_backend_preference("wgc"), Ok(vec![BackendKind::Wgc]));
        assert_eq!(parse_backend_preference("dxgi"), Ok(vec![BackendKind::Dxgi]));
        assert_eq!(parse_backend_preference("gdi"), Ok(vec![BackendKind::Gdi]));
        assert!(parse_backend_preference("vulkan").is_err());
    }

    #[test]
    fn window_modes_parse() {
        use screenshot_core::WindowCaptureMode;
        for name in ["client_area", "client", "clientarea"] {
            assert_eq!(
                parse_window_mode(name),
                Ok(WindowCaptureMode::ClientArea),
                "{name}"
            );
        }
        for name in ["full_window", "full", "window", "fullwindow"] {
            assert_eq!(
                parse_window_mode(name),
                Ok(WindowCaptureMode::FullWindow),
                "{name}"
            );
        }
        assert!(parse_window_mode("title_bar").is_err());
    }

    #[test]
    fn freshness_policies_parse() {
        assert_eq!(
            parse_freshness("post_action_capture"),
            Ok(FreshnessPolicy::PostActionCapture)
        );
        assert_eq!(
            parse_freshness("new_content"),
            Ok(FreshnessPolicy::NewContent)
        );
        assert!(parse_freshness("whatever").is_err());
    }

    #[test]
    fn names_are_stable() {
        assert_eq!(pixel_format_name(PixelFormat::Bgra8), "bgra8");
        assert_eq!(
            capture_source_name(CaptureSource::WindowSurface),
            "window_surface"
        );
        assert_eq!(
            capture_source_name(CaptureSource::DesktopRegion),
            "desktop_region"
        );
    }
}
