//! Baseline-frame correlation and new-frame waiting.
//!
//! The rule implemented here is deliberately strict: a candidate frame is
//! new only when it was published after the baseline, carries a larger backend
//! frame id, **and** its pixels come from a compositor delivery that happened
//! after the baseline. The third condition is what prevents a repeated
//! capture of old pixels from being passed off as a post-action frame.
//!
//! All comparisons use the mailbox's monotonic clock. No wall-clock time is
//! used anywhere in this crate.

use crate::action_event::{ActionCompleted, ActionId};
use crate::mailbox::{FrameRecord, LatestFrameMailbox};
use std::fmt;
use std::thread;
use std::time::{Duration, Instant};

/// How old a completion timestamp may be and still be used to select the
/// baseline frame from the retained mailbox.
///
/// The mailbox retains only a few recent frames. A completion event submitted
/// later than this cannot identify the frame that was current at completion;
/// the feedback layer then falls back to the newest frame at receipt time and
/// reports [`BaselineBasis::ReceiptTime`].
pub const MAX_COMPLETION_AGE_NS: u64 = 60_000_000_000;

/// How the baseline frame was determined.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
#[non_exhaustive]
pub enum BaselineBasis {
    /// The completion event carried a usable monotonic timestamp, and the
    /// baseline is the newest retained frame received at or before it.
    CompletionTimestamp,
    /// The completion timestamp was missing, unusable, or older than the
    /// retained history. The baseline is the newest frame at receipt time.
    ///
    /// Feedback produced with this basis is still strictly newer than a
    /// received frame, but it is only "capture after request" synchronized,
    /// not proven to be synchronized with the instant the executor finished.
    #[default]
    ReceiptTime,
}

impl fmt::Display for BaselineBasis {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::CompletionTimestamp => f.write_str("action completion timestamp"),
            Self::ReceiptTime => f.write_str("feedback receipt time"),
        }
    }
}

/// Which property makes a frame acceptable as the post-action feedback frame.
///
/// The two policies answer different questions:
///
/// * [`FreshnessPolicy::NewContent`] asks "did the compositor deliver pixels
///   after the action?" This is the strict historical default and rejects a
///   static target's republished pixels.
/// * [`FreshnessPolicy::PostActionCapture`] asks "was a capture performed
///   after the action completed?" The captured content may be unchanged. This
///   is the policy required by automation loops that need a post-action
///   screenshot even when the action produced no visual change.
///
/// Both policies always reject a frame that was captured before the action;
/// `PostActionCapture` compares the record's capture start time against the
/// action completion barrier instead of requiring new compositor content.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
#[non_exhaustive]
pub enum FreshnessPolicy {
    /// Require a compositor delivery strictly after the baseline. A static
    /// target that only republishes old pixels times out. Use this when the
    /// caller specifically wants change detection rather than a post-action
    /// screenshot.
    NewContent,
    /// Require the frame's capture call to have started at or after the
    /// action completion barrier. Unchanged pixels are accepted because a new
    /// capture still happened after the action; a pre-action cached record is
    /// rejected by its earlier capture time.
    #[default]
    PostActionCapture,
}

impl fmt::Display for FreshnessPolicy {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NewContent => f.write_str("new compositor content"),
            Self::PostActionCapture => f.write_str("capture after action completion"),
        }
    }
}

/// Snapshot of the newest frame at action completion.
///
/// The baseline stores publish ordering (`sequence`), pixel provenance
/// (`content_sequence`), and capture timing (`captured_at_ns`,
/// `capture_barrier_ns`). [`FrameBaseline::validate_with`] is the single gate
/// that decides whether a candidate may be returned as a post-action frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct FrameBaseline {
    /// Backend frame id that was current at completion, when a frame existed.
    pub frame_id: Option<u64>,
    /// Mailbox publish sequence at completion.
    pub sequence: Option<u64>,
    /// Publish sequence of the compositor delivery that produced the baseline
    /// pixels.
    pub content_sequence: Option<u64>,
    /// Monotonic mailbox receive time of the baseline frame.
    pub received_at_ns: Option<u64>,
    /// Monotonic time at which the baseline frame's capture started.
    pub captured_at_ns: Option<u64>,
    /// Earliest capture start time accepted by
    /// [`FreshnessPolicy::PostActionCapture`].
    ///
    /// This is the action completion timestamp when it is usable on this
    /// process's monotonic clock, and the feedback receipt time otherwise.
    /// `None` only for baselines built directly from a mailbox record with
    /// [`FrameBaseline::from_record`]; validation then falls back to the
    /// baseline frame's own capture time.
    pub capture_barrier_ns: Option<u64>,
    /// How the baseline was selected.
    pub basis: BaselineBasis,
}

