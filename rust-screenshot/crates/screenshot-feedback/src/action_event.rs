//! Action completion and failure events.
//!
//! These types are the input side of the action-feedback loop. An external
//! action executor performs a click, keystroke sequence, drag, or scroll and
//! reports exactly one [`ActionCompleted`] or [`ActionFailed`] event with a
//! unique [`ActionId`]. The feedback layer uses the event's completion time
//! to pick the action baseline frame and returns the correlation through
//! [`crate::ActionFeedback`].
//!
//! The action executor is deliberately not implemented here. This crate only
//! defines the event contract and the screenshot-feedback synchronization.

use screenshot_core::{Rect, WindowId};
use std::fmt;

/// Identifier that correlates one action with its feedback.
///
/// The executor assigns the identifier. It must be unique for the lifetime of
/// the feedback session; the feedback layer never invents or rewrites it.
/// Values are opaque and only compared for equality; their ordering is not
/// meaningful.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct ActionId(u64);

impl ActionId {
    /// Creates an action identifier from a raw value.
    pub const fn new(raw: u64) -> Self {
        Self(raw)
    }

    /// Returns the raw value supplied by the action executor.
    pub const fn raw(self) -> u64 {
        self.0
    }
}

impl From<u64> for ActionId {
    fn from(raw: u64) -> Self {
        Self::new(raw)
    }
}

impl fmt::Display for ActionId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "action {}", self.0)
    }
}

/// The kind of input action an executor performed.
///
/// Every kind follows the same feedback contract; the kind is carried through
/// to the feedback for traceability and is never used to guess whether a
/// frame changed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[non_exhaustive]
pub enum ActionKind {
    /// A mouse click (press and release at one position).
    Click,
    /// Keyboard input, including text entry.
    Type,
    /// A mouse drag (press, move, release).
    Drag,
    /// A mouse-wheel scroll.
    Scroll,
    /// Any other action reported by an executor.
    Other,
}

impl ActionKind {
    /// Returns a short stable name for logs and diagnostics.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Click => "click",
            Self::Type => "type",
            Self::Drag => "drag",
            Self::Scroll => "scroll",
            Self::Other => "other",
        }
    }
}

impl fmt::Display for ActionKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Reported by the action executor after an action finished successfully.
///
/// `completed_at_ns` must come from a monotonic clock. Use
/// [`ActionCompleted::new`] for an in-process executor: it stamps the event
/// with [`crate::monotonic_now_ns`], the same clock the mailbox uses. When
/// that timestamp is usable, the feedback layer selects the baseline frame
/// that was current at that instant, not merely the newest frame at the time
/// the event happened to be delivered.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActionCompleted {
    /// Unique identifier for this action.
    pub action_id: ActionId,
    /// What kind of action was performed.
    pub action_type: ActionKind,
    /// Monotonic-clock completion timestamp in nanoseconds.
    pub completed_at_ns: u64,
    /// Optional area the action targeted, in virtual-desktop physical pixels.
    ///
    /// [`crate::FeedbackMode::Region`] feedback requires this rectangle. It is
    /// also used as the default stability-detection region when the stability
    /// configuration does not name one.
    pub target_region: Option<Rect>,
    /// Optional window the action targeted.
    ///
    /// [`crate::FeedbackMode::Window`] feedback requires this to match the
    /// capture session's bound window, when it is supplied.
    pub target_window_id: Option<WindowId>,
    /// Optional executor summary, for example `"clicked left button"`.
    pub result_summary: Option<String>,
}

impl ActionCompleted {
    /// Creates a completion event stamped with the feedback crate's monotonic
    /// clock.
    pub fn new(action_id: ActionId, action_type: ActionKind) -> Self {
        Self::at(action_id, action_type, crate::monotonic_now_ns())
    }

    /// Creates a completion event with an explicit monotonic timestamp.
    ///
    /// External executors should prefer [`ActionCompleted::new`] inside this
    /// process. A timestamp from a different process or clock is accepted but
    /// the feedback layer will fall back to receipt-time baseline selection,
    /// because clocks cannot be compared across processes.
    pub fn at(action_id: ActionId, action_type: ActionKind, completed_at_ns: u64) -> Self {
        Self {
            action_id,
            action_type,
            completed_at_ns,
            target_region: None,
            target_window_id: None,
            result_summary: None,
        }
    }

