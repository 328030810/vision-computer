//! Action feedback: turn a completion event into the first verified
//! post-action frame.
//!
//! [`ActionFeedbackSession`] connects an external action executor to a running
//! [`CaptureSession`](crate::CaptureSession)'s mailbox:
//!
//! 1. the executor performs an action and submits [`ActionCompleted`];
//! 2. the feedback layer records the frame baseline at completion time;
//! 3. it waits (bounded by [`ActionFeedbackConfig::new_frame_timeout`]) for a
//!    frame that passes the baseline rule;
//! 4. optionally waits for the image to stabilize;
//! 5. returns [`ActionFeedback`] with the action id, frame id, timings, and
//!    the post-action pixels (full frame or the action region).
//!
//! A timeout is an error. A frame that is not strictly newer than the baseline
//! is never returned as a success. A failed action returns an immediate,
//! explicit unsuccessful feedback without capturing a frame. None of this
//! blocks the capture thread: the waiter only reads the bounded mailbox.

use crate::action_event::{ActionCompleted, ActionFailed, ActionId, ActionKind};
use crate::mailbox::{FrameRecord, LatestFrameMailbox};
use crate::stability::{
    wait_for_stability, StabilityConfig, StabilityError, StabilityReport,
};
use crate::synchronizer::{
    wait_for_new_frame, BaselineBasis, DeferredAction, FrameBaseline, FreshnessPolicy,
    StaleFrameReason,
};
use screenshot_core::{
    CaptureSource, CoordinateSpace, Error, Frame, FrameBuffer, FrameParams, Rect, WindowId,
    WindowIdentity,
};
use std::fmt;
use std::sync::Arc;
use std::time::Duration;

/// What part of the captured frame a feedback result contains.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
#[non_exhaustive]
pub enum FeedbackMode {
    /// Return the complete frame produced by the capture session (a full
    /// monitor frame for the default session).
    #[default]
    Full,
    /// Return only the action's `target_region`, cropped from the post-action
    /// frame. The region must be in virtual-desktop physical pixels and fully
    /// contained in the frame.
    Region,
    /// Return the full frame of a window-targeted capture session.
    ///
    /// This mode requires the feedback session to be bound to a window
    /// identity (see [`ActionFeedbackSession::new_for_window`] or
    /// [`CaptureSession::feedback_session`](crate::CaptureSession::feedback_session)).
    /// The returned frame must carry the same window identity, and an
    /// [`ActionCompleted::target_window_id`] supplied by the executor must
    /// match it. A desktop-crop fallback frame is accepted but reports
    /// [`CaptureSource::DesktopRegion`] rather than
    /// [`CaptureSource::WindowSurface`].
    Window,
}

impl fmt::Display for FeedbackMode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Full => f.write_str("full"),
            Self::Region => f.write_str("region"),
            Self::Window => f.write_str("window"),
        }
    }
}

/// Configuration for action feedback.
#[derive(Debug, Clone, PartialEq)]
pub struct ActionFeedbackConfig {
    /// Maximum time to wait for a frame newer than the completion baseline.
    /// The default is 2 seconds. Expiry is reported as
    /// [`FeedbackError::Timeout`]; no old frame is returned.
    pub new_frame_timeout: Duration,
    /// Polling interval while waiting for a new frame.
    pub poll_interval: Duration,
    /// Whether feedback contains the full frame or the action region.
    pub mode: FeedbackMode,
    /// What makes a frame acceptable as the post-action frame.
    ///
    /// The default is [`FreshnessPolicy::PostActionCapture`]: the returned
    /// frame must have been captured after the action completed, but its
    /// pixels may be unchanged. Use [`FreshnessPolicy::NewContent`] to require
    /// a new compositor delivery (strict change detection).
    pub freshness: FreshnessPolicy,
    /// Optional stability detection after the first new frame.
    pub stability: StabilityConfig,
}

impl Default for ActionFeedbackConfig {
    fn default() -> Self {
        Self {
            new_frame_timeout: Duration::from_secs(2),
            poll_interval: Duration::from_millis(2),
            mode: FeedbackMode::Full,
            freshness: FreshnessPolicy::PostActionCapture,
            stability: StabilityConfig::default(),
        }
    }
}

impl ActionFeedbackConfig {
    /// Validates the configuration.
    ///
    /// # Errors
    ///
    /// Returns [`FeedbackError::InvalidArgument`] for a zero polling interval
    /// or an invalid stability configuration.
    pub fn validate(&self) -> Result<(), FeedbackError> {
        if self.poll_interval.is_zero() {
            return Err(FeedbackError::InvalidArgument {
                detail: "feedback poll_interval must be greater than zero".to_string(),
            });
        }
        self.stability
            .validate()
            .map_err(|error| FeedbackError::InvalidArgument {
                detail: error.to_string(),
            })
    }
}

/// What the action executor reported.
#[derive(Debug, Clone, PartialEq, Eq)]
#[non_exhaustive]
pub enum ActionOutcome {
    /// The action completed. A post-action frame is attached to the feedback.
    Completed {
        /// Optional executor summary copied from [`ActionCompleted`].
        summary: Option<String>,
    },
    /// The action failed. No frame is captured or returned.
    Failed {
        /// Executor-defined error code.
        error_code: String,
        /// Human-readable failure description.
        error_message: String,
        /// Monotonic failure timestamp from [`ActionFailed`].
        failed_at_ns: u64,
    },
}

impl ActionOutcome {
    /// Returns whether the action itself completed successfully.
    ///
    /// For a completed action, the feedback's `success` additionally requires
    /// that a verified new frame was captured.
    pub fn completed(&self) -> bool {
        matches!(self, Self::Completed { .. })
    }
}

