//! Bounded latest-frame mailbox and recent-frame cache.
//!
//! The mailbox is the only hand-off between the capture thread and consumers.
//! It retains at most [`MailboxConfig::max_frames`] frames (three by default).
//! Publishing a frame when the mailbox is full evicts the oldest frame and
//! records an overwrite, so a slow consumer can never cause unbounded growth
//! or an unbounded backlog.

use screenshot_core::{Error, Frame, MonitorId, Rect};
use std::collections::VecDeque;
use std::sync::{Arc, Mutex, MutexGuard};

/// Default number of frames retained by a mailbox.
pub const DEFAULT_MAILBOX_CAPACITY: usize = 3;

/// Bounded mailbox configuration.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MailboxConfig {
    /// Maximum number of retained frames. Must be at least one.
    pub max_frames: usize,
}

impl Default for MailboxConfig {
    fn default() -> Self {
        Self {
            max_frames: DEFAULT_MAILBOX_CAPACITY,
        }
    }
}

impl MailboxConfig {
    /// Validates the configuration.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] when `max_frames` is zero. A mailbox
    /// must retain at least the newest frame.
    pub fn validate(&self) -> Result<(), Error> {
        if self.max_frames == 0 {
            return Err(Error::invalid_argument(
                "mailbox max_frames must be at least 1",
            ));
        }
        Ok(())
    }
}

/// A cached frame and the metadata recorded when it was published.
///
/// The pixel buffer is shared through an [`Arc`]. Holding a record is an
/// explicit decision; the mailbox itself never grows beyond its configured
/// frame count.
#[derive(Debug, Clone)]
pub struct FrameRecord {
    /// The captured pixels and their frame metadata.
    pub frame: Arc<Frame>,
    /// Strictly increasing publish sequence assigned by the mailbox.
    pub sequence: u64,
    /// Monotonic time at which the mailbox received the frame.
    pub received_at_ns: u64,
    /// The frame's area in virtual-desktop physical pixels.
    ///
    /// For monitor captures this is the monitor bounds; for region captures it
    /// is the absolute region.
    pub region: Rect,
    /// Whether the pixels came from a newly delivered compositor frame.
    pub fresh: bool,
    /// Monotonic time at which the capture call that produced this frame
    /// started.
    ///
    /// This is earlier than [`FrameRecord::received_at_ns`] (a frame cannot be
    /// published before its capture starts) and is the timestamp that proves a
    /// frame was captured *after* an action completed, even when the captured
    /// content did not change. [`FrameRecord::fresh`] describes the pixels;
    /// `captured_at_ns` describes when the capture was performed.
    pub captured_at_ns: u64,
    /// Publish sequence of the most recent fresh frame at or before this
    /// record.
    ///
    /// Repeated publishes carry the pixels of the last freshly delivered
    /// compositor frame. This field proves which delivery produced those
    /// pixels even after the fresh record itself has been evicted. It is `0`
    /// when no fresh frame has been published yet.
    ///
    /// It is content provenance, not a substitute for `sequence`: a repeated
    /// publish has a larger `sequence` but the same `content_sequence`.
    pub content_sequence: u64,
}

impl FrameRecord {
    /// Returns the backend frame id.
    pub fn frame_id(&self) -> u64 {
        self.frame.frame_id()
    }

    /// Returns the backend frame timestamp in nanoseconds.
    pub fn timestamp_ns(&self) -> u64 {
        self.frame.timestamp_ns()
    }

    /// Returns the monotonic time at which this frame's capture started.
    pub fn captured_at_ns(&self) -> u64 {
        self.captured_at_ns
    }

    /// Returns the monitor associated with the frame.
    pub fn monitor_id(&self) -> MonitorId {
        self.frame.monitor_id()
    }
}

/// Result of one mailbox publish.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PublishOutcome {
    /// Sequence assigned to the new frame.
    pub sequence: u64,
    /// Whether the oldest retained frame was evicted to make room.
    pub overwritten: bool,
    /// Bytes released by eviction.
    pub evicted_bytes: usize,
}

/// Current mailbox occupancy.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MailboxStats {
    /// Configured frame limit.
    pub capacity: usize,
    /// Frames currently retained.
    pub len: usize,
    /// Total successful publishes.
    pub published: u64,
    /// Publishes that evicted an older frame.
    pub overwritten: u64,
    /// Bytes retained across all cached frames.
    pub total_bytes: usize,
    /// Highest `total_bytes` observed.
    pub max_total_bytes: usize,
}

