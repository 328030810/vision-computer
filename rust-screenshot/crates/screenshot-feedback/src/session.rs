//! Persistent capture session.
//!
//! A [`CaptureSession`] owns one capture backend on a dedicated thread and
//! calls [`LiveCaptureBackend::capture_live`] continuously until stopped. The
//! backend keeps its native WGC session or DXGI duplication alive across
//! frames; the session never creates a capture session per frame.
//!
//! Captured frames are published into a [`LatestFrameMailbox`], which is the
//! only hand-off to consumers. A slow consumer therefore causes old frames to
//! be overwritten, never a growing backlog.
//!
//! Topology changes are handled at the session level: when a capture fails
//! with [`Error::MonitorNotFound`] or [`Error::DisplayTopologyChanged`], the
//! session re-enumerates the display topology and either resumes with the
//! current primary monitor or stops with a clear error (an explicit monitor
//! target that vanished, or repeated failures).

use screenshot_core::{
    Error, LiveCaptureBackend, LiveCaptureTarget, MonitorId, Rect, WindowCaptureMode,
    WindowCaptureOptions, WindowCaptureTarget, WindowId,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use crate::mailbox::{LatestFrameMailbox, MailboxConfig, MailboxStats};
use crate::metrics::{FrameTiming, PerformanceSnapshot, PerformanceTracker};
use crate::process::ProcessSampler;

/// How long [`CaptureSession::start`] waits for backend initialization.
const START_TIMEOUT: Duration = Duration::from_secs(15);

/// A window target for a persistent capture session.
///
/// The session resolves the id to a [`WindowIdentity`](screenshot_core::WindowIdentity)
/// when it starts and revalidates that identity on every capture. A closed or
/// recycled window therefore stops the session instead of silently capturing
/// a different window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowSessionTarget {
    /// Opaque id returned by window enumeration.
    pub window_id: WindowId,
    /// Full-window or client-area capture.
    pub mode: WindowCaptureMode,
    /// Whether a desktop-crop fallback is allowed when native window capture
    /// fails. Fallback frames report
    /// [`CaptureSource::DesktopRegion`](screenshot_core::CaptureSource::DesktopRegion).
    pub allow_desktop_fallback: bool,
}

impl WindowSessionTarget {
    /// Creates a full-window session target without a fallback.
    pub fn new(window_id: WindowId) -> Self {
        Self {
            window_id,
            mode: WindowCaptureMode::FullWindow,
            allow_desktop_fallback: false,
        }
    }

    /// Sets the capture mode.
    pub fn with_mode(mut self, mode: WindowCaptureMode) -> Self {
        self.mode = mode;
        self
    }

    /// Sets whether the explicit desktop-crop fallback is allowed.
    pub fn with_desktop_fallback(mut self, allowed: bool) -> Self {
        self.allow_desktop_fallback = allowed;
        self
    }
}

/// What a session captures.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SessionTarget {
    /// The current primary monitor. Resolved again after a topology change, so
    /// a session survives a monitor reconnect or display-mode change.
    PrimaryMonitor,
    /// A specific monitor id. If the monitor disappears the session stops
    /// with [`Error::MonitorNotFound`] instead of silently capturing another
    /// display.
    Monitor(MonitorId),
    /// A fixed rectangular region in the coordinate space named by the
    /// rectangle. The backend revalidates containment on every capture.
    Region(Rect),
    /// A specific window surface.
    ///
    /// A closed or recreated window is a terminal error
    /// ([`Error::WindowNotFound`] or [`Error::WindowIdentityChanged`]); the
    /// session never retargets another window. A minimized window is a
    /// recoverable error that is retried with the normal error backoff.
    Window(WindowSessionTarget),
}

/// Configuration for a persistent capture session.
#[derive(Debug, Clone)]
pub struct CaptureSessionConfig {
    /// Capture target.
    pub target: SessionTarget,
    /// Requested capture rate. Frames may arrive slower when a capture takes
    /// longer than the target period.
    pub target_fps: u32,
    /// How long one capture call waits for a new compositor frame. Shorter
    /// values reduce latency at the cost of more repeated-frame publishes.
    pub frame_wait: Duration,
    /// Bounded mailbox configuration.
    pub mailbox: MailboxConfig,
    /// Consecutive capture errors tolerated before the session fails.
    pub max_consecutive_errors: u32,
    /// Backoff between error retries.
    pub error_backoff: Duration,
    /// Interval between process CPU/memory samples.
    pub process_sample_interval: Duration,
}

impl Default for CaptureSessionConfig {
    fn default() -> Self {
        Self {
            target: SessionTarget::PrimaryMonitor,
            target_fps: 30,
            frame_wait: Duration::from_millis(5),
            mailbox: MailboxConfig::default(),
            max_consecutive_errors: 20,
            error_backoff: Duration::from_millis(25),
            process_sample_interval: Duration::from_secs(1),
        }
    }
}

