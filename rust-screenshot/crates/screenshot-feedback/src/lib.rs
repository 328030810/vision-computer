//! Persistent capture sessions, a bounded latest-frame mailbox, capture
//! performance tracking, and action-completion screenshot feedback.
//!
//! This crate is the resident-capture layer between the Windows backends and a
//! consumer such as an automation agent:
//!
//! * [`CaptureSession`] owns one [`LiveCaptureBackend`](screenshot_core::LiveCaptureBackend)
//!   on a dedicated thread and captures continuously. The backend keeps its
//!   WGC session or DXGI duplication alive across frames; it is not recreated
//!   per frame.
//! * [`LatestFrameMailbox`] retains at most a configured number of recent
//!   frames (three by default). Publishing when full evicts the oldest frame,
//!   so a slow consumer never causes an unbounded backlog or unbounded memory.
//! * [`PerformanceTracker`] records frame-wait time, capture latency, buffer
//!   copy time, frame rate, dropped frames, and optional process CPU/memory
//!   samples, with lifetime averages and median/P95/P99 over a bounded recent
//!   sample window.
//! * [`ActionFeedbackSession`] receives [`ActionCompleted`]/[`ActionFailed`]
//!   events from an external action executor, records the completion-time
//!   frame baseline, waits for a frame that is provably post-action, and
//!   returns [`ActionFeedback`] with the post-action frame. Old pixels
//!   republished with new frame ids are rejected; timeouts are explicit
//!   errors. The default [`FreshnessPolicy::PostActionCapture`] returns the
//!   next frame whose capture started after the action completed, even when
//!   the captured content is unchanged; [`FreshnessPolicy::NewContent`] is
//!   the opt-in strict change-detection rule. Full-frame, action-region,
//!   and window modes, optional stability detection, and deferred ("mailbox
//!   mode") waits are supported.
//!
//! The crate contains no Windows API calls and no action executor; it depends
//! only on `screenshot-core`.
//!
//! # Example
//!
//! ```ignore
//! // Requires `screenshot-windows`, which this platform-neutral crate does not
//! // depend on. See `crates/screenshot-windows/tests/phase4_desktop.rs`.
//! use screenshot_feedback::{CaptureSession, CaptureSessionConfig, SessionTarget};
//! use screenshot_windows::WindowsCapture;
//! use std::time::Duration;
//!
//! let config = CaptureSessionConfig {
//!     target: SessionTarget::PrimaryMonitor,
//!     target_fps: 30,
//!     frame_wait: Duration::from_millis(5),
//!     ..Default::default()
//! };
//! let mut session = CaptureSession::start(config, || WindowsCapture::new_auto())?;
//!
//! // Consumer: always reads the newest frame; the mailbox stays bounded.
//! if let Some(frame) = session.mailbox().latest() {
//!     println!("frame {} at {}", frame.frame_id(), frame.timestamp_ns());
//! }
//!
//! let summary = session.stop();
//! println!("captured {} frames, {} overwritten", summary.performance.frames_captured,
//!          summary.performance.frames_overwritten);
//! # Ok::<(), screenshot_core::Error>(())
//! ```
#![forbid(unsafe_code)]
#![deny(missing_docs)]

pub mod action_event;
pub mod feedback;
pub mod mailbox;
pub mod metrics;
pub mod process;
pub mod session;
pub mod stability;
pub mod synchronizer;

pub use action_event::{ActionCompleted, ActionFailed, ActionId, ActionKind};
pub use feedback::{
    ActionFeedback, ActionFeedbackConfig, ActionFeedbackSession, ActionOutcome, FeedbackError,
    FeedbackMode,
};
pub use mailbox::{
    FrameRecord, LatestFrameMailbox, MailboxConfig, MailboxStats, PublishOutcome,
    DEFAULT_MAILBOX_CAPACITY,
};
pub use metrics::{
    DistributionSummary, FrameTiming, PerformanceSnapshot, PerformanceTracker,
    RECENT_SAMPLE_CAPACITY,
};
pub use process::{ProcessSample, ProcessSampler};
pub use session::{
    CaptureSession, CaptureSessionConfig, SessionSnapshot, SessionState, SessionTarget,
    StopReason, WindowSessionTarget,
};
pub use stability::{
    compare_frames, PixelDiff, StabilityConfig, StabilityError, StabilityReport,
};
pub use synchronizer::{
    BaselineBasis, DeferredAction, FrameBaseline, FreshnessPolicy, StaleFrameReason,
    MAX_COMPLETION_AGE_NS,
};

use std::sync::OnceLock;
use std::time::Instant;

/// Returns a monotonic timestamp in nanoseconds for mailbox metadata.
///
/// The clock starts at the first call in this process. It is independent of
/// the backend frame clock; only differences within this clock are meaningful.
/// Backend frame timestamps remain authoritative for capture timing.
pub fn monotonic_now_ns() -> u64 {
    static START: OnceLock<Instant> = OnceLock::new();
    let start = START.get_or_init(Instant::now);
    u64::try_from(start.elapsed().as_nanos()).unwrap_or(u64::MAX)
}