struct MailboxState {
    frames: VecDeque<FrameRecord>,
    next_sequence: u64,
    published: u64,
    overwritten: u64,
    total_bytes: usize,
    max_total_bytes: usize,
    last_content_sequence: u64,
}

/// A thread-safe, hard-bounded mailbox of the most recent frames.
///
/// Memory is bounded by `max_frames * frame_size`; the mailbox never queues
/// more than the configured number of frames and never blocks a publisher.
pub struct LatestFrameMailbox {
    config: MailboxConfig,
    state: Mutex<MailboxState>,
}

impl LatestFrameMailbox {
    /// Creates an empty mailbox.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] when the configuration is invalid.
    pub fn new(config: MailboxConfig) -> Result<Self, Error> {
        config.validate()?;
        Ok(Self {
            config,
            state: Mutex::new(MailboxState {
                frames: VecDeque::with_capacity(config.max_frames),
                next_sequence: 0,
                published: 0,
                overwritten: 0,
                total_bytes: 0,
                max_total_bytes: 0,
                last_content_sequence: 0,
            }),
        })
    }

    fn lock(&self) -> MutexGuard<'_, MailboxState> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Publishes a frame, evicting the oldest frame when the mailbox is full.
    ///
    /// The record's capture time defaults to the publish time. Use
    /// [`LatestFrameMailbox::publish_captured`] when the caller knows when the
    /// capture call actually started.
    ///
    /// This never blocks on consumers and never grows beyond the configured
    /// capacity.
    pub fn publish(&self, frame: Arc<Frame>, region: Rect, fresh: bool) -> PublishOutcome {
        self.publish_captured(frame, region, fresh, crate::monotonic_now_ns())
    }

    /// Publishes a frame together with the monotonic time at which its capture
    /// call started.
    ///
    /// `captured_at_ns` is clamped to the publish time so a record can never
    /// claim that its capture started after it was published. The value is
    /// used by action feedback to prove that a frame was captured after an
    /// action completed, even when its pixels are unchanged (WGC and DXGI
    /// return the most recent compositor content with `fresh = false` on a
    /// static target).
    ///
    /// This never blocks on consumers and never grows beyond the configured
    /// capacity.
    pub fn publish_captured(
        &self,
        frame: Arc<Frame>,
        region: Rect,
        fresh: bool,
        captured_at_ns: u64,
    ) -> PublishOutcome {
        let received_at_ns = crate::monotonic_now_ns();
        let captured_at_ns = captured_at_ns.min(received_at_ns);
        let frame_bytes = frame.data().len();
        let mut state = self.lock();

        state.next_sequence = state.next_sequence.wrapping_add(1);
        let sequence = state.next_sequence;
        let content_sequence = if fresh {
            state.last_content_sequence = sequence;
            sequence
        } else {
            state.last_content_sequence
        };
        let mut overwritten = false;
        let mut evicted_bytes = 0usize;

        while state.frames.len() >= self.config.max_frames {
            if let Some(evicted) = state.frames.pop_front() {
                evicted_bytes += evicted.frame.data().len();
                state.total_bytes = state.total_bytes.saturating_sub(evicted.frame.data().len());
                state.overwritten = state.overwritten.wrapping_add(1);
                overwritten = true;
            } else {
                break;
            }
        }

        state.total_bytes = state.total_bytes.saturating_add(frame_bytes);
        state.max_total_bytes = state.max_total_bytes.max(state.total_bytes);
        state.published = state.published.wrapping_add(1);
        state.frames.push_back(FrameRecord {
            frame,
            sequence,
            received_at_ns,
            region,
            fresh,
            captured_at_ns,
            content_sequence,
        });

        PublishOutcome {
            sequence,
            overwritten,
            evicted_bytes,
        }
    }

    /// Returns the newest retained frame, if any.
    pub fn latest(&self) -> Option<FrameRecord> {
        self.lock().frames.back().cloned()
    }

    /// Returns all retained frames ordered from oldest to newest.
    pub fn snapshot(&self) -> Vec<FrameRecord> {
        self.lock().frames.iter().cloned().collect()
    }