/// The result returned to the agent for one action.
///
/// `success` is `true` only when the action completed **and** a frame strictly
/// newer than the completion baseline was captured. On failure or timeout the
/// caller receives either an explicit unsuccessful feedback (`ActionFailed`)
/// or a [`FeedbackError`]; an old frame is never attached.
#[derive(Debug, Clone)]
pub struct ActionFeedback {
    /// Correlation identifier from the action event.
    pub action_id: ActionId,
    /// Action kind from the event.
    pub action_type: ActionKind,
    /// Whether the action completed and a verified new frame was captured.
    pub success: bool,
    /// What the executor reported.
    pub action_result: ActionOutcome,
    /// The post-action frame. `None` for a failed action.
    pub frame: Option<Arc<Frame>>,
    /// Backend frame id of the returned frame.
    pub frame_id: Option<u64>,
    /// Backend monotonic timestamp of the returned frame.
    pub frame_timestamp_ns: Option<u64>,
    /// Monotonic mailbox receive time of the returned frame.
    pub frame_received_at_ns: Option<u64>,
    /// Monotonic time at which the returned frame's capture started.
    ///
    /// Under [`FreshnessPolicy::PostActionCapture`] this is at or after the
    /// action completion barrier even when the frame's pixels are unchanged.
    pub frame_captured_at_ns: Option<u64>,
    /// Virtual-desktop area of the returned frame (the action region when
    /// [`ActionFeedback::feedback_mode`] is [`FeedbackMode::Region`]).
    pub frame_region: Option<Rect>,
    /// Baseline frame id that the returned frame must be strictly newer than.
    pub baseline_frame_id: Option<u64>,
    /// How the baseline was selected.
    pub baseline_basis: BaselineBasis,
    /// Action completion to returned frame, in milliseconds.
    ///
    /// Uses the event's completion timestamp when
    /// [`ActionFeedback::baseline_basis`] is
    /// [`BaselineBasis::CompletionTimestamp`]; otherwise measures from when
    /// the feedback layer received the event.
    pub latency_ms: f64,
    /// Time from the start of this feedback wait to the returned frame, in
    /// milliseconds. For deferred feedback the wait starts at `resolve`.
    pub wait_duration_ms: f64,
    /// Completion-event timestamp to returned frame, in milliseconds, when
    /// the event timestamp is usable on the feedback process's monotonic
    /// clock. `None` when clocks cannot be compared.
    pub event_to_frame_ms: Option<f64>,
    /// Requested feedback mode.
    pub feedback_mode: FeedbackMode,
    /// Policy that accepted the returned frame.
    pub freshness: FreshnessPolicy,
    /// Provenance of the returned pixels, copied from the frame.
    pub capture_source: Option<CaptureSource>,
    /// Window the action targeted, when known.
    ///
    /// This is the executor-supplied [`ActionCompleted::target_window_id`],
    /// or the capture session's window for a window-targeted session.
    pub target_window_id: Option<WindowId>,
    /// Identity of the window the returned frame was captured from, when the
    /// frame is a window capture (native surface or opted-in desktop crop).
    pub window_identity: Option<WindowIdentity>,
    /// Stability report when stability detection was enabled.
    pub stability: Option<StabilityReport>,
    /// Whether the frame wait was deferred until `resolve` was called.
    pub deferred: bool,
    /// Explicit error for an unsuccessful feedback.
    pub error: Option<FeedbackError>,
}

/// Errors produced by the action-feedback API.
///
/// Timeouts and stale-frame rejection are separate variants so a caller can
/// distinguish "nothing changed after the action" from "the action failed" and
/// from "the request was invalid".
#[derive(Debug, Clone, PartialEq)]
#[non_exhaustive]
pub enum FeedbackError {
    /// The request arguments or configuration are invalid.
    InvalidArgument {
        /// Human-readable explanation.
        detail: String,
    },
    /// No frame newer than the baseline arrived before the deadline.
    ///
    /// This includes the case where the capture session kept republishing the
    /// pre-action pixels with new frame ids: those records are reported through
    /// `last_rejected` but are never returned as success.
    Timeout {
        /// Action whose feedback timed out.
        action_id: ActionId,
        /// Configured deadline.
        timeout: Duration,
        /// Baseline frame id, when a baseline frame existed.
        baseline_frame_id: Option<u64>,
        /// How the baseline was selected.
        baseline_basis: BaselineBasis,
        /// Frame id of the newest rejected candidate, when one was seen.
        last_candidate_frame_id: Option<u64>,
        /// Why the newest candidate was rejected.
        last_rejected: Option<StaleFrameReason>,
    },
    /// The selected frame failed the strict newness rule.
    ///
    /// This is a defensive error: the waiter itself never returns a stale
    /// record, but the final validation makes it impossible for a future
    /// change to pass an old frame off as new.
    StaleFrame {
        /// Action whose feedback was rejected.
        action_id: ActionId,
        /// Baseline frame id, when a baseline frame existed.
        baseline_frame_id: Option<u64>,
        /// Rejected candidate frame id.
        candidate_frame_id: u64,
        /// Which ordering rule failed.
        reason: StaleFrameReason,
    },
    /// The requested region is not fully contained in the captured frame.
    RegionOutOfBounds {
        /// Action whose region was invalid for the frame.
        action_id: ActionId,
        /// Requested virtual-desktop region.
        requested: Rect,
        /// Area actually covered by the frame.
        frame: Rect,
    },
    /// The action executor reported that the action failed.
    ///
    /// This is carried in an unsuccessful [`ActionFeedback`] (returned as
    /// `Ok`), so the failure is delivered through the normal feedback channel.
    ActionFailed {
        /// Action that failed.
        action_id: ActionId,
        /// Executor-defined error code.
        error_code: String,
        /// Human-readable failure description.
        error_message: String,
    },
    /// The action targeted a different window than the capture session.
    WindowMismatch {
        /// Action whose target did not match.
        action_id: ActionId,
        /// Window bound to the capture session.
        expected: WindowId,
        /// Window supplied by the executor, when one was supplied.
        actual: Option<WindowId>,
    },
    /// A window-mode feedback frame did not prove it came from the target
    /// window.
    ///
    /// This is defensive: it indicates that the capture session was not
    /// window-targeted, or that its frames carry no or a different identity.
    WindowFrameMismatch {
        /// Action whose frame was rejected.
        action_id: ActionId,
        /// Human-readable explanation.
        detail: String,
    },
}

impl fmt::Display for FeedbackError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidArgument { detail } => write!(f, "invalid feedback request: {detail}"),
            Self::Timeout {
                action_id,
                timeout,
                baseline_frame_id,
                baseline_basis,
                last_candidate_frame_id,
                last_rejected,
            } => {
                write!(
                    f,
                    "{action_id} timed out after {timeout:?} waiting for a frame newer than \
                     baseline {baseline_frame_id:?} (baseline basis: {baseline_basis})"
                )?;
                if let Some(candidate) = last_candidate_frame_id {
                    write!(f, "; newest candidate was frame {candidate}")?;
                    if let Some(reason) = last_rejected {
                        write!(f, ", rejected because {reason}")?;
                    }
                }
                Ok(())
            }
            Self::StaleFrame {
                action_id,
                baseline_frame_id,
                candidate_frame_id,
                reason,
            } => write!(
                f,
                "{action_id}: frame {candidate_frame_id} is not newer than baseline \
                 {baseline_frame_id:?}: {reason}"
            ),
            Self::RegionOutOfBounds {
                action_id,
                requested,
                frame,
            } => write!(
                f,
                "{action_id}: region {requested:?} is not fully contained in frame {frame:?}"
            ),
            Self::ActionFailed {
                action_id,
                error_code,
                error_message,
            } => write!(
                f,
                "{action_id} failed ({error_code}): {error_message}"
            ),
            Self::WindowMismatch {
                action_id,
                expected,
                actual,
            } => write!(
                f,
                "{action_id} targeted window {actual:?}, but the capture session is bound \
                 to window {expected}"
            ),
            Self::WindowFrameMismatch { action_id, detail } => {
                write!(f, "{action_id} window frame rejected: {detail}")
            }
        }
    }
}

impl std::error::Error for FeedbackError {}

impl From<StabilityError> for FeedbackError {
    fn from(error: StabilityError) -> Self {
        Self::InvalidArgument {
            detail: error.to_string(),
        }
    }
}