impl FrameBaseline {
    /// Captures the newest retained frame as a receipt-time baseline.
    pub fn capture(mailbox: &LatestFrameMailbox) -> Self {
        Self::from_record(mailbox.latest().as_ref())
    }

    /// Captures the frame that was current at `completed_at_ns`.
    ///
    /// `completed_at_ns` is used only when it is non-zero, not in the future
    /// on this process's monotonic clock, and no more than
    /// [`MAX_COMPLETION_AGE_NS`] old. In that case the baseline is the newest
    /// retained record received at or before that instant. If no retained
    /// frame existed then and the mailbox is still empty, the baseline is
    /// empty (any subsequent post-completion capture is new). If the mailbox
    /// contains only frames received after completion, the completion-time
    /// frame can no longer be proven, so receipt-time fallback is used.
    pub fn capture_at(mailbox: &LatestFrameMailbox, completed_at_ns: u64) -> Self {
        let now_ns = crate::monotonic_now_ns();
        let usable = completed_at_ns != 0
            && completed_at_ns <= now_ns
            && now_ns.saturating_sub(completed_at_ns) <= MAX_COMPLETION_AGE_NS;

        if usable {
            let records = mailbox.snapshot();
            if let Some(record) = records
                .iter()
                .rev()
                .find(|record| record.received_at_ns <= completed_at_ns)
            {
                let mut baseline = Self::from_record(Some(record));
                baseline.basis = BaselineBasis::CompletionTimestamp;
                baseline.capture_barrier_ns = Some(completed_at_ns);
                return baseline;
            }
            if records.is_empty() {
                return Self {
                    basis: BaselineBasis::CompletionTimestamp,
                    capture_barrier_ns: Some(completed_at_ns),
                    ..Self::default()
                };
            }
        }

        let mut baseline = Self {
            basis: BaselineBasis::ReceiptTime,
            ..Self::from_record(mailbox.latest().as_ref())
        };
        baseline.capture_barrier_ns = Some(now_ns);
        baseline
    }

    /// Builds a baseline from an optional mailbox record.
    pub fn from_record(record: Option<&FrameRecord>) -> Self {
        match record {
            Some(record) => Self {
                frame_id: Some(record.frame_id()),
                sequence: Some(record.sequence),
                content_sequence: Some(record.content_sequence),
                received_at_ns: Some(record.received_at_ns),
                captured_at_ns: Some(record.captured_at_ns),
                capture_barrier_ns: None,
                basis: BaselineBasis::ReceiptTime,
            },
            None => Self::default(),
        }
    }

    /// Returns whether no frame existed at baseline time.
    pub fn is_empty(&self) -> bool {
        self.sequence.is_none()
    }

    /// Checks that `candidate` is strictly newer than this baseline under the
    /// strict [`FreshnessPolicy::NewContent`] rule.
    ///
    /// This is equivalent to
    /// `validate_with(FreshnessPolicy::NewContent, candidate)`.
    ///
    /// # Errors
    ///
    /// Returns the first failed ordering rule. A candidate that fails this
    /// test must never be returned as a successful feedback frame.
    pub fn validate(&self, candidate: &FrameRecord) -> Result<(), StaleFrameReason> {
        self.validate_with(FreshnessPolicy::NewContent, candidate)
    }