    /// Returns the number of retained frames.
    pub fn len(&self) -> usize {
        self.lock().frames.len()
    }

    /// Returns whether the mailbox currently holds no frames.
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Returns the configured capacity.
    pub fn capacity(&self) -> usize {
        self.config.max_frames
    }

    /// Returns the bytes retained by all cached frames.
    pub fn total_bytes(&self) -> usize {
        self.lock().total_bytes
    }

    /// Returns a consistent occupancy snapshot.
    pub fn stats(&self) -> MailboxStats {
        let state = self.lock();
        MailboxStats {
            capacity: self.config.max_frames,
            len: state.frames.len(),
            published: state.published,
            overwritten: state.overwritten,
            total_bytes: state.total_bytes,
            max_total_bytes: state.max_total_bytes,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_core::{
        CaptureSource, FrameBuffer, FrameParams, MonitorId, PixelFormat, Rect,
    };

    fn test_frame(frame_id: u64, width: u32, height: u32) -> Arc<Frame> {
        let stride = width * 4;
        let params = FrameParams {
            frame_id,
            width,
            height,
            stride,
            pixel_format: PixelFormat::Bgra8,
            timestamp_ns: frame_id * 1_000,
            monitor_id: MonitorId::new(7),
            origin_x: -10,
            origin_y: 20,
            capture_source: CaptureSource::MonitorOutput,
            window: None,
        };
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("valid layout");
        Arc::new(Frame::new(params, FrameBuffer::zeroed(len)).expect("valid frame"))
    }

    fn mailbox(capacity: usize) -> LatestFrameMailbox {
        LatestFrameMailbox::new(MailboxConfig {
            max_frames: capacity,
        })
        .expect("valid mailbox")
    }

    #[test]
    fn default_capacity_is_three_and_zero_is_rejected() {
        assert_eq!(MailboxConfig::default().max_frames, 3);
        assert!(LatestFrameMailbox::new(MailboxConfig { max_frames: 0 }).is_err());
    }

    #[test]
    fn newest_frame_overwrites_the_oldest_with_a_hard_bound() {
        let mailbox = mailbox(3);
        for frame_id in 1..=10 {
            mailbox.publish(test_frame(frame_id, 4, 4), Rect::virtual_desktop(0, 0, 4, 4), true);
        }

        let ids: Vec<u64> = mailbox
            .snapshot()
            .iter()
            .map(|record| record.frame_id())
            .collect();
        assert_eq!(ids, vec![8, 9, 10]);
        assert_eq!(mailbox.len(), 3);
        assert_eq!(mailbox.latest().expect("latest").frame_id(), 10);

        let stats = mailbox.stats();
        assert_eq!(stats.published, 10);
        assert_eq!(stats.overwritten, 7);
        assert_eq!(stats.len, 3);
        assert_eq!(stats.total_bytes, 3 * 4 * 4 * 4);
        assert_eq!(stats.max_total_bytes, stats.total_bytes);
    }

    #[test]
    fn record_carries_frame_metadata_and_region() {
        let mailbox = mailbox(2);
        let frame = test_frame(42, 8, 6);
        let region = Rect::virtual_desktop(-10, 20, 8, 6);
        let outcome = mailbox.publish(Arc::clone(&frame), region, false);

        assert_eq!(outcome.sequence, 1);
        assert!(!outcome.overwritten);
        let record = mailbox.latest().expect("latest");
        assert_eq!(record.frame_id(), 42);
        assert_eq!(record.timestamp_ns(), 42_000);
        assert_eq!(record.monitor_id(), MonitorId::new(7));
        assert_eq!(record.region, region);
        assert!(!record.fresh);
        assert_eq!(record.frame.width(), 8);
        assert_eq!(record.frame.height(), 6);
    }

    #[test]
    fn capture_time_is_recorded_and_clamped_to_publish_time() {
        let mailbox = mailbox(3);
        let frame = test_frame(1, 2, 2);
        let region = Rect::virtual_desktop(0, 0, 2, 2);

        let before = crate::monotonic_now_ns();
        let explicit = crate::monotonic_now_ns();
        mailbox.publish_captured(Arc::clone(&frame), region, true, explicit);
        let record = mailbox.latest().expect("latest");
        assert_eq!(record.captured_at_ns(), explicit);
        assert!(record.captured_at_ns() >= before);
        assert!(record.captured_at_ns() <= record.received_at_ns);

        // A capture time in the future is clamped to the publish time: a
        // record can never claim to have been captured after it was published.
        mailbox.publish_captured(Arc::clone(&frame), region, true, u64::MAX);
        let clamped = mailbox.latest().expect("latest");
        assert_eq!(clamped.captured_at_ns(), clamped.received_at_ns);

        // The plain publish path stamps the time the publish began, which
        // keeps the existing contract for callers that do not track capture
        // starts.
        mailbox.publish(frame, region, true);
        let defaulted = mailbox.latest().expect("latest");
        assert!(defaulted.captured_at_ns() <= defaulted.received_at_ns);
        assert!(defaulted.received_at_ns - defaulted.captured_at_ns() < 1_000_000);
    }

    #[test]
    fn repeated_publishes_inherit_the_fresh_content_sequence() {
        let mailbox = mailbox(3);
        mailbox.publish(test_frame(1, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), true);
        mailbox.publish(test_frame(2, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), false);
        mailbox.publish(test_frame(3, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), false);
        let records = mailbox.snapshot();
        assert_eq!(records[0].content_sequence, 1);
        assert_eq!(records[1].content_sequence, 1);
        assert_eq!(records[2].content_sequence, 1);
        assert_eq!(records[2].sequence, 3);

        mailbox.publish(test_frame(4, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), true);
        mailbox.publish(test_frame(5, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), false);
        let records = mailbox.snapshot();
        let newest = records.last().expect("newest");
        assert_eq!(newest.content_sequence, 4);
        assert_eq!(newest.sequence, 5);
        assert!(newest.content_sequence < newest.sequence);
    }

    #[test]
    fn repeated_publishes_before_any_fresh_frame_have_zero_content_sequence() {
        let mailbox = mailbox(2);
        mailbox.publish(test_frame(1, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), false);
        assert_eq!(mailbox.latest().expect("latest").content_sequence, 0);
    }

    #[test]
    fn sequences_and_received_times_increase() {
        let mailbox = mailbox(3);
        for frame_id in 1..=5 {
            mailbox.publish(test_frame(frame_id, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), true);
        }
        let records = mailbox.snapshot();
        assert!(records.windows(2).all(|pair| pair[0].sequence < pair[1].sequence));
        assert!(records
            .windows(2)
            .all(|pair| pair[0].received_at_ns <= pair[1].received_at_ns));
    }

    #[test]
    fn byte_accounting_follows_frames_of_different_sizes() {
        let mailbox = mailbox(2);
        mailbox.publish(test_frame(1, 4, 4), Rect::virtual_desktop(0, 0, 4, 4), true);
        mailbox.publish(test_frame(2, 8, 8), Rect::virtual_desktop(0, 0, 8, 8), true);
        assert_eq!(mailbox.total_bytes(), 64 + 256);
        mailbox.publish(test_frame(3, 2, 2), Rect::virtual_desktop(0, 0, 2, 2), true);
        assert_eq!(mailbox.total_bytes(), 256 + 16);
        assert_eq!(mailbox.stats().max_total_bytes, 320);
    }

    #[test]
    fn a_slow_consumer_cannot_grow_the_mailbox() {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::thread;

        let mailbox = Arc::new(mailbox(3));
        let done = Arc::new(AtomicBool::new(false));

        let observer = {
            let mailbox = Arc::clone(&mailbox);
            let done = Arc::clone(&done);
            thread::spawn(move || {
                while !done.load(Ordering::SeqCst) {
                    assert!(mailbox.len() <= 3);
                    assert!(mailbox.total_bytes() <= 3 * 4 * 4 * 4);
                }
            })
        };

        for frame_id in 1..=5_000 {
            mailbox.publish(
                test_frame(frame_id, 4, 4),
                Rect::virtual_desktop(0, 0, 4, 4),
                frame_id % 2 == 0,
            );
        }
        done.store(true, Ordering::SeqCst);
        observer.join().expect("observer");

        let stats = mailbox.stats();
        assert_eq!(stats.published, 5_000);
        assert_eq!(stats.len, 3);
        assert_eq!(stats.overwritten, 4_997);
        assert!(stats.max_total_bytes <= 3 * 4 * 4 * 4);
    }
}