impl CaptureSessionConfig {
    /// Validates the configuration.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] for zero FPS, an invalid mailbox, no
    /// error tolerance, or an empty region target.
    pub fn validate(&self) -> Result<(), Error> {
        if self.target_fps == 0 {
            return Err(Error::invalid_argument(
                "capture session target_fps must be at least 1",
            ));
        }
        self.mailbox.validate()?;
        if self.max_consecutive_errors == 0 {
            return Err(Error::invalid_argument(
                "capture session max_consecutive_errors must be at least 1",
            ));
        }
        if let SessionTarget::Region(region) = self.target {
            if region.is_empty() {
                return Err(Error::invalid_argument(
                    "capture session region target must have a non-zero width and height",
                ));
            }
        }
        if let SessionTarget::Window(window) = self.target {
            if window.window_id.raw() == 0 {
                return Err(Error::invalid_argument(
                    "capture session window target requires an enumerated window id",
                ));
            }
        }
        Ok(())
    }
}

/// Why a session stopped normally.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[non_exhaustive]
pub enum StopReason {
    /// [`CaptureSession::stop`] was called or the session was dropped.
    Requested,
}

/// Current session state.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SessionState {
    /// Starting; backend initialization or target resolution is in progress.
    Starting,
    /// Capturing continuously.
    Running {
        /// Target the session is currently capturing.
        target: LiveCaptureTarget,
    },
    /// Stopped normally.
    Stopped {
        /// Why the session stopped.
        reason: StopReason,
    },
    /// Stopped because of an unrecoverable error.
    Failed {
        /// The error that stopped the session.
        error: Error,
    },
}

/// A consistent snapshot of a session's state, performance, and mailbox.
#[derive(Debug, Clone, PartialEq)]
pub struct SessionSnapshot {
    /// Current state.
    pub state: SessionState,
    /// Backend name reported by the capture backend, once initialized.
    pub backend: Option<&'static str>,
    /// The most recent capture error, retained for diagnostics.
    pub last_error: Option<Error>,
    /// Performance counters and distributions.
    pub performance: PerformanceSnapshot,
    /// Mailbox occupancy.
    pub mailbox: MailboxStats,
}

struct SessionShared {
    stop: AtomicBool,
    state: Mutex<SessionState>,
    backend_name: Mutex<Option<&'static str>>,
    last_error: Mutex<Option<Error>>,
    tracker: Mutex<PerformanceTracker>,
}

impl SessionShared {
    fn state(&self) -> MutexGuard<'_, SessionState> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn backend_name(&self) -> MutexGuard<'_, Option<&'static str>> {
        self.backend_name
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn last_error(&self) -> MutexGuard<'_, Option<Error>> {
        self.last_error
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    fn tracker(&self) -> MutexGuard<'_, PerformanceTracker> {
        self.tracker
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

/// A running persistent capture session.
///
/// Dropping the session stops the capture thread. Call [`CaptureSession::stop`]
/// to stop explicitly and obtain the final snapshot.
pub struct CaptureSession {
    shared: Arc<SessionShared>,
    mailbox: Arc<LatestFrameMailbox>,
    join: Option<JoinHandle<()>>,
}

impl CaptureSession {
    /// Starts a session without process CPU/memory sampling.
    ///
    /// `factory` runs on the capture thread, so the backend is created and
    /// used on the same thread and never crosses thread boundaries. `start`
    /// returns after the backend has initialized and the capture target has
    /// been resolved; initialization failures are returned directly.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] for an invalid configuration,
    /// [`Error::Timeout`] if initialization exceeds 15 seconds, and the
    /// backend's own error when initialization or target resolution fails.
    pub fn start<B, F>(
        config: CaptureSessionConfig,
        factory: F,
    ) -> Result<Self, Error>
    where
        B: LiveCaptureBackend + 'static,
        F: FnOnce() -> Result<B, Error> + Send + 'static,
    {
        Self::start_with_sampler(config, factory, None)
    }

    /// Starts a session with an optional process CPU/memory sampler.
    ///
    /// # Errors
    ///
    /// See [`CaptureSession::start`].
    pub fn start_with_sampler<B, F>(
        config: CaptureSessionConfig,
        factory: F,
        sampler: Option<Box<dyn ProcessSampler>>,
    ) -> Result<Self, Error>
    where
        B: LiveCaptureBackend + 'static,
        F: FnOnce() -> Result<B, Error> + Send + 'static,
    {
        config.validate()?;
        let mailbox = Arc::new(LatestFrameMailbox::new(config.mailbox)?);
        let shared = Arc::new(SessionShared {
            stop: AtomicBool::new(false),
            state: Mutex::new(SessionState::Starting),
            backend_name: Mutex::new(None),
            last_error: Mutex::new(None),
            tracker: Mutex::new(PerformanceTracker::new()),
        });

        let (ready_sender, ready_receiver) = mpsc::channel();
        let thread_shared = Arc::clone(&shared);
        let thread_mailbox = Arc::clone(&mailbox);
        let join = thread::Builder::new()
            .name("screenshot-capture".to_string())
            .spawn(move || {
                run_session::<B, F>(
                    factory,
                    config,
                    thread_shared,
                    thread_mailbox,
                    sampler,
                    ready_sender,
                );
            })
            .map_err(|error| {
                Error::operation_failed(
                    "capture_session",
                    "spawn",
                    format!("failed to start the capture thread: {error}"),
                )
            })?;

        match ready_receiver.recv_timeout(START_TIMEOUT) {
            Ok(Ok(())) => Ok(Self {
                shared,
                mailbox,
                join: Some(join),
            }),
            Ok(Err(error)) => {
                let _ = join.join();
                Err(error)
            }
            Err(_) => {
                // Do not block on a thread that is stuck inside native
                // initialization; detach it and report the timeout.
                shared.stop.store(true, Ordering::SeqCst);
                Err(Error::timeout("capture_session_start", START_TIMEOUT))
            }
        }
    }