    /// Checks that `candidate` is acceptable under `policy`.
    ///
    /// Every policy requires:
    ///
    /// 1. the mailbox publish sequence to be larger;
    /// 2. the backend frame id to be strictly larger (when a baseline frame
    ///    existed);
    /// 3. the candidate not to have been received before the baseline.
    ///
    /// [`FreshnessPolicy::NewContent`] additionally requires the candidate's
    /// pixels to come from a compositor delivery made after the baseline
    /// (`content_sequence` strictly larger).
    ///
    /// [`FreshnessPolicy::PostActionCapture`] instead requires the candidate's
    /// capture call to have started at or after
    /// [`FrameBaseline::capture_barrier_ns`]. The captured pixels may be
    /// unchanged, but a record whose capture started before the action
    /// completed is rejected even when it was published afterwards. When no
    /// barrier is present (a baseline built by
    /// [`FrameBaseline::from_record`]), the baseline frame's own capture time
    /// is used as the barrier.
    ///
    /// # Errors
    ///
    /// Returns the first failed rule as a [`StaleFrameReason`].
    pub fn validate_with(
        &self,
        policy: FreshnessPolicy,
        candidate: &FrameRecord,
    ) -> Result<(), StaleFrameReason> {
        if let Some(sequence) = self.sequence {
            if candidate.sequence <= sequence {
                return Err(StaleFrameReason::PublishNotNewer {
                    baseline: sequence,
                    candidate: candidate.sequence,
                });
            }
        }

        if let Some(frame_id) = self.frame_id {
            if candidate.frame_id() <= frame_id {
                return Err(StaleFrameReason::FrameIdNotNewer {
                    baseline: frame_id,
                    candidate: candidate.frame_id(),
                });
            }
        }

        match policy {
            FreshnessPolicy::NewContent => {
                let baseline_content = self.content_sequence.unwrap_or(0);
                if candidate.content_sequence <= baseline_content {
                    return Err(StaleFrameReason::ContentNotNewer {
                        baseline: baseline_content,
                        candidate: candidate.content_sequence,
                    });
                }
            }
            FreshnessPolicy::PostActionCapture => {
                if let Some(barrier) = self.capture_barrier_ns.or(self.captured_at_ns) {
                    if candidate.captured_at_ns < barrier {
                        return Err(StaleFrameReason::CaptureNotPostAction {
                            barrier_ns: barrier,
                            candidate_ns: candidate.captured_at_ns,
                        });
                    }
                } else {
                    // No capture timing is available on either side. Falling
                    // back to the content rule is the only safe choice: an
                    // unchanged republish cannot be proved post-action.
                    let baseline_content = self.content_sequence.unwrap_or(0);
                    if candidate.content_sequence <= baseline_content {
                        return Err(StaleFrameReason::ContentNotNewer {
                            baseline: baseline_content,
                            candidate: candidate.content_sequence,
                        });
                    }
                }
            }
        }

        if let Some(received_at_ns) = self.received_at_ns {
            if candidate.received_at_ns < received_at_ns {
                return Err(StaleFrameReason::ReceivedBeforeBaseline {
                    baseline_ns: received_at_ns,
                    candidate_ns: candidate.received_at_ns,
                });
            }
        }

        Ok(())
    }
}

/// Why a candidate frame was rejected as not newer than the baseline.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[non_exhaustive]
pub enum StaleFrameReason {
    /// The mailbox publish sequence is not larger than the baseline's.
    PublishNotNewer {
        /// Baseline publish sequence.
        baseline: u64,
        /// Candidate publish sequence.
        candidate: u64,
    },
    /// The backend frame id is not strictly larger than the baseline's.
    FrameIdNotNewer {
        /// Baseline frame id.
        baseline: u64,
        /// Candidate frame id.
        candidate: u64,
    },
    /// The candidate's pixels were last delivered by the compositor at or
    /// before the baseline; republishing them does not make them new.
    ContentNotNewer {
        /// Baseline content (fresh-publish) sequence.
        baseline: u64,
        /// Candidate content (fresh-publish) sequence.
        candidate: u64,
    },
    /// The candidate was received before the baseline frame.
    ReceivedBeforeBaseline {
        /// Baseline receive time in nanoseconds.
        baseline_ns: u64,
        /// Candidate receive time in nanoseconds.
        candidate_ns: u64,
    },
    /// The candidate's capture started before the action completion barrier.
    ///
    /// The record was published late, but its pixels are from a capture that
    /// began before the action completed. Under
    /// [`FreshnessPolicy::PostActionCapture`] it must not be returned as the
    /// post-action frame.
    CaptureNotPostAction {
        /// Earliest accepted capture start time in nanoseconds.
        barrier_ns: u64,
        /// Candidate capture start time in nanoseconds.
        candidate_ns: u64,
    },
}