    /// Sets the targeted area (virtual-desktop physical pixels).
    pub fn with_target_region(mut self, region: Rect) -> Self {
        self.target_region = Some(region);
        self
    }

    /// Sets the targeted window identifier.
    pub fn with_target_window(mut self, window_id: WindowId) -> Self {
        self.target_window_id = Some(window_id);
        self
    }

    /// Sets a human-readable executor summary.
    pub fn with_summary(mut self, summary: impl Into<String>) -> Self {
        self.result_summary = Some(summary.into());
        self
    }
}

/// Reported by the action executor when an action failed.
///
/// A failed action produces an explicit unsuccessful [`crate::ActionFeedback`]
/// immediately. No frame is captured or fabricated for it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActionFailed {
    /// Unique identifier for the failed action.
    pub action_id: ActionId,
    /// What kind of action was attempted.
    pub action_type: ActionKind,
    /// Executor-defined error code, for example `"input_rejected"`.
    pub error_code: String,
    /// Human-readable failure description.
    pub error_message: String,
    /// Monotonic-clock failure timestamp in nanoseconds.
    pub failed_at_ns: u64,
}

impl ActionFailed {
    /// Creates a failure event stamped with the feedback crate's monotonic
    /// clock.
    pub fn new(
        action_id: ActionId,
        action_type: ActionKind,
        error_code: impl Into<String>,
        error_message: impl Into<String>,
    ) -> Self {
        Self::at(
            action_id,
            action_type,
            error_code,
            error_message,
            crate::monotonic_now_ns(),
        )
    }

    /// Creates a failure event with an explicit monotonic timestamp.
    pub fn at(
        action_id: ActionId,
        action_type: ActionKind,
        error_code: impl Into<String>,
        error_message: impl Into<String>,
        failed_at_ns: u64,
    ) -> Self {
        Self {
            action_id,
            action_type,
            error_code: error_code.into(),
            error_message: error_message.into(),
            failed_at_ns,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn action_ids_are_opaque_and_convert_from_raw_values() {
        let id = ActionId::new(42);
        assert_eq!(id.raw(), 42);
        assert_eq!(ActionId::from(42), id);
        assert_eq!(id.to_string(), "action 42");
        assert_ne!(ActionId::new(1), ActionId::new(2));
    }

    #[test]
    fn action_kinds_have_stable_names() {
        assert_eq!(ActionKind::Click.to_string(), "click");
        assert_eq!(ActionKind::Type.as_str(), "type");
        assert_eq!(ActionKind::Drag.as_str(), "drag");
        assert_eq!(ActionKind::Scroll.as_str(), "scroll");
        assert_eq!(ActionKind::Other.as_str(), "other");
    }

    #[test]
    fn completion_event_builders_preserve_all_fields() {
        let region = Rect::virtual_desktop(10, 20, 300, 200);
        let window = WindowId::new(7);
        let event = ActionCompleted::at(ActionId::new(9), ActionKind::Drag, 1_234)
            .with_target_region(region)
            .with_target_window(window)
            .with_summary("dragged to (400, 300)");

        assert_eq!(event.action_id, ActionId::new(9));
        assert_eq!(event.action_type, ActionKind::Drag);
        assert_eq!(event.completed_at_ns, 1_234);
        assert_eq!(event.target_region, Some(region));
        assert_eq!(event.target_window_id, Some(window));
        assert_eq!(event.result_summary.as_deref(), Some("dragged to (400, 300)"));
    }

    #[test]
    fn new_events_use_the_crate_monotonic_clock() {
        let before = crate::monotonic_now_ns();
        let completed = ActionCompleted::new(ActionId::new(1), ActionKind::Click);
        let failed = ActionFailed::new(
            ActionId::new(2),
            ActionKind::Type,
            "rejected",
            "the target window closed",
        );
        let after = crate::monotonic_now_ns();

        assert!(completed.completed_at_ns >= before);
        assert!(completed.completed_at_ns <= after);
        assert!(failed.failed_at_ns >= before);
        assert!(failed.failed_at_ns <= after);
        assert_eq!(failed.error_code, "rejected");
        assert_eq!(failed.error_message, "the target window closed");
    }
}