    /// Requests the session to stop, joins the capture thread, and returns
    /// the final snapshot.
    ///
    /// Calling this more than once returns the same terminal snapshot.
    pub fn stop(&mut self) -> SessionSnapshot {
        self.shared.stop.store(true, Ordering::SeqCst);
        if let Some(join) = self.join.take() {
            let _ = join.join();
        }
        {
            let mut state = self.shared.state();
            if matches!(*state, SessionState::Starting | SessionState::Running { .. }) {
                *state = SessionState::Stopped {
                    reason: StopReason::Requested,
                };
            }
        }
        self.snapshot()
    }

    /// Returns a consistent snapshot of the session without stopping it.
    pub fn snapshot(&self) -> SessionSnapshot {
        SessionSnapshot {
            state: self.shared.state().clone(),
            backend: *self.shared.backend_name(),
            last_error: self.shared.last_error().clone(),
            performance: self.shared.tracker().snapshot(),
            mailbox: self.mailbox.stats(),
        }
    }

    /// Returns the session's mailbox.
    pub fn mailbox(&self) -> &Arc<LatestFrameMailbox> {
        &self.mailbox
    }

    /// Creates an action-feedback session bound to this capture session.
    ///
    /// For a window-targeted capture session, the feedback session carries the
    /// capture window's identity, so [`crate::FeedbackMode::Window`] can prove
    /// that returned frames belong to the targeted window.
    ///
    /// # Errors
    ///
    /// Returns [`crate::FeedbackError::InvalidArgument`] when the feedback
    /// configuration is invalid.
    pub fn feedback_session(
        &self,
        config: crate::ActionFeedbackConfig,
    ) -> Result<crate::ActionFeedbackSession, crate::FeedbackError> {
        let window = match &*self.shared.state() {
            SessionState::Running {
                target: LiveCaptureTarget::Window(target),
            } => Some(target.identity),
            _ => None,
        };
        match window {
            Some(identity) => crate::ActionFeedbackSession::new_for_window(
                Arc::clone(&self.mailbox),
                config,
                identity,
            ),
            None => crate::ActionFeedbackSession::new(Arc::clone(&self.mailbox), config),
        }
    }