impl fmt::Display for StaleFrameReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::PublishNotNewer {
                baseline,
                candidate,
            } => write!(
                f,
                "publish sequence {candidate} is not newer than baseline {baseline}"
            ),
            Self::FrameIdNotNewer {
                baseline,
                candidate,
            } => write!(
                f,
                "frame id {candidate} is not newer than baseline {baseline}"
            ),
            Self::ContentNotNewer {
                baseline,
                candidate,
            } => write!(
                f,
                "content sequence {candidate} is not newer than baseline {baseline}; \
                 the pixels were delivered before the action completed"
            ),
            Self::ReceivedBeforeBaseline {
                baseline_ns,
                candidate_ns,
            } => write!(
                f,
                "candidate received at {candidate_ns} ns, before baseline {baseline_ns} ns"
            ),
            Self::CaptureNotPostAction {
                barrier_ns,
                candidate_ns,
            } => write!(
                f,
                "candidate capture started at {candidate_ns} ns, before the action \
                 completion barrier {barrier_ns} ns; the pixels predate the action"
            ),
        }
    }
}

/// A successful wait for a frame newer than the baseline.
#[derive(Debug)]
pub(crate) struct WaitOutcome {
    pub(crate) record: FrameRecord,
}

/// An expired wait for a new frame.
#[derive(Debug)]
pub(crate) struct WaitTimeout {
    pub(crate) last_candidate_frame_id: Option<u64>,
    pub(crate) last_rejected: Option<StaleFrameReason>,
}

/// Waits until the mailbox's newest frame passes the baseline rule.
///
/// The loop reads the latest mailbox record and never blocks the capture
/// thread. A record newer in publish order but carrying pre-baseline pixels is
/// rejected and the wait continues; when the deadline expires the result is a
/// timeout, never the rejected frame.
pub(crate) fn wait_for_new_frame(
    mailbox: &LatestFrameMailbox,
    baseline: &FrameBaseline,
    policy: FreshnessPolicy,
    timeout: Duration,
    poll_interval: Duration,
) -> Result<WaitOutcome, WaitTimeout> {
    let start = Instant::now();
    let mut last_candidate_frame_id = None;
    let mut last_rejected = None;

    loop {
        if let Some(record) = mailbox.latest() {
            match baseline.validate_with(policy, &record) {
                Ok(()) => return Ok(WaitOutcome { record }),
                Err(reason) => {
                    last_candidate_frame_id = Some(record.frame_id());
                    last_rejected = Some(reason);
                }
            }
        }

        let elapsed = start.elapsed();
        if elapsed >= timeout {
            return Err(WaitTimeout {
                last_candidate_frame_id,
                last_rejected,
            });
        }

        let remaining = timeout - elapsed;
        thread::sleep(poll_interval.min(remaining));
    }
}

/// A completion whose frame wait was deferred until the agent asks.
///
/// [`DeferredAction::baseline`] is captured at completion time, so the frame
/// returned by [`crate::ActionFeedbackSession::resolve`] is still proved to be
/// newer than the frame current when the action completed, even if the agent
/// waits before requesting it. While deferred, the capture session keeps
/// running and the bounded mailbox keeps offering the newest content.
#[derive(Debug, Clone)]
pub struct DeferredAction {
    event: ActionCompleted,
    baseline: FrameBaseline,
    completion_received_at_ns: u64,
}

impl DeferredAction {
    pub(crate) fn new(
        event: ActionCompleted,
        baseline: FrameBaseline,
        completion_received_at_ns: u64,
    ) -> Self {
        Self {
            event,
            baseline,
            completion_received_at_ns,
        }
    }

    /// Returns the original completion event.
    pub fn event(&self) -> &ActionCompleted {
        &self.event
    }

    /// Returns the action id carried by the completion event.
    pub fn action_id(&self) -> ActionId {
        self.event.action_id
    }

    /// Returns the baseline captured at completion time.
    pub fn baseline(&self) -> FrameBaseline {
        self.baseline
    }