/// Action-feedback API for one running capture session.
///
/// The session holds an `Arc` to the mailbox and an immutable configuration,
/// so it is safe to share across threads. Concurrent actions each capture
/// their own baseline and keep their
/// own `action_id`; they do not serialize and may receive the same frame if
/// both complete close together. Feedbacks are ordered by the order in which
/// `submit_completed`/`resolve` observed qualifying frames, not by caller
/// arrival.
pub struct ActionFeedbackSession {
    mailbox: Arc<LatestFrameMailbox>,
    config: ActionFeedbackConfig,
    window: Option<WindowIdentity>,
}

impl ActionFeedbackSession {
    /// Creates a feedback session over a capture session's mailbox.
    ///
    /// # Errors
    ///
    /// Returns [`FeedbackError::InvalidArgument`] when the configuration is
    /// invalid.
    pub fn new(
        mailbox: Arc<LatestFrameMailbox>,
        config: ActionFeedbackConfig,
    ) -> Result<Self, FeedbackError> {
        config.validate()?;
        Ok(Self {
            mailbox,
            config,
            window: None,
        })
    }

    /// Creates a feedback session bound to a window-targeted capture session.
    ///
    /// [`FeedbackMode::Window`] uses this identity to prove that returned
    /// frames belong to the target window and to reject actions that target a
    /// different window.
    ///
    /// # Errors
    ///
    /// Returns [`FeedbackError::InvalidArgument`] when the configuration is
    /// invalid.
    pub fn new_for_window(
        mailbox: Arc<LatestFrameMailbox>,
        config: ActionFeedbackConfig,
        window: WindowIdentity,
    ) -> Result<Self, FeedbackError> {
        config.validate()?;
        Ok(Self {
            mailbox,
            config,
            window: Some(window),
        })
    }

    /// Returns the feedback configuration.
    pub fn config(&self) -> &ActionFeedbackConfig {
        &self.config
    }

    /// Returns the window identity this feedback session is bound to, if any.
    pub fn window(&self) -> Option<WindowIdentity> {
        self.window
    }

    /// Returns the shared mailbox being consumed.
    pub fn mailbox(&self) -> &Arc<LatestFrameMailbox> {
        &self.mailbox
    }

    /// Handles a completed action and blocks until a verified post-action
    /// frame is available.
    ///
    /// The baseline is the frame current at `event.completed_at_ns` when that
    /// timestamp is usable on this process's monotonic clock, otherwise the
    /// newest frame when the event is received (reported through
    /// [`ActionFeedback::baseline_basis`]).
    ///
    /// # Errors
    ///
    /// Returns [`FeedbackError::Timeout`] when no newer frame arrives within
    /// the configured timeout, [`FeedbackError::StaleFrame`] if the final
    /// newness check fails, [`FeedbackError::RegionOutOfBounds`] for a region
    /// mode crop that does not fit, and [`FeedbackError::InvalidArgument`] for
    /// invalid requests.
    pub fn submit_completed(
        &self,
        event: ActionCompleted,
    ) -> Result<ActionFeedback, FeedbackError> {
        self.region_for(&event)?;
        let completion_received_at_ns = crate::monotonic_now_ns();
        let baseline = FrameBaseline::capture_at(&self.mailbox, event.completed_at_ns);
        let outcome = wait_for_new_frame(
            &self.mailbox,
            &baseline,
            self.config.freshness,
            self.config.new_frame_timeout,
            self.config.poll_interval,
        )
        .map_err(|timeout| FeedbackError::Timeout {
            action_id: event.action_id,
            timeout: self.config.new_frame_timeout,
            baseline_frame_id: baseline.frame_id,
            baseline_basis: baseline.basis,
            last_candidate_frame_id: timeout.last_candidate_frame_id,
            last_rejected: timeout.last_rejected,
        })?;

        self.finish(
            event,
            baseline,
            outcome.record,
            completion_received_at_ns,
            completion_received_at_ns,
            false,
        )
    }

    /// Produces immediate explicit feedback for a failed action.
    ///
    /// No frame is captured, waited for, or fabricated. `latency_ms` and
    /// `wait_duration_ms` are zero; the failure timestamps and error are
    /// carried on the feedback.
    pub fn submit_failed(&self, event: ActionFailed) -> ActionFeedback {
        ActionFeedback {
            action_id: event.action_id,
            action_type: event.action_type,
            success: false,
            action_result: ActionOutcome::Failed {
                error_code: event.error_code.clone(),
                error_message: event.error_message.clone(),
                failed_at_ns: event.failed_at_ns,
            },
            frame: None,
            frame_id: None,
            frame_timestamp_ns: None,
            frame_received_at_ns: None,
            frame_captured_at_ns: None,
            frame_region: None,
            baseline_frame_id: None,
            baseline_basis: BaselineBasis::ReceiptTime,
            latency_ms: 0.0,
            wait_duration_ms: 0.0,
            event_to_frame_ms: None,
            feedback_mode: self.config.mode,
            freshness: self.config.freshness,
            capture_source: None,
            target_window_id: self.window.map(|window| window.id),
            window_identity: self.window,
            stability: None,
            deferred: false,
            error: Some(FeedbackError::ActionFailed {
                action_id: event.action_id,
                error_code: event.error_code,
                error_message: event.error_message,
            }),
        }
    }

    /// Records the completion baseline and returns a deferred ticket.
    ///
    /// Nothing blocks. The agent can call [`ActionFeedbackSession::resolve`]
    /// later; the baseline is still the frame current at action completion,
    /// so the resolved frame is proved to be post-action. This is the "smart
    /// deferred"/mailbox mode.
    ///
    /// # Errors
    ///
    /// Returns [`FeedbackError::InvalidArgument`] for a Region request without
    /// a valid virtual-desktop `target_region`.
    pub fn begin_deferred(
        &self,
        event: ActionCompleted,
    ) -> Result<DeferredAction, FeedbackError> {
        self.region_for(&event)?;
        let completion_received_at_ns = crate::monotonic_now_ns();
        let baseline = FrameBaseline::capture_at(&self.mailbox, event.completed_at_ns);
        Ok(DeferredAction::new(
            event,
            baseline,
            completion_received_at_ns,
        ))
    }

    /// Resolves a deferred completion, waiting for a verified new frame.
    ///
    /// The wait starts now and is bounded by the configured timeout. If a
    /// qualifying frame already arrived while the ticket was deferred, the
    /// result is immediate.
    ///
    /// # Errors
    ///
    /// See [`ActionFeedbackSession::submit_completed`].
    pub fn resolve(&self, deferred: &DeferredAction) -> Result<ActionFeedback, FeedbackError> {
        let wait_started_at_ns = crate::monotonic_now_ns();
        let baseline = deferred.baseline();
        let outcome = wait_for_new_frame(
            &self.mailbox,
            &baseline,
            self.config.freshness,
            self.config.new_frame_timeout,
            self.config.poll_interval,
        )
        .map_err(|timeout| FeedbackError::Timeout {
            action_id: deferred.action_id(),
            timeout: self.config.new_frame_timeout,
            baseline_frame_id: baseline.frame_id,
            baseline_basis: baseline.basis,
            last_candidate_frame_id: timeout.last_candidate_frame_id,
            last_rejected: timeout.last_rejected,
        })?;

        self.finish(
            deferred.event().clone(),
            baseline,
            outcome.record,
            deferred.completion_received_at_ns(),
            wait_started_at_ns,
            true,
        )
    }