    /// Returns whether the capture thread is still starting or running.
    pub fn is_running(&self) -> bool {
        matches!(
            *self.shared.state(),
            SessionState::Starting | SessionState::Running { .. }
        )
    }
}

impl Drop for CaptureSession {
    fn drop(&mut self) {
        self.shared.stop.store(true, Ordering::SeqCst);
        if let Some(join) = self.join.take() {
            let _ = join.join();
        }
    }
}

fn set_state(shared: &SessionShared, state: SessionState) {
    *shared.state() = state;
}

fn is_topology_error(error: &Error) -> bool {
    matches!(
        error,
        Error::MonitorNotFound { .. } | Error::DisplayTopologyChanged { .. }
    )
}

fn resolve_target<B: LiveCaptureBackend + ?Sized>(
    backend: &mut B,
    target: &SessionTarget,
) -> Result<LiveCaptureTarget, Error> {
    match target {
        SessionTarget::PrimaryMonitor => {
            let monitors = backend.enumerate_monitors()?;
            let primary = monitors
                .iter()
                .find(|monitor| monitor.is_primary)
                .or_else(|| monitors.first())
                .ok_or_else(|| {
                    Error::operation_failed(
                        "capture_session",
                        "resolve_target",
                        "monitor enumeration returned no monitors",
                    )
                })?;
            Ok(LiveCaptureTarget::Monitor(primary.id))
        }
        SessionTarget::Monitor(id) => {
            let monitors = backend.enumerate_monitors()?;
            if monitors.iter().any(|monitor| monitor.id == *id) {
                Ok(LiveCaptureTarget::Monitor(*id))
            } else {
                Err(Error::monitor_not_found(format!(
                    "capture session target monitor {} is not present in the current \
                     display topology",
                    id.raw()
                )))
            }
        }
        SessionTarget::Region(region) => Ok(LiveCaptureTarget::Region(*region)),
        SessionTarget::Window(window) => {
            let windows = backend.enumerate_windows()?;
            let info = windows
                .into_iter()
                .find(|info| info.id == window.window_id)
                .ok_or_else(|| {
                    Error::window_not_found(format!(
                        "capture session target window {} is not present in the current \
                         window enumeration; it may have been closed",
                        window.window_id.raw()
                    ))
                })?;
            if info.is_minimized {
                return Err(Error::window_minimized(format!(
                    "capture session target window {} is minimized; restore it before \
                     starting the session",
                    window.window_id.raw()
                )));
            }
            Ok(LiveCaptureTarget::Window(WindowCaptureTarget::new(
                info.identity(),
                WindowCaptureOptions {
                    mode: window.mode,
                    allow_desktop_fallback: window.allow_desktop_fallback,
                },
            )))
        }
    }
}

/// A window target whose window disappeared or was replaced can never become
/// valid again; a stale identity must not keep capturing a recycled handle.
fn is_window_terminal_error(error: &Error) -> bool {
    matches!(
        error,
        Error::WindowNotFound { .. } | Error::WindowIdentityChanged { .. }
    )
}

#[allow(clippy::too_many_arguments)]
fn run_session<B, F>(
    factory: F,
    config: CaptureSessionConfig,
    shared: Arc<SessionShared>,
    mailbox: Arc<LatestFrameMailbox>,
    mut sampler: Option<Box<dyn ProcessSampler>>,
    ready: Sender<Result<(), Error>>,
) where
    B: LiveCaptureBackend + 'static,
    F: FnOnce() -> Result<B, Error>,
{
    let tracker = Arc::clone(&shared);

    let mut backend = match factory() {
        Ok(backend) => backend,
        Err(error) => {
            set_state(&shared, SessionState::Failed {
                error: error.clone(),
            });
            let _ = ready.send(Err(error));
            return;
        }
    };

    if let Err(error) = backend.initialize() {
        set_state(&shared, SessionState::Failed {
            error: error.clone(),
        });
        let _ = ready.send(Err(error));
        return;
    }
    *shared.backend_name() = Some(backend.name());

    let frame_wait_configured = backend.set_frame_wait(config.frame_wait).is_ok();
    tracker
        .tracker()
        .record_frame_wait_configuration(frame_wait_configured);

    let mut target = match resolve_target(&mut backend, &config.target) {
        Ok(target) => target,
        Err(error) => {
            set_state(&shared, SessionState::Failed {
                error: error.clone(),
            });
            let _ = ready.send(Err(error));
            return;
        }
    };

    set_state(&shared, SessionState::Running { target });
    let _ = ready.send(Ok(()));

    let period = Duration::from_secs_f64(1.0 / f64::from(config.target_fps));
    let mut consecutive_errors: u32 = 0;
    let mut last_process_sample = Instant::now();

    {
        let mut tracker = tracker.tracker();
        record_process_sample(&mut tracker, sampler.as_mut());
    }

    while !shared.stop.load(Ordering::SeqCst) {
        let iteration = Instant::now();
        // Stamp the capture start before calling the backend. Action feedback
        // uses this timestamp to prove the frame was captured after an action
        // completed, even when the backend returns unchanged pixels.
        let captured_at_ns = crate::monotonic_now_ns();
        match backend.capture_live(target) {
            Ok((frame, telemetry)) => {
                let capture_latency = iteration.elapsed();
                consecutive_errors = 0;

                let region = frame.origin_rect();
                let outcome = mailbox.publish_captured(
                    Arc::new(frame),
                    region,
                    telemetry.fresh_frame,
                    captured_at_ns,
                );

                {
                    let mut tracker = tracker.tracker();
                    tracker.record_frame(FrameTiming {
                        frame_wait: telemetry.frame_wait,
                        capture_latency,
                        buffer_copy: telemetry.buffer_copy,
                        fresh: telemetry.fresh_frame,
                        overwritten: outcome.overwritten,
                        native_session_created: telemetry.native_session_created,
                    });
                }

                if last_process_sample.elapsed() >= config.process_sample_interval {
                    last_process_sample = Instant::now();
                    let mut tracker = tracker.tracker();
                    record_process_sample(&mut tracker, sampler.as_mut());
                }

                let elapsed = iteration.elapsed();
                if elapsed < period {
                    thread::sleep(period - elapsed);
                }
            }
            Err(error) => {
                consecutive_errors = consecutive_errors.saturating_add(1);
                *shared.last_error() = Some(error.clone());
                tracker.tracker().record_capture_error();

                if is_window_terminal_error(&error) {
                    // The target window is gone or the handle now belongs to
                    // a different window. Retargeting another window would be
                    // wrong; stop with the explicit error.
                    set_state(&shared, SessionState::Failed {
                        error: error.clone(),
                    });
                    let _ = ready.send(Err(error));
                    return;
                }

                if is_topology_error(&error) {
                    tracker.tracker().record_topology_event();
                    match resolve_target(&mut backend, &config.target) {
                        Ok(new_target) => {
                            tracker.tracker().record_recovery();
                            if new_target != target {
                                target = new_target;
                                set_state(&shared, SessionState::Running { target });
                            }
                            if consecutive_errors >= config.max_consecutive_errors {
                                set_state(&shared, SessionState::Failed {
                                    error: error.clone(),
                                });
                                let _ = ready.send(Err(error));
                                return;
                            }
                            thread::sleep(config.error_backoff);
                            continue;
                        }
                        Err(stop_error) => {
                            set_state(&shared, SessionState::Failed {
                                error: stop_error.clone(),
                            });
                            let _ = ready.send(Err(stop_error));
                            return;
                        }
                    }
                }

                if consecutive_errors >= config.max_consecutive_errors {
                    set_state(&shared, SessionState::Failed { error });
                    return;
                }
                thread::sleep(config.error_backoff);
            }
        }
    }

    // The loop only exits because stop was requested (failures return above).
    let mut state = shared.state();
    if !matches!(*state, SessionState::Failed { .. }) {
        *state = SessionState::Stopped {
            reason: StopReason::Requested,
        };
    }
}

fn record_process_sample(
    tracker: &mut PerformanceTracker,
    sampler: Option<&mut Box<dyn ProcessSampler>>,
) {
    let Some(sampler) = sampler else {
        return;
    };
    match sampler.sample() {
        Ok(sample) => tracker.record_process(sample),
        Err(_) => tracker.record_process_error(),
    }
}

/// A test-only deterministic frame source used to exercise session control
/// flow without a desktop. It is not a capture backend and is never used by
/// the real-desktop tests.
#[cfg(test)]
mod tests {
    use super::*;
    use crate::process::ProcessSample;
    use screenshot_core::{
        BackendCapabilities, CaptureBackend, CaptureSource, CaptureTelemetry, Frame, FrameBuffer,
        FrameParams, MonitorInfo, PixelFormat, WindowCaptureOptions, WindowHandle, WindowId,
        WindowInfo,
    };
    use std::sync::atomic::{AtomicBool, Ordering};