    /// Returns the monotonic time at which the feedback layer received the
    /// completion event.
    pub fn completion_received_at_ns(&self) -> u64 {
        self.completion_received_at_ns
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_core::{
        CaptureSource, Frame, FrameBuffer, FrameParams, MonitorId, PixelFormat, Rect,
    };
    use std::sync::Arc;

    fn frame(frame_id: u64, fill: u8) -> Arc<Frame> {
        let width = 4;
        let height = 3;
        let stride = width * 4;
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("layout");
        let frame = Frame::new(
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
        .expect("frame");
        Arc::new(frame)
    }

    #[test]
    fn old_frame_is_rejected_as_stale() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        let baseline_record = mailbox.latest().expect("baseline");
        let baseline = FrameBaseline::from_record(Some(&baseline_record));

        let error = baseline
            .validate(&baseline_record)
            .expect_err("the baseline frame itself must be rejected");
        assert_eq!(
            error,
            StaleFrameReason::PublishNotNewer {
                baseline: baseline_record.sequence,
                candidate: baseline_record.sequence,
            }
        );

        // A record with a newer publish sequence but pre-baseline pixels must
        // also fail: this is the "old frame disguised as new" case.
        mailbox.publish(frame(2, 1), region, false);
        let repeated = mailbox.latest().expect("repeated");
        assert!(repeated.sequence > baseline_record.sequence);
        assert!(repeated.frame_id() > baseline_record.frame_id());
        let error = baseline
            .validate(&repeated)
            .expect_err("repeated pre-action pixels must be rejected");
        assert!(matches!(
            error,
            StaleFrameReason::ContentNotNewer { .. }
        ));
    }

    #[test]
    fn new_content_after_the_baseline_passes() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        mailbox.publish(frame(2, 1), region, false);
        let baseline = FrameBaseline::from_record(mailbox.latest().as_ref());

        mailbox.publish(frame(3, 9), region, true);
        let candidate = mailbox.latest().expect("candidate");
        baseline.validate(&candidate).expect("fresh content must pass");
        assert!(candidate.frame_id() > 2);
        assert!(candidate.content_sequence > 2);
    }

    #[test]
    fn content_delivered_before_the_baseline_is_never_accepted() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        mailbox.publish(frame(2, 2), region, true);
        let baseline = FrameBaseline::from_record(mailbox.latest().as_ref());