    fn region_for(&self, event: &ActionCompleted) -> Result<Option<Rect>, FeedbackError> {
        match self.config.mode {
            FeedbackMode::Full => Ok(None),
            FeedbackMode::Window => {
                let expected = self.window.ok_or_else(|| FeedbackError::InvalidArgument {
                    detail: format!(
                        "{} requested window feedback but the feedback session is not \
                         bound to a window-targeted capture session",
                        event.action_id
                    ),
                })?;
                if let Some(actual) = event.target_window_id {
                    if actual != expected.id {
                        return Err(FeedbackError::WindowMismatch {
                            action_id: event.action_id,
                            expected: expected.id,
                            actual: Some(actual),
                        });
                    }
                }
                Ok(None)
            }
            FeedbackMode::Region => {
                let region = event.target_region.ok_or_else(|| FeedbackError::InvalidArgument {
                    detail: format!(
                        "{} requested region feedback but the ActionCompleted event has no \
                         target_region",
                        event.action_id
                    ),
                })?;
                validate_region(region, event.action_id)?;
                Ok(Some(region))
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn finish(
        &self,
        event: ActionCompleted,
        baseline: FrameBaseline,
        record: FrameRecord,
        completion_received_at_ns: u64,
        wait_started_at_ns: u64,
        deferred: bool,
    ) -> Result<ActionFeedback, FeedbackError> {
        validate_candidate(&event, &baseline, &record, self.config.freshness)?;

        let (record, stability) = if self.config.stability.enabled {
            let mut stability_config = self.config.stability;
            if stability_config.region.is_none() {
                if self.config.mode == FeedbackMode::Region {
                    stability_config.region = event.target_region;
                }
            }
            let (stable_record, report) = wait_for_stability(
                &self.mailbox,
                record,
                &baseline,
                self.config.freshness,
                &stability_config,
            )?;
            validate_candidate(
                &event,
                &baseline,
                &stable_record,
                self.config.freshness,
            )?;
            (stable_record, Some(report))
        } else {
            (record, None)
        };

        let frame = match self.config.mode {
            FeedbackMode::Full => Arc::clone(&record.frame),
            FeedbackMode::Window => {
                self.validate_window_frame(&event, &record)?;
                Arc::clone(&record.frame)
            }
            FeedbackMode::Region => {
                let region = event.target_region.ok_or_else(|| {
                    FeedbackError::InvalidArgument {
                        detail: format!(
                            "{} requested region feedback but the ActionCompleted event has no \
                             target_region",
                            event.action_id
                        ),
                    }
                })?;
                Arc::new(crop_to_region(&record.frame, region, event.action_id)?)
            }
        };

        let frame_received_at_ns = record.received_at_ns;
        let latency_base_ns = match baseline.basis {
            BaselineBasis::CompletionTimestamp => event.completed_at_ns,
            BaselineBasis::ReceiptTime => completion_received_at_ns,
        };
        let event_to_frame_ms = if baseline.basis == BaselineBasis::CompletionTimestamp
            && event.completed_at_ns <= frame_received_at_ns
        {
            Some((frame_received_at_ns - event.completed_at_ns) as f64 / 1_000_000.0)
        } else {
            None
        };

        Ok(ActionFeedback {
            action_id: event.action_id,
            action_type: event.action_type,
            success: true,
            action_result: ActionOutcome::Completed {
                summary: event.result_summary,
            },
            frame_id: Some(frame.frame_id()),
            frame_timestamp_ns: Some(frame.timestamp_ns()),
            frame_received_at_ns: Some(frame_received_at_ns),
            frame_captured_at_ns: Some(record.captured_at_ns),
            frame_region: Some(frame.origin_rect()),
            frame: Some(frame),
            baseline_frame_id: baseline.frame_id,
            baseline_basis: baseline.basis,
            latency_ms: frame_received_at_ns.saturating_sub(latency_base_ns) as f64
                / 1_000_000.0,
            wait_duration_ms: frame_received_at_ns.saturating_sub(wait_started_at_ns) as f64
                / 1_000_000.0,
            event_to_frame_ms,
            feedback_mode: self.config.mode,
            freshness: self.config.freshness,
            capture_source: Some(record.frame.capture_source()),
            target_window_id: event.target_window_id.or(self.window.map(|window| window.id)),
            window_identity: record.frame.window_identity(),
            stability,
            deferred,
            error: None,
        })
    }

    fn validate_window_frame(
        &self,
        event: &ActionCompleted,
        record: &FrameRecord,
    ) -> Result<(), FeedbackError> {
        let expected = self.window.ok_or_else(|| FeedbackError::InvalidArgument {
            detail: format!(
                "{} requested window feedback but the feedback session is not bound to a \
                 window-targeted capture session",
                event.action_id
            ),
        })?;
        let identity = record.frame.window_identity().ok_or_else(|| {
            FeedbackError::WindowFrameMismatch {
                action_id: event.action_id,
                detail: "the frame carries no window identity metadata; the capture \
                         session did not target a window"
                    .to_string(),
            }
        })?;
        if !identity.same_window(&expected) {
            return Err(FeedbackError::WindowFrameMismatch {
                action_id: event.action_id,
                detail: format!(
                    "frame window identity (id {}, pid {}, class hash 0x{:X}) does not \
                     match the session window (id {}, pid {}, class hash 0x{:X})",
                    identity.id.raw(),
                    identity.process_id,
                    identity.class_name_hash,
                    expected.id.raw(),
                    expected.process_id,
                    expected.class_name_hash
                ),
            });
        }
        Ok(())
    }
}

fn validate_candidate(
    event: &ActionCompleted,
    baseline: &FrameBaseline,
    record: &FrameRecord,
    policy: FreshnessPolicy,
) -> Result<(), FeedbackError> {
    baseline
        .validate_with(policy, record)
        .map_err(|reason| FeedbackError::StaleFrame {
            action_id: event.action_id,
            baseline_frame_id: baseline.frame_id,
            candidate_frame_id: record.frame_id(),
            reason,
        })
}

fn validate_region(region: Rect, action_id: ActionId) -> Result<(), FeedbackError> {
    if region.is_empty() {
        return Err(FeedbackError::InvalidArgument {
            detail: format!(
                "{action_id} region feedback requires a target_region with a non-zero width \
                 and height"
            ),
        });
    }
    if region.space != CoordinateSpace::VirtualDesktop {
        return Err(FeedbackError::InvalidArgument {
            detail: format!(
                "{action_id} region feedback requires virtual-desktop physical-pixel \
                 coordinates; got {}",
                region.space
            ),
        });
    }
    Ok(())
}

fn crop_to_region(
    frame: &Frame,
    region: Rect,
    action_id: ActionId,
) -> Result<Frame, FeedbackError> {
    validate_region(region, action_id)?;
    let frame_rect = frame.origin_rect();
    if region.x < frame_rect.x
        || region.y < frame_rect.y
        || region.right() > frame_rect.right()
        || region.bottom() > frame_rect.bottom()
    {
        return Err(FeedbackError::RegionOutOfBounds {
            action_id,
            requested: region,
            frame: frame_rect,
        });
    }

    let bytes_per_pixel = frame.pixel_format().bytes_per_pixel() as usize;
    let row_bytes = (region.width as usize)
        .checked_mul(bytes_per_pixel)
        .ok_or_else(|| FeedbackError::InvalidArgument {
            detail: format!("{action_id} region row size overflows usize"),
        })?;
    let total_bytes = row_bytes
        .checked_mul(region.height as usize)
        .ok_or_else(|| FeedbackError::InvalidArgument {
            detail: format!("{action_id} region buffer size overflows usize"),
        })?;
    let stride = u32::try_from(row_bytes).map_err(|_| FeedbackError::InvalidArgument {
        detail: format!("{action_id} region row size does not fit a u32 stride"),
    })?;

    let local_x = (region.x - frame_rect.x) as usize;
    let local_y = (region.y - frame_rect.y) as u32;
    let mut bytes = Vec::with_capacity(total_bytes);
    for row in local_y..local_y + region.height {
        let source = frame.row(row).ok_or_else(|| FeedbackError::InvalidArgument {
            detail: format!("{action_id} region row {row} is outside the captured frame"),
        })?;
        let start = local_x * bytes_per_pixel;
        let end = start + row_bytes;
        bytes.extend_from_slice(&source[start..end]);
    }

    let params = FrameParams {
        frame_id: frame.frame_id(),
        width: region.width,
        height: region.height,
        stride,
        pixel_format: frame.pixel_format(),
        timestamp_ns: frame.timestamp_ns(),
        monitor_id: frame.monitor_id(),
        origin_x: region.x,
        origin_y: region.y,
        capture_source: frame.capture_source(),
        window: frame.window_identity(),
    };
    Frame::new(params, FrameBuffer::new(bytes)).map_err(|error: Error| {
        FeedbackError::InvalidArgument {
            detail: format!("{action_id} cropped frame is invalid: {error}"),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mailbox::MailboxConfig;
    use screenshot_core::{
        CaptureSource, FrameBuffer, FrameParams, MonitorId, PixelFormat, WindowHandle, WindowId,
        WindowIdentity,
    };
    use std::sync::Arc;
    use std::thread;
    use std::time::{Duration, Instant};

    const REGION: Rect = Rect::virtual_desktop(0, 0, 8, 6);

    fn frame(width: u32, height: u32, frame_id: u64, fill: u8) -> Arc<Frame> {
        let stride = width * 4;
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("layout");
        Arc::new(
            Frame::new(
                FrameParams {
                    frame_id,
                    width,
                    height,
                    stride,
                    pixel_format: PixelFormat::Bgra8,
                    timestamp_ns: frame_id * 1_000,
                    monitor_id: MonitorId::new(1),
                    origin_x: 0,
                    origin_y: 0,
                    capture_source: CaptureSource::MonitorOutput,
                    window: None,
                },
                FrameBuffer::new(vec![fill; len]),
            )
            .expect("frame"),
        )
    }

    fn window_identity(id: u64, process_id: u32) -> WindowIdentity {
        WindowIdentity::from_class_name(
            WindowId::new(id),
            WindowHandle::new(0x100 + id),
            process_id,
            1_000,
            "Notepad",
        )
    }

    fn window_frame(
        width: u32,
        height: u32,
        frame_id: u64,
        fill: u8,
        identity: WindowIdentity,
    ) -> Arc<Frame> {
        let stride = width * 4;
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("layout");
        Arc::new(
            Frame::new(
                FrameParams {
                    frame_id,
                    width,
                    height,
                    stride,
                    pixel_format: PixelFormat::Bgra8,
                    timestamp_ns: frame_id * 1_000,
                    monitor_id: MonitorId::new(1),
                    origin_x: 0,
                    origin_y: 0,
                    capture_source: CaptureSource::WindowSurface,
                    window: Some(identity),
                },
                FrameBuffer::new(vec![fill; len]),
            )
            .expect("frame"),
        )
    }

    fn mailbox() -> Arc<LatestFrameMailbox> {
        Arc::new(LatestFrameMailbox::new(MailboxConfig::default()).expect("mailbox"))
    }

    fn session(mailbox: &Arc<LatestFrameMailbox>, config: ActionFeedbackConfig) -> ActionFeedbackSession {
        ActionFeedbackSession::new(Arc::clone(mailbox), config).expect("feedback session")
    }

    fn config() -> ActionFeedbackConfig {
        ActionFeedbackConfig {
            new_frame_timeout: Duration::from_secs(1),
            poll_interval: Duration::from_millis(1),
            mode: FeedbackMode::Full,
            freshness: FreshnessPolicy::NewContent,
            stability: StabilityConfig::default(),
        }
    }

    fn event(action_id: u64, kind: ActionKind) -> ActionCompleted {
        ActionCompleted::new(ActionId::new(action_id), kind)
    }

    #[test]
    fn completed_action_returns_a_new_frame_with_action_id_correlation() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let feedback = session(&mailbox, config());

        let completed = event(77, ActionKind::Click).with_summary("clicked primary button");
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(15));
                mailbox.publish(frame(8, 6, 2, 200), REGION, true);
            })
        };

        let result = feedback.submit_completed(completed).expect("feedback");
        publisher.join().expect("publisher");

        assert!(result.success);
        assert_eq!(result.action_id, ActionId::new(77));
        assert_eq!(result.action_type, ActionKind::Click);
        assert_eq!(result.feedback_mode, FeedbackMode::Full);
        assert_eq!(result.baseline_frame_id, Some(1));
        assert_eq!(result.baseline_basis, BaselineBasis::CompletionTimestamp);
        assert_eq!(result.frame_id, Some(2));
        assert!(result.frame_id.unwrap() > result.baseline_frame_id.unwrap());
        assert_eq!(result.frame.as_ref().expect("frame").bytes()[0], 200);
        assert_eq!(result.frame_region, Some(REGION));
        assert_eq!(result.capture_source, Some(CaptureSource::MonitorOutput));
        assert!(result.latency_ms >= 5.0, "latency {}", result.latency_ms);
        assert!(result.wait_duration_ms >= 5.0);
        assert!(result.event_to_frame_ms.unwrap() >= 5.0);
        assert!(result.stability.is_none());
        assert!(!result.deferred);
        assert!(result.error.is_none());
        assert_eq!(
            result.action_result,
            ActionOutcome::Completed {
                summary: Some("clicked primary button".to_string())
            }
        );
    }

    #[test]
    fn old_frame_is_never_returned_and_the_wait_times_out() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.new_frame_timeout = Duration::from_millis(40);
        let feedback = session(&mailbox, config);

        let completed = event(88, ActionKind::Type);
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for frame_id in 2..=80 {
                    // Repeated pre-action pixels with newer frame ids.
                    mailbox.publish(frame(8, 6, frame_id, 10), REGION, false);
                    thread::sleep(Duration::from_millis(2));
                }
            })
        };

        let error = feedback
            .submit_completed(completed)
            .expect_err("old pixels must not be returned as success");
        publisher.join().expect("publisher");

        match error {
            FeedbackError::Timeout {
                action_id,
                baseline_frame_id,
                baseline_basis,
                last_candidate_frame_id,
                last_rejected,
                ..
            } => {
                assert_eq!(action_id, ActionId::new(88));
                assert_eq!(baseline_frame_id, Some(1));
                assert_eq!(baseline_basis, BaselineBasis::CompletionTimestamp);
                assert!(last_candidate_frame_id.unwrap() > 1);
                assert!(matches!(
                    last_rejected,
                    Some(StaleFrameReason::ContentNotNewer { .. })
                ));
            }
            other => panic!("expected Timeout, got {other:?}"),
        }
    }

    #[test]
    fn deferred_mode_resolves_after_the_fresh_record_was_evicted() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let feedback = session(&mailbox, config());

        let ticket = feedback
            .begin_deferred(event(90, ActionKind::Drag))
            .expect("deferred");
        assert_eq!(ticket.action_id(), ActionId::new(90));
        assert_eq!(ticket.baseline().frame_id, Some(1));

        // One fresh delivery, then enough repeated publishes to evict it from
        // the 3-frame mailbox. The repeated records inherit its content
        // provenance, so resolve can still prove the pixels are post-action.
        mailbox.publish(frame(8, 6, 2, 222), REGION, true);
        for frame_id in 3..=8 {
            mailbox.publish(frame(8, 6, frame_id, 222), REGION, false);
        }

        let result = feedback.resolve(&ticket).expect("deferred resolve");
        assert!(result.success);
        assert!(result.deferred);
        assert_eq!(result.action_id, ActionId::new(90));
        assert_eq!(result.frame_id, Some(8));
        assert!(result.frame_id.unwrap() > result.baseline_frame_id.unwrap());
        assert_eq!(result.frame.as_ref().expect("frame").bytes()[0], 222);
        assert!(result.wait_duration_ms < 100.0, "already available");
        assert!(result.latency_ms >= 0.0);
    }

    #[test]
    fn deferred_resolve_times_out_without_new_content() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.new_frame_timeout = Duration::from_millis(30);
        let feedback = session(&mailbox, config);
        let ticket = feedback
            .begin_deferred(event(91, ActionKind::Click))
            .expect("deferred");

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for frame_id in 2..=40 {
                    mailbox.publish(frame(8, 6, frame_id, 10), REGION, false);
                    thread::sleep(Duration::from_millis(2));
                }
            })
        };

        let error = feedback
            .resolve(&ticket)
            .expect_err("stale republication must not satisfy resolve");
        publisher.join().expect("publisher");
        assert!(matches!(error, FeedbackError::Timeout { .. }));
    }

    #[test]
    fn region_mode_returns_exactly_the_action_region() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Region;
        let feedback = session(&mailbox, config);

        let region = Rect::virtual_desktop(2, 1, 3, 4);
        let ticket = feedback
            .begin_deferred(
                event(92, ActionKind::Scroll).with_target_region(region),
            )
            .expect("deferred");

        // Build a post-action frame with a gradient so the crop is verifiable.
        let stride: usize = 8 * 4;
        let len = Frame::required_buffer_len(8, 6, stride as u32, PixelFormat::Bgra8).unwrap();
        let mut bytes = vec![0u8; len];
        for y in 0..6usize {
            for x in 0..8usize {
                let offset = y * stride + x * 4;
                bytes[offset] = (y * 10 + x) as u8;
                bytes[offset + 1] = 7;
                bytes[offset + 2] = 9;
                bytes[offset + 3] = 255;
            }
        }
        let source = Arc::new(
            Frame::new(
                FrameParams {
                    frame_id: 2,
                    width: 8,
                    height: 6,
                    stride: stride as u32,
                    pixel_format: PixelFormat::Bgra8,
                    timestamp_ns: 2_000,
                    monitor_id: MonitorId::new(1),
                    origin_x: 0,
                    origin_y: 0,
                    capture_source: CaptureSource::MonitorOutput,
                    window: None,
                },
                FrameBuffer::new(bytes),
            )
            .expect("source"),
        );
        mailbox.publish(Arc::clone(&source), REGION, true);

        let result = feedback.resolve(&ticket).expect("region feedback");
        let cropped = result.frame.expect("cropped frame");
        assert_eq!(cropped.width(), 3);
        assert_eq!(cropped.height(), 4);
        assert_eq!(cropped.origin_x(), 2);
        assert_eq!(cropped.origin_y(), 1);
        assert_eq!(result.frame_region, Some(region));
        assert_eq!(result.feedback_mode, FeedbackMode::Region);
        assert_eq!(result.frame_id, Some(2));

        // Compare every cropped pixel with the corresponding source pixel.
        for y in 0..4u32 {
            let expected = source.row(y + 1).expect("source row");
            let actual = cropped.row(y).expect("cropped row");
            let start = 2 * 4;
            assert_eq!(actual, &expected[start..start + 3 * 4]);
        }
    }

    #[test]
    fn region_out_of_bounds_is_an_explicit_error() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Region;
        let feedback = session(&mailbox, config);
        let ticket = feedback
            .begin_deferred(
                event(93, ActionKind::Click)
                    .with_target_region(Rect::virtual_desktop(6, 4, 8, 8)),
            )
            .expect("deferred");
        mailbox.publish(frame(8, 6, 2, 99), REGION, true);

        let error = feedback.resolve(&ticket).expect_err("region must not fit");
        match error {
            FeedbackError::RegionOutOfBounds {
                action_id,
                requested,
                frame,
            } => {
                assert_eq!(action_id, ActionId::new(93));
                assert_eq!(requested, Rect::virtual_desktop(6, 4, 8, 8));
                assert_eq!(frame, REGION);
            }
            other => panic!("expected RegionOutOfBounds, got {other:?}"),
        }
    }

    #[test]
    fn region_mode_requires_a_virtual_desktop_target_region() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Region;
        let feedback = session(&mailbox, config);

        let error = feedback
            .begin_deferred(event(94, ActionKind::Click))
            .expect_err("missing region");
        assert!(matches!(error, FeedbackError::InvalidArgument { .. }));

        let error = feedback
            .begin_deferred(
                event(95, ActionKind::Click).with_target_region(Rect::window_client(
                    screenshot_core::WindowId::new(1),
                    0,
                    0,
                    4,
                    4,
                )),
            )
            .expect_err("wrong coordinate space");
        assert!(matches!(error, FeedbackError::InvalidArgument { .. }));
    }

    #[test]
    fn failed_action_returns_explicit_unsuccessful_feedback() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let feedback = session(&mailbox, config());
        let failed = ActionFailed::new(
            ActionId::new(96),
            ActionKind::Scroll,
            "wheel_rejected",
            "the target window is gone",
        );

        let result = feedback.submit_failed(failed);
        assert!(!result.success);
        assert_eq!(result.action_id, ActionId::new(96));
        assert_eq!(result.action_type, ActionKind::Scroll);
        assert!(result.frame.is_none());
        assert!(result.frame_id.is_none());
        assert_eq!(result.latency_ms, 0.0);
        assert_eq!(result.wait_duration_ms, 0.0);
        assert!(result.error.is_some());
        match &result.action_result {
            ActionOutcome::Failed {
                error_code,
                error_message,
                ..
            } => {
                assert_eq!(error_code, "wheel_rejected");
                assert_eq!(error_message, "the target window is gone");
            }
            other => panic!("expected Failed outcome, got {other:?}"),
        }
    }

    #[test]
    fn stability_returns_a_settled_frame() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.new_frame_timeout = Duration::from_millis(800);
        config.stability = StabilityConfig {
            enabled: true,
            stable_duration: Duration::from_millis(60),
            max_wait: Duration::from_millis(800),
            poll_interval: Duration::from_millis(2),
            region: None,
            changed_fraction_tolerance: 0.0,
            sample_step: 1,
        };
        let feedback = session(&mailbox, config);
        let completed = event(97, ActionKind::Type);

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(10));
                // First post-action content.
                mailbox.publish(frame(8, 6, 2, 20), REGION, true);
                thread::sleep(Duration::from_millis(40));
                // A later change restarts the stability clock.
                mailbox.publish(frame(8, 6, 3, 200), REGION, true);
                for frame_id in 4..=80 {
                    mailbox.publish(frame(8, 6, frame_id, 200), REGION, false);
                    thread::sleep(Duration::from_millis(3));
                }
            })
        };

        let started = Instant::now();
        let result = feedback.submit_completed(completed).expect("feedback");
        let elapsed = started.elapsed();
        publisher.join().expect("publisher");

        assert!(result.success);
        assert!(
            result.frame_id.unwrap() >= 3,
            "the settled frame must be the post-change content, not an earlier one"
        );
        assert_eq!(
            result.frame.as_ref().expect("frame").bytes()[0],
            200,
            "the returned pixels must be the settled content"
        );
        let report = result.stability.expect("stability report");
        assert!(report.stable);
        assert!(!report.timed_out);
        assert!(report.stable_for >= Duration::from_millis(60));
        assert_eq!(report.last_changed_fraction, 0.0);
        assert!(elapsed >= Duration::from_millis(100), "elapsed {elapsed:?}");
        assert!(result.latency_ms >= 100.0);
    }

    #[test]
    fn stability_max_wait_returns_a_verified_frame_and_reports_timeout() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.new_frame_timeout = Duration::from_millis(800);
        config.stability = StabilityConfig {
            enabled: true,
            stable_duration: Duration::from_millis(40),
            max_wait: Duration::from_millis(60),
            poll_interval: Duration::from_millis(2),
            region: None,
            changed_fraction_tolerance: 0.0,
            sample_step: 1,
        };
        let feedback = session(&mailbox, config);
        let completed = event(98, ActionKind::Drag);

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for frame_id in 2..=200u64 {
                    let fill = (frame_id * 7) as u8;
                    mailbox.publish(frame(8, 6, frame_id, fill), REGION, true);
                    thread::sleep(Duration::from_millis(3));
                }
            })
        };

        let result = feedback
            .submit_completed(completed)
            .expect("never-stable feedback is still a frame result");
        publisher.join().expect("publisher");

        assert!(result.success, "the frame itself is verified and post-action");
        let report = result.stability.expect("stability report");
        assert!(!report.stable);
        assert!(report.timed_out);
        assert!(report.last_changed_fraction > 0.0);
        assert!(result.frame_id.unwrap() > result.baseline_frame_id.unwrap());
    }

    #[test]
    fn concurrent_actions_keep_independent_action_ids() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let feedback = Arc::new(session(&mailbox, config()));

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for frame_id in 2..=200u64 {
                    mailbox.publish(frame(8, 6, frame_id, (frame_id * 3) as u8), REGION, true);
                    thread::sleep(Duration::from_millis(2));
                }
            })
        };

        let first = {
            let feedback = Arc::clone(&feedback);
            thread::spawn(move || {
                feedback
                    .submit_completed(event(100, ActionKind::Click))
                    .expect("first feedback")
            })
        };
        let second = {
            let feedback = Arc::clone(&feedback);
            thread::spawn(move || {
                feedback
                    .submit_completed(event(101, ActionKind::Type))
                    .expect("second feedback")
            })
        };

        let first = first.join().expect("first");
        let second = second.join().expect("second");
        publisher.join().expect("publisher");

        assert_eq!(first.action_id, ActionId::new(100));
        assert_eq!(second.action_id, ActionId::new(101));
        assert!(first.frame_id.unwrap() > first.baseline_frame_id.unwrap_or(0));
        assert!(second.frame_id.unwrap() > second.baseline_frame_id.unwrap_or(0));
        assert!(first.success && second.success);
    }

    #[test]
    fn window_mode_returns_the_post_action_window_frame_with_identity() {
        let identity = window_identity(7, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, identity), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        let feedback = ActionFeedbackSession::new_for_window(
            Arc::clone(&mailbox),
            config,
            identity,
        )
        .expect("window feedback session");
        assert_eq!(feedback.window(), Some(identity));

        let completed = event(120, ActionKind::Click)
            .with_target_window(identity.id)
            .with_summary("clicked inside the window");
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(15));
                mailbox.publish(window_frame(8, 6, 2, 200, identity), REGION, true);
            })
        };

        let result = feedback.submit_completed(completed).expect("window feedback");
        publisher.join().expect("publisher");

        assert!(result.success);
        assert_eq!(result.feedback_mode, FeedbackMode::Window);
        assert_eq!(result.frame_id, Some(2));
        assert_eq!(result.baseline_frame_id, Some(1));
        assert_eq!(result.target_window_id, Some(identity.id));
        assert_eq!(result.window_identity, Some(identity));
        assert_eq!(result.capture_source, Some(CaptureSource::WindowSurface));
        assert_eq!(
            result.frame.as_ref().expect("frame").window_identity(),
            Some(identity)
        );
        assert_eq!(result.frame.as_ref().expect("frame").bytes()[0], 200);
    }

    #[test]
    fn window_mode_rejects_an_action_for_a_different_window() {
        let identity = window_identity(7, 42);
        let other = window_identity(8, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, identity), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        let feedback =
            ActionFeedbackSession::new_for_window(Arc::clone(&mailbox), config, identity)
                .expect("window feedback session");

        let error = feedback
            .submit_completed(event(121, ActionKind::Click).with_target_window(other.id))
            .expect_err("a different target window must be rejected");
        match error {
            FeedbackError::WindowMismatch {
                action_id,
                expected,
                actual,
            } => {
                assert_eq!(action_id, ActionId::new(121));
                assert_eq!(expected, identity.id);
                assert_eq!(actual, Some(other.id));
            }
            other => panic!("expected WindowMismatch, got {other:?}"),
        }
    }

    #[test]
    fn window_mode_requires_a_window_bound_capture_session() {
        let identity = window_identity(7, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, identity), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        let feedback = session(&mailbox, config);

        let error = feedback
            .submit_completed(event(122, ActionKind::Click))
            .expect_err("window mode needs a window target");
        assert!(matches!(error, FeedbackError::InvalidArgument { .. }));
    }

    #[test]
    fn window_mode_rejects_frames_from_a_different_window_identity() {
        let expected = window_identity(7, 42);
        let recycled = window_identity(9, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, recycled), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        let feedback =
            ActionFeedbackSession::new_for_window(Arc::clone(&mailbox), config, expected)
                .expect("window feedback session");

        // A fresh compositor delivery passes the new-frame rule, but its
        // window identity is not the session's target. Capture the baseline
        // before publishing it so the candidate really is newer.
        let ticket = feedback
            .begin_deferred(event(123, ActionKind::Click))
            .expect("deferred completion");
        mailbox.publish(window_frame(8, 6, 2, 90, recycled), REGION, true);
        let error = feedback
            .resolve(&ticket)
            .expect_err("wrong window identity must be rejected");
        match error {
            FeedbackError::WindowFrameMismatch { action_id, detail } => {
                assert_eq!(action_id, ActionId::new(123));
                assert!(detail.contains("does not match"), "detail: {detail}");
            }
            other => panic!("expected WindowFrameMismatch, got {other:?}"),
        }
    }

    #[test]
    fn window_mode_does_not_return_the_pre_action_cached_frame() {
        let identity = window_identity(7, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, identity), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        config.new_frame_timeout = Duration::from_millis(40);
        let feedback =
            ActionFeedbackSession::new_for_window(Arc::clone(&mailbox), config, identity)
                .expect("window feedback session");

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for frame_id in 2..=60 {
                    mailbox.publish(
                        window_frame(8, 6, frame_id, 10, identity),
                        REGION,
                        false,
                    );
                    thread::sleep(Duration::from_millis(2));
                }
            })
        };
        let error = feedback
            .submit_completed(event(124, ActionKind::Type))
            .expect_err("repeated pre-action window pixels must not pass");
        publisher.join().expect("publisher");
        assert!(matches!(error, FeedbackError::Timeout { .. }));
    }

    #[test]
    fn post_action_capture_returns_unchanged_pixels_captured_after_the_action() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);
        let mut config = config();
        config.freshness = FreshnessPolicy::PostActionCapture;
        let feedback = session(&mailbox, config);

        let completed = event(130, ActionKind::Type);
        let barrier_ns = completed.completed_at_ns;
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(15));
                // A new capture on a static target: identical pixels, no new
                // compositor delivery, but the capture really did start after
                // the action completed.
                mailbox.publish_captured(
                    frame(8, 6, 2, 10),
                    REGION,
                    false,
                    crate::monotonic_now_ns(),
                );
            })
        };

        let result = feedback
            .submit_completed(completed)
            .expect("unchanged content captured after the action must succeed");
        publisher.join().expect("publisher");

        assert!(result.success);
        assert_eq!(result.action_id, ActionId::new(130));
        assert_eq!(result.freshness, FreshnessPolicy::PostActionCapture);
        assert_eq!(result.baseline_frame_id, Some(1));
        assert_eq!(result.frame_id, Some(2));
        assert_eq!(
            result.frame.as_ref().expect("frame").bytes()[0],
            10,
            "the returned pixels are the unchanged desktop content"
        );
        assert!(
            result.frame_captured_at_ns.expect("capture time") >= barrier_ns,
            "the returned frame must have been captured after action completion"
        );
    }

    #[test]
    fn post_action_capture_rejects_a_late_publish_of_a_pre_action_capture() {
        let mailbox = mailbox();
        mailbox.publish(frame(8, 6, 1, 10), REGION, true);

        let pre_action_capture = crate::monotonic_now_ns();
        thread::sleep(Duration::from_millis(2));
        let completed = event(131, ActionKind::Click);

        let mut config = config();
        config.freshness = FreshnessPolicy::PostActionCapture;
        config.new_frame_timeout = Duration::from_millis(40);
        let feedback = session(&mailbox, config);

        let ticket = feedback
            .begin_deferred(completed)
            .expect("deferred completion");

        // The capture started before the action, but it is published only
        // after it. This is the pre-action cached frame that must never be
        // returned as the post-action screenshot.
        mailbox.publish_captured(frame(8, 6, 2, 10), REGION, false, pre_action_capture);

        let error = feedback
            .resolve(&ticket)
            .expect_err("a pre-action capture must not pass the new policy");
        match error {
            FeedbackError::Timeout {
                action_id,
                last_rejected,
                ..
            } => {
                assert_eq!(action_id, ActionId::new(131));
                assert!(
                    matches!(
                        last_rejected,
                        Some(StaleFrameReason::CaptureNotPostAction { .. })
                    ),
                    "unexpected rejection: {last_rejected:?}"
                );
            }
            other => panic!("expected Timeout, got {other:?}"),
        }
    }

    #[test]
    fn post_action_capture_works_for_window_feedback_with_unchanged_content() {
        let identity = window_identity(7, 42);
        let mailbox = mailbox();
        mailbox.publish(window_frame(8, 6, 1, 10, identity), REGION, true);
        let mut config = config();
        config.mode = FeedbackMode::Window;
        config.freshness = FreshnessPolicy::PostActionCapture;
        let feedback =
            ActionFeedbackSession::new_for_window(Arc::clone(&mailbox), config, identity)
                .expect("window feedback session");

        let completed = event(132, ActionKind::Click).with_target_window(identity.id);
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(15));
                mailbox.publish_captured(
                    window_frame(8, 6, 2, 10, identity),
                    REGION,
                    false,
                    crate::monotonic_now_ns(),
                );
            })
        };

        let result = feedback
            .submit_completed(completed)
            .expect("unchanged window content captured after the action");
        publisher.join().expect("publisher");

        assert!(result.success);
        assert_eq!(result.feedback_mode, FeedbackMode::Window);
        assert_eq!(result.frame_id, Some(2));
        assert_eq!(result.window_identity, Some(identity));
        assert_eq!(
            result.frame.as_ref().expect("frame").window_identity(),
            Some(identity)
        );
        assert_eq!(result.frame.as_ref().expect("frame").bytes()[0], 10);
    }

    #[test]
    fn defaults_are_two_second_timeout_full_mode_and_stability_disabled() {
        let defaults = ActionFeedbackConfig::default();
        assert_eq!(defaults.new_frame_timeout, Duration::from_secs(2));
        assert_eq!(defaults.poll_interval, Duration::from_millis(2));
        assert_eq!(defaults.mode, FeedbackMode::Full);
        assert_eq!(
            defaults.freshness,
            FreshnessPolicy::PostActionCapture,
            "the default must return a post-action capture even when content is unchanged"
        );
        assert!(!defaults.stability.enabled);
        defaults.validate().expect("defaults are valid");
    }

    #[test]
    fn invalid_configuration_is_rejected() {
        let mailbox = mailbox();
        let mut invalid = config();
        invalid.poll_interval = Duration::ZERO;
        assert!(ActionFeedbackSession::new(Arc::clone(&mailbox), invalid).is_err());

        let mut invalid = config();
        invalid.stability.enabled = true;
        invalid.stability.stable_duration = Duration::ZERO;
        assert!(ActionFeedbackSession::new(Arc::clone(&mailbox), invalid).is_err());

        let valid = ActionFeedbackSession::new(mailbox, config()).expect("valid");
        assert_eq!(valid.config().poll_interval, Duration::from_millis(1));
    }
}