    #[derive(Clone)]
    struct ScriptConfig {
        fail_initialization: bool,
        fail_first: u64,
        fail_error: Error,
        fail_always: bool,
        capture_sleep: Duration,
        window: Option<WindowInfo>,
    }

    impl Default for ScriptConfig {
        fn default() -> Self {
            Self {
                fail_initialization: false,
                fail_first: 0,
                fail_error: Error::monitor_not_found("scripted topology change"),
                fail_always: false,
                capture_sleep: Duration::ZERO,
                window: None,
            }
        }
    }

    struct ScriptState {
        calls: u64,
    }

    struct ScriptedTestSource {
        state: Arc<Mutex<ScriptState>>,
        config: ScriptConfig,
        dropped: Arc<AtomicBool>,
        next_frame_id: u64,
    }

    impl Drop for ScriptedTestSource {
        fn drop(&mut self) {
            self.dropped.store(true, Ordering::SeqCst);
        }
    }

    fn monitor_info() -> MonitorInfo {
        MonitorInfo {
            id: MonitorId::new(1),
            name: "scripted-display".to_string(),
            width: 4,
            height: 4,
            origin_x: 0,
            origin_y: 0,
            dpi_x: 96,
            dpi_y: 96,
            is_primary: true,
        }
    }

    impl CaptureBackend for ScriptedTestSource {
        fn name(&self) -> &'static str {
            "scripted-test"
        }

        fn capabilities(&self) -> BackendCapabilities {
            BackendCapabilities::none()
        }

        fn initialize(&mut self) -> Result<(), Error> {
            if self.config.fail_initialization {
                Err(Error::backend_unavailable(
                    "scripted-test",
                    "initialization failure requested by the test",
                ))
            } else {
                Ok(())
            }
        }

        fn enumerate_monitors(&mut self) -> Result<Vec<MonitorInfo>, Error> {
            Ok(vec![monitor_info()])
        }

        fn capture_screen(&mut self, monitor_id: MonitorId) -> Result<Frame, Error> {
            self.capture_live(LiveCaptureTarget::Monitor(monitor_id))
                .map(|(frame, _telemetry)| frame)
        }

        fn capture_virtual_desktop(&mut self) -> Result<Frame, Error> {
            Err(Error::not_supported("scripted-test", "virtual desktop"))
        }

        fn capture_region(&mut self, region: Rect) -> Result<Frame, Error> {
            self.capture_live(LiveCaptureTarget::Region(region))
                .map(|(frame, _telemetry)| frame)
        }

        fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error> {
            Ok(self.config.window.clone().into_iter().collect())
        }

        fn capture_window(
            &mut self,
            _window_id: WindowId,
            _options: WindowCaptureOptions,
        ) -> Result<Frame, Error> {
            Err(Error::not_supported("scripted-test", "window capture"))
        }

        fn capture_window_by_hwnd(
            &mut self,
            _hwnd: WindowHandle,
            _options: WindowCaptureOptions,
        ) -> Result<Frame, Error> {
            Err(Error::not_supported("scripted-test", "window capture"))
        }

        fn shutdown(&mut self) -> Result<(), Error> {
            Ok(())
        }
    }

    impl LiveCaptureBackend for ScriptedTestSource {
        fn capture_live(
            &mut self,
            target: LiveCaptureTarget,
        ) -> Result<(Frame, CaptureTelemetry), Error> {
            if !self.config.capture_sleep.is_zero() {
                thread::sleep(self.config.capture_sleep);
            }
            let call = {
                let mut state = self.state.lock().expect("script state");
                state.calls += 1;
                state.calls
            };
            if self.config.fail_always || call <= self.config.fail_first {
                return Err(self.config.fail_error.clone());
            }

            self.next_frame_id += 1;
            let frame_id = self.next_frame_id;
            let (width, height, origin_x, origin_y, capture_source, window) = match target {
                LiveCaptureTarget::Monitor(_) => {
                    (4, 4, 0, 0, CaptureSource::MonitorOutput, None)
                }
                LiveCaptureTarget::Region(region) => (
                    region.width,
                    region.height,
                    region.x,
                    region.y,
                    CaptureSource::DesktopRegion,
                    None,
                ),
                LiveCaptureTarget::Window(target) => (
                    4,
                    4,
                    0,
                    0,
                    CaptureSource::WindowSurface,
                    Some(target.identity),
                ),
            };
            let stride = width * 4;
            let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
                .expect("test frame layout");
            let frame = Frame::new(
                FrameParams {
                    frame_id,
                    width,
                    height,
                    stride,
                    pixel_format: PixelFormat::Bgra8,
                    timestamp_ns: crate::monotonic_now_ns(),
                    monitor_id: MonitorId::new(1),
                    origin_x,
                    origin_y,
                    capture_source,
                    window,
                },
                FrameBuffer::zeroed(len),
            )
            .expect("test frame");
            Ok((
                frame,
                CaptureTelemetry {
                    frame_wait: Duration::from_micros(10),
                    buffer_copy: Duration::from_micros(20),
                    fresh_frame: frame_id % 2 == 0,
                    native_session_created: frame_id == 1,
                },
            ))
        }