        // No new compositor delivery: newer frame ids and sequences only.
        for id in 3..=10 {
            mailbox.publish(frame(id, 2), region, false);
        }
        let repeated = mailbox.latest().expect("repeated");
        let error = baseline
            .validate(&repeated)
            .expect_err("old content must be rejected");
        assert!(matches!(
            error,
            StaleFrameReason::ContentNotNewer { .. }
        ));
    }

    #[test]
    fn empty_baseline_accepts_the_first_fresh_delivery_only() {
        let empty = FrameBaseline::default();
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);

        mailbox.publish(frame(1, 1), region, false);
        assert!(empty
            .validate(&mailbox.latest().expect("repeated"))
            .is_err());

        mailbox.publish(frame(2, 2), region, true);
        empty
            .validate(&mailbox.latest().expect("fresh"))
            .expect("first fresh delivery is new");
    }

    #[test]
    fn wait_returns_only_a_frame_that_passes_the_baseline_rule() {
        let mailbox =
            Arc::new(LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox"));
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        let baseline = FrameBaseline::from_record(mailbox.latest().as_ref());

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for id in 2..=20 {
                    // Only repeated pre-baseline pixels.
                    mailbox.publish(frame(id, 1), region, false);
                    thread::sleep(Duration::from_millis(1));
                }
                thread::sleep(Duration::from_millis(20));
                // First genuinely new compositor delivery.
                mailbox.publish(frame(21, 200), region, true);
            })
        };

        let outcome = wait_for_new_frame(
            &mailbox,
            &baseline,
            FreshnessPolicy::NewContent,
            Duration::from_secs(2),
            Duration::from_millis(1),
        )
        .expect("new frame must be found");
        assert_eq!(outcome.record.frame_id(), 21);
        assert!(outcome.record.content_sequence > baseline.content_sequence.unwrap());
        publisher.join().expect("publisher");
    }

    #[test]
    fn wait_times_out_instead_of_returning_stale_pixels() {
        let mailbox =
            Arc::new(LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox"));
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        let baseline = FrameBaseline::from_record(mailbox.latest().as_ref());

        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            thread::spawn(move || {
                for id in 2..=20 {
                    mailbox.publish(frame(id, 1), region, false);
                    thread::sleep(Duration::from_millis(2));
                }
            })
        };

        let timeout = wait_for_new_frame(
            &mailbox,
            &baseline,
            FreshnessPolicy::NewContent,
            Duration::from_millis(60),
            Duration::from_millis(1),
        )
        .expect_err("stale republication must not satisfy the wait");
        assert!(timeout.last_candidate_frame_id.is_some());
        assert!(matches!(
            timeout.last_rejected,
            Some(StaleFrameReason::ContentNotNewer { .. })
        ));
        publisher.join().expect("publisher");
    }

    #[test]
    fn post_action_capture_accepts_unchanged_pixels_captured_after_the_barrier() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        let completed_at = crate::monotonic_now_ns();
        let baseline = FrameBaseline::capture_at(&mailbox, completed_at);
        assert_eq!(baseline.basis, BaselineBasis::CompletionTimestamp);
        assert_eq!(baseline.capture_barrier_ns, Some(completed_at));

        // The capture loop performs a new capture after completion. WGC has no
        // new compositor content to deliver, so it returns the same pixels
        // with fresh = false and an inherited content provenance.
        let captured_at = crate::monotonic_now_ns();
        mailbox.publish_captured(frame(2, 1), region, false, captured_at);
        let candidate = mailbox.latest().expect("candidate");
        assert!(candidate.received_at_ns > completed_at);
        assert_eq!(candidate.content_sequence, baseline.content_sequence.unwrap());

        // The strict policy still rejects unchanged content...
        assert!(matches!(
            baseline.validate_with(FreshnessPolicy::NewContent, &candidate),
            Err(StaleFrameReason::ContentNotNewer { .. })
        ));
        // ...but the post-action-capture policy accepts it, because a capture
        // really did start after the action completed.
        baseline
            .validate_with(FreshnessPolicy::PostActionCapture, &candidate)
            .expect("unchanged pixels captured after the action are acceptable");
    }

    #[test]
    fn post_action_capture_rejects_a_pre_action_capture_published_late() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);

        let pre_action_capture = crate::monotonic_now_ns();
        thread::sleep(Duration::from_millis(2));
        let completed_at = crate::monotonic_now_ns();
        let baseline = FrameBaseline::capture_at(&mailbox, completed_at);
        assert_eq!(baseline.frame_id, Some(1));

        // A capture that began before completion but was published after it is
        // exactly the "pre-action cached frame in new clothing" case.
        mailbox.publish_captured(frame(2, 1), region, false, pre_action_capture);
        let candidate = mailbox.latest().expect("candidate");
        assert!(candidate.received_at_ns > completed_at);
        assert!(candidate.captured_at_ns < completed_at);
        assert!(matches!(
            baseline.validate_with(FreshnessPolicy::PostActionCapture, &candidate),
            Err(StaleFrameReason::CaptureNotPostAction { .. })
        ));
    }

    #[test]
    fn completion_time_selects_the_frame_current_then() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        let region = Rect::virtual_desktop(0, 0, 4, 3);
        mailbox.publish(frame(1, 1), region, true);
        let completed_at = crate::monotonic_now_ns();
        thread::sleep(Duration::from_millis(2));
        // A frame that arrives after completion but before feedback receipt
        // must not become the baseline.
        mailbox.publish(frame(2, 2), region, true);

        let baseline = FrameBaseline::capture_at(&mailbox, completed_at);
        assert_eq!(baseline.basis, BaselineBasis::CompletionTimestamp);
        assert_eq!(baseline.frame_id, Some(1));
        baseline
            .validate(&mailbox.latest().expect("candidate"))
            .expect("the post-completion frame is new");
    }

    #[test]
    fn unusable_completion_timestamps_fall_back_to_receipt_time() {
        let mailbox = LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox");
        mailbox.publish(frame(1, 1), Rect::virtual_desktop(0, 0, 4, 3), true);

        let future = crate::monotonic_now_ns().saturating_add(1_000_000_000);
        let baseline = FrameBaseline::capture_at(&mailbox, future);
        assert_eq!(baseline.basis, BaselineBasis::ReceiptTime);
        assert_eq!(baseline.frame_id, Some(1));

        let zero = FrameBaseline::capture_at(&mailbox, 0);
        assert_eq!(zero.basis, BaselineBasis::ReceiptTime);
        assert_eq!(zero.frame_id, Some(1));

        let ancient = FrameBaseline::capture_at(&mailbox, 1);
        // If the process has been running for more than the maximum age, this
        // is too old; otherwise it is usable but no retained frame existed
        // then, so the receipt-time fallback still applies.
        assert!(matches!(
            ancient.basis,
            BaselineBasis::ReceiptTime | BaselineBasis::CompletionTimestamp
        ));
    }
}