        fn set_frame_wait(&mut self, _wait: Duration) -> Result<(), Error> {
            Ok(())
        }
    }

    struct SourceHandle {
        state: Arc<Mutex<ScriptState>>,
        dropped: Arc<AtomicBool>,
        config: ScriptConfig,
    }

    impl SourceHandle {
        fn new() -> Self {
            Self {
                state: Arc::new(Mutex::new(ScriptState { calls: 0 })),
                dropped: Arc::new(AtomicBool::new(false)),
                config: ScriptConfig::default(),
            }
        }

        fn factory(&self) -> impl FnOnce() -> Result<ScriptedTestSource, Error> + Send + 'static {
            let state = Arc::clone(&self.state);
            let dropped = Arc::clone(&self.dropped);
            let config = self.config.clone();
            move || {
                Ok(ScriptedTestSource {
                    state,
                    config,
                    dropped,
                    next_frame_id: 0,
                })
            }
        }
    }

    fn config(target: SessionTarget) -> CaptureSessionConfig {
        CaptureSessionConfig {
            target,
            target_fps: 500,
            frame_wait: Duration::from_millis(1),
            mailbox: MailboxConfig { max_frames: 3 },
            max_consecutive_errors: 5,
            error_backoff: Duration::from_millis(1),
            process_sample_interval: Duration::from_millis(10),
        }
    }

    fn wait_until(mut predicate: impl FnMut() -> bool) -> bool {
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline {
            if predicate() {
                return true;
            }
            thread::sleep(Duration::from_millis(2));
        }
        predicate()
    }

    #[test]
    fn start_capture_stop_lifecycle() {
        let handle = SourceHandle::new();
        let target = SessionTarget::Monitor(MonitorId::new(1));
        let mut session =
            CaptureSession::start(config(target), handle.factory()).expect("session starts");
        assert!(session.is_running());
        assert!(matches!(
            session.snapshot().state,
            SessionState::Running {
                target: LiveCaptureTarget::Monitor(_)
            }
        ));

        assert!(wait_until(|| session
            .snapshot()
            .performance
            .frames_captured
            >= 5));
        let record = session.mailbox().latest().expect("published frame");
        assert!(record.captured_at_ns() > 0);
        assert!(record.captured_at_ns() <= record.received_at_ns);
        let snapshot = session.stop();
        assert!(!session.is_running());
        assert_eq!(
            snapshot.state,
            SessionState::Stopped {
                reason: StopReason::Requested
            }
        );
        assert!(snapshot.performance.frames_captured >= 5);
        assert_eq!(
            snapshot.performance.native_sessions_created, 1,
            "the live source must be reused, not recreated per frame"
        );
        assert!(snapshot.performance.frame_wait_configured);
        assert_eq!(
            snapshot.mailbox.overwritten,
            snapshot.performance.frames_overwritten
        );
        assert!(snapshot.mailbox.len <= 3);
    }

    #[test]
    fn slow_consumer_never_grows_the_mailbox() {
        let handle = SourceHandle::new();
        let mut session = CaptureSession::start(
            config(SessionTarget::Monitor(MonitorId::new(1))),
            handle.factory(),
        )
        .expect("session starts");

        // The test never reads the mailbox while capture runs.
        assert!(wait_until(|| session
            .snapshot()
            .performance
            .frames_captured
            >= 300));
        let snapshot = session.stop();
        assert!(snapshot.mailbox.len <= 3);
        assert!(snapshot.mailbox.total_bytes <= 3 * 4 * 4 * 4);
        assert!(snapshot.mailbox.overwritten > 0);
        assert_eq!(
            snapshot.performance.frames_overwritten,
            snapshot.mailbox.overwritten
        );
    }

    #[test]
    fn topology_error_recovers_and_capture_continues() {
        let mut handle = SourceHandle::new();
        handle.config.fail_first = 2;
        let mut session = CaptureSession::start(
            config(SessionTarget::PrimaryMonitor),
            handle.factory(),
        )
        .expect("session starts");

        assert!(wait_until(|| session
            .snapshot()
            .performance
            .frames_captured
            >= 5));
        let running = session.snapshot();
        assert_eq!(running.performance.capture_errors, 2);
        assert_eq!(running.performance.topology_events, 2);
        assert_eq!(running.performance.recoveries, 2);
        assert!(matches!(running.state, SessionState::Running { .. }));
        let final_snapshot = session.stop();
        assert!(final_snapshot.performance.frames_captured >= 5);
    }

    #[test]
    fn repeated_errors_fail_the_session_with_the_cause() {
        let mut handle = SourceHandle::new();
        handle.config.fail_always = true;
        let target = SessionTarget::Monitor(MonitorId::new(1));
        let mut session = CaptureSession::start(config(target), handle.factory())
            .expect("session initializes; failures happen during capture");

        assert!(wait_until(|| matches!(
            session.snapshot().state,
            SessionState::Failed { .. }
        )));
        let snapshot = session.stop();
        match snapshot.state {
            SessionState::Failed { error } => {
                assert!(matches!(error, Error::MonitorNotFound { .. }));
            }
            other => panic!("expected Failed, got {other:?}"),
        }
        assert!(snapshot.performance.capture_errors >= 5);
        assert!(snapshot.performance.topology_events >= 5);
    }

    #[test]
    fn missing_explicit_monitor_is_a_clear_start_error() {
        let handle = SourceHandle::new();
        let target = SessionTarget::Monitor(MonitorId::new(999));
        match CaptureSession::start(config(target), handle.factory()) {
            Err(Error::MonitorNotFound { detail }) => {
                assert!(detail.contains("999"), "unexpected detail: {detail}");
            }
            other => panic!("expected MonitorNotFound, got {:?}", other.map(|_| "session")),
        }
    }

    #[test]
    fn initialization_failure_is_returned_by_start() {
        let mut handle = SourceHandle::new();
        handle.config.fail_initialization = true;
        match CaptureSession::start(
            config(SessionTarget::PrimaryMonitor),
            handle.factory(),
        ) {
            Err(Error::BackendUnavailable { backend, .. }) => {
                assert_eq!(backend, "scripted-test");
            }
            other => panic!("expected BackendUnavailable, got {:?}", other.map(|_| "session")),
        }
    }

    #[test]
    fn dropping_the_session_stops_the_capture_thread() {
        let handle = SourceHandle::new();
        let dropped = Arc::clone(&handle.dropped);
        let session = CaptureSession::start(
            config(SessionTarget::Monitor(MonitorId::new(1))),
            handle.factory(),
        )
        .expect("session starts");
        let mailbox = Arc::clone(session.mailbox());
        assert!(wait_until(|| mailbox.len() > 0));
        drop(session);
        assert!(wait_until(|| dropped.load(Ordering::SeqCst)));
    }

    #[test]
    fn region_target_frames_carry_the_region() {
        let handle = SourceHandle::new();
        let region = Rect::virtual_desktop(2, 3, 6, 5);
        let mut session =
            CaptureSession::start(config(SessionTarget::Region(region)), handle.factory())
                .expect("session starts");
        assert!(wait_until(|| session.mailbox().latest().is_some()));

        let record = session.mailbox().latest().expect("latest frame");
        assert_eq!(record.region, region);
        assert_eq!(record.frame.width(), 6);
        assert_eq!(record.frame.height(), 5);
        assert_eq!(record.frame.origin_x(), 2);
        assert_eq!(record.frame.origin_y(), 3);

        let snapshot = session.stop();
        assert_eq!(
            snapshot.state,
            SessionState::Stopped {
                reason: StopReason::Requested
            }
        );
    }

    #[test]
    fn process_sampler_is_recorded() {
        struct TestSampler {
            calls: u64,
        }
        impl ProcessSampler for TestSampler {
            fn sample(&mut self) -> Result<ProcessSample, Error> {
                self.calls += 1;
                Ok(ProcessSample {
                    cpu_percent: 5.0 * self.calls as f64,
                    memory_bytes: 1024 * self.calls,
                })
            }
        }

        let handle = SourceHandle::new();
        let mut session = CaptureSession::start_with_sampler(
            config(SessionTarget::Monitor(MonitorId::new(1))),
            handle.factory(),
            Some(Box::new(TestSampler { calls: 0 })),
        )
        .expect("session starts");
        assert!(wait_until(|| session
            .snapshot()
            .performance
            .cpu_percent
            .is_some()));
        let snapshot = session.stop();
        let cpu = snapshot.performance.cpu_percent.expect("cpu samples");
        assert!(cpu.count >= 1);
        let memory = snapshot.performance.memory_bytes.expect("memory samples");
        assert!(memory.count >= 1);
        assert_eq!(snapshot.performance.process_sample_errors, 0);
    }

    fn window_info(id: WindowId, minimized: bool) -> WindowInfo {
        WindowInfo {
            id,
            handle: WindowHandle::new(0x100 + id.raw()),
            process_id: 42,
            process_creation_time: 1_000,
            class_name: "Notepad".to_string(),
            title: "Untitled - Notepad".to_string(),
            bounds: Rect::virtual_desktop(0, 0, 4, 4),
            client_bounds: Rect::virtual_desktop(0, 0, 4, 4),
            is_visible: true,
            is_minimized: minimized,
            monitor_id: Some(MonitorId::new(1)),
        }
    }

    fn window_target(id: WindowId) -> SessionTarget {
        SessionTarget::Window(WindowSessionTarget::new(id).with_mode(WindowCaptureMode::ClientArea))
    }

    #[test]
    fn window_session_captures_window_frames_and_binds_feedback() {
        let id = WindowId::new(7);
        let mut handle = SourceHandle::new();
        let info = window_info(id, false);
        handle.config.window = Some(info.clone());

        let mut session = CaptureSession::start(
            config(window_target(id)),
            handle.factory(),
        )
        .expect("window session starts");
        assert!(wait_until(|| session
            .snapshot()
            .performance
            .frames_captured
            >= 3));

        let record = session.mailbox().latest().expect("window frame");
        assert_eq!(record.frame.window_id(), Some(id));
        assert_eq!(record.frame.capture_source(), CaptureSource::WindowSurface);
        assert_eq!(record.frame.window_identity(), Some(info.identity()));
        assert!(matches!(
            session.snapshot().state,
            SessionState::Running {
                target: LiveCaptureTarget::Window(_)
            }
        ));

        let mut feedback_config = crate::ActionFeedbackConfig::default();
        feedback_config.mode = crate::FeedbackMode::Window;
        let feedback = session
            .feedback_session(feedback_config)
            .expect("feedback session");
        assert_eq!(feedback.window(), Some(info.identity()));

        let snapshot = session.stop();
        assert_eq!(
            snapshot.state,
            SessionState::Stopped {
                reason: StopReason::Requested
            }
        );
        assert!(snapshot.performance.frames_captured >= 3);
    }

    #[test]
    fn window_session_fails_terminally_when_the_window_disappears() {
        let id = WindowId::new(8);
        let mut handle = SourceHandle::new();
        handle.config.window = Some(window_info(id, false));
        handle.config.fail_always = true;
        handle.config.fail_error = Error::window_not_found("scripted window closed");

        let mut session = CaptureSession::start(
            config(window_target(id)),
            handle.factory(),
        )
        .expect("session starts; the window exists at resolution time");
        assert!(wait_until(|| !session.is_running()));
        let snapshot = session.stop();
        match &snapshot.state {
            SessionState::Failed { error: Error::WindowNotFound { detail } } => {
                assert!(detail.contains("scripted window closed"));
            }
            other => panic!("expected terminal WindowNotFound, got {other:?}"),
        }
    }

    #[test]
    fn window_session_fails_terminally_when_the_identity_changes() {
        let id = WindowId::new(9);
        let mut handle = SourceHandle::new();
        handle.config.window = Some(window_info(id, false));
        handle.config.fail_always = true;
        handle.config.fail_error = Error::window_identity_changed("scripted handle recycled");

        let mut session = CaptureSession::start(
            config(window_target(id)),
            handle.factory(),
        )
        .expect("session starts");
        assert!(wait_until(|| !session.is_running()));
        let snapshot = session.stop();
        match &snapshot.state {
            SessionState::Failed { error: Error::WindowIdentityChanged { detail } } => {
                assert!(detail.contains("scripted handle recycled"));
            }
            other => panic!("expected terminal WindowIdentityChanged, got {other:?}"),
        }
    }

    #[test]
    fn window_session_recovers_after_a_minimized_window_is_restored() {
        let id = WindowId::new(10);
        let mut handle = SourceHandle::new();
        handle.config.window = Some(window_info(id, false));
        handle.config.fail_first = 3;
        handle.config.fail_error = Error::window_minimized("scripted window minimized");

        let mut session = CaptureSession::start(
            config(window_target(id)),
            handle.factory(),
        )
        .expect("session starts");
        assert!(wait_until(|| session
            .snapshot()
            .performance
            .frames_captured
            >= 1));
        let snapshot = session.stop();
        assert_eq!(
            snapshot.state,
            SessionState::Stopped {
                reason: StopReason::Requested
            }
        );
        assert_eq!(snapshot.performance.capture_errors, 3);
    }

    #[test]
    fn window_session_start_rejects_a_missing_or_minimized_window() {
        let id = WindowId::new(11);
        let handle = SourceHandle::new();
        match CaptureSession::start(config(window_target(id)), handle.factory()) {
            Err(Error::WindowNotFound { detail }) => {
                assert!(detail.contains("not present"), "detail: {detail}");
            }
            other => panic!("expected WindowNotFound, got {:?}", other.map(|_| "session")),
        }

        let mut handle = SourceHandle::new();
        handle.config.window = Some(window_info(id, true));
        match CaptureSession::start(config(window_target(id)), handle.factory()) {
            Err(Error::WindowMinimized { detail }) => {
                assert!(detail.contains("minimized"), "detail: {detail}");
            }
            other => panic!("expected WindowMinimized, got {:?}", other.map(|_| "session")),
        }
    }

    #[test]
    fn invalid_configuration_is_rejected() {
        let handle = SourceHandle::new();
        let mut invalid = config(SessionTarget::PrimaryMonitor);
        invalid.target_fps = 0;
        assert!(CaptureSession::start(invalid, handle.factory()).is_err());

        let handle = SourceHandle::new();
        let mut invalid = config(SessionTarget::PrimaryMonitor);
        invalid.mailbox.max_frames = 0;
        assert!(CaptureSession::start(invalid, handle.factory()).is_err());

        let handle = SourceHandle::new();
        let mut invalid = config(SessionTarget::PrimaryMonitor);
        invalid.max_consecutive_errors = 0;
        assert!(CaptureSession::start(invalid, handle.factory()).is_err());

        let handle = SourceHandle::new();
        let invalid = config(SessionTarget::Region(Rect::virtual_desktop(0, 0, 0, 5)));
        assert!(CaptureSession::start(invalid, handle.factory()).is_err());
    }
}
