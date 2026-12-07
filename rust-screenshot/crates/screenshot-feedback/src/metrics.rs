//! Capture and process performance tracking.
//!
//! Every metric is kept in a fixed-size recent-sample window plus lifetime
//! accumulators. Memory therefore stays bounded no matter how long a capture
//! session runs. Percentiles describe the most recent
//! [`RECENT_SAMPLE_CAPACITY`] samples; `count`, `avg`, `min` and `max` describe
//! the whole session.

use std::collections::VecDeque;
use std::time::{Duration, Instant};

use crate::process::ProcessSample;

/// Number of recent samples retained per metric for percentile calculation.
pub const RECENT_SAMPLE_CAPACITY: usize = 10_000;

/// Summary of one metric.
///
/// Durations are in nanoseconds; CPU is in percent and memory in bytes.
/// Percentiles use the nearest-rank method over the recent-sample window.
/// An empty metric reports zeros.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct DistributionSummary {
    /// Number of lifetime samples.
    pub count: u64,
    /// Arithmetic mean over all lifetime samples.
    pub avg: f64,
    /// Median of the recent-sample window.
    pub median: f64,
    /// 95th percentile of the recent-sample window.
    pub p95: f64,
    /// 99th percentile of the recent-sample window.
    pub p99: f64,
    /// Minimum lifetime sample.
    pub min: f64,
    /// Maximum lifetime sample.
    pub max: f64,
}

impl DistributionSummary {
    /// Returns a summary with no samples.
    pub const fn empty() -> Self {
        Self {
            count: 0,
            avg: 0.0,
            median: 0.0,
            p95: 0.0,
            p99: 0.0,
            min: 0.0,
            max: 0.0,
        }
    }
}

#[derive(Debug, Clone)]
struct MetricWindow {
    recent: VecDeque<f64>,
    count: u64,
    sum: f64,
    min: f64,
    max: f64,
}

impl MetricWindow {
    fn new() -> Self {
        Self {
            recent: VecDeque::with_capacity(RECENT_SAMPLE_CAPACITY),
            count: 0,
            sum: 0.0,
            min: f64::INFINITY,
            max: f64::NEG_INFINITY,
        }
    }

    fn record(&mut self, value: f64) {
        if !value.is_finite() {
            return;
        }
        if self.recent.len() == RECENT_SAMPLE_CAPACITY {
            self.recent.pop_front();
        }
        self.recent.push_back(value);
        self.count = self.count.wrapping_add(1);
        self.sum += value;
        self.min = self.min.min(value);
        self.max = self.max.max(value);
    }

    fn summary(&self) -> DistributionSummary {
        if self.count == 0 {
            return DistributionSummary::empty();
        }
        let mut sorted: Vec<f64> = self.recent.iter().copied().collect();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        DistributionSummary {
            count: self.count,
            avg: self.sum / self.count as f64,
            median: percentile(&sorted, 0.50),
            p95: percentile(&sorted, 0.95),
            p99: percentile(&sorted, 0.99),
            min: self.min,
            max: self.max,
        }
    }
}

/// Nearest-rank percentile over a sorted, non-empty slice.
fn percentile(sorted: &[f64], fraction: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    let rank = (fraction * sorted.len() as f64).ceil().max(1.0) as usize;
    sorted[rank.min(sorted.len()) - 1]
}

/// One successfully captured frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FrameTiming {
    /// Time the backend waited for a compositor frame.
    pub frame_wait: Duration,
    /// Total duration of the capture call.
    pub capture_latency: Duration,
    /// Time spent copying pixels into the frame buffer.
    pub buffer_copy: Duration,
    /// Whether the pixels came from a newly delivered frame.
    pub fresh: bool,
    /// Whether publishing this frame evicted an older cached frame.
    pub overwritten: bool,
    /// Whether this capture created a new native session.
    pub native_session_created: bool,
}

/// Aggregate performance snapshot for a capture session.
#[derive(Debug, Clone, PartialEq)]
pub struct PerformanceSnapshot {
    /// Time since the capture thread started its tracker.
    pub elapsed: Duration,
    /// Frames captured successfully.
    pub frames_captured: u64,
    /// Frames published into the mailbox.
    pub frames_published: u64,
    /// Published frames whose pixels came from a newly delivered frame.
    pub fresh_frames: u64,
    /// Published frames that evicted an older frame from the mailbox.
    pub frames_overwritten: u64,
    /// Capture calls that returned an error.
    pub capture_errors: u64,
    /// Capture errors caused by a topology change.
    pub topology_events: u64,
    /// Successful topology recoveries.
    pub recoveries: u64,
    /// Native capture sessions/duplications created during the session.
    pub native_sessions_created: u64,
    /// Whether the backend accepted the configured frame wait.
    pub frame_wait_configured: bool,
    /// Process sampler failures.
    pub process_sample_errors: u64,
    /// Published frames per second over the whole session.
    pub fps: f64,
    /// Frame-wait time in nanoseconds.
    pub frame_wait_ns: DistributionSummary,
    /// Full capture-call latency in nanoseconds.
    pub capture_latency_ns: DistributionSummary,
    /// Buffer-copy time in nanoseconds.
    pub buffer_copy_ns: DistributionSummary,
    /// Process CPU usage in percent, when sampled.
    pub cpu_percent: Option<DistributionSummary>,
    /// Process memory in bytes, when sampled.
    pub memory_bytes: Option<DistributionSummary>,
}

impl PerformanceSnapshot {
    /// Returns frames lost to mailbox overwrites plus capture errors.
    pub fn frames_dropped(&self) -> u64 {
        self.frames_overwritten.wrapping_add(self.capture_errors)
    }
}

/// Bounded performance accumulator for one capture session.
pub struct PerformanceTracker {
    started: Instant,
    frame_wait_ns: MetricWindow,
    capture_latency_ns: MetricWindow,
    buffer_copy_ns: MetricWindow,
    cpu_percent: MetricWindow,
    memory_bytes: MetricWindow,
    frames_captured: u64,
    fresh_frames: u64,
    frames_overwritten: u64,
    capture_errors: u64,
    topology_events: u64,
    recoveries: u64,
    native_sessions_created: u64,
    frame_wait_configured: bool,
    process_samples: u64,
    process_sample_errors: u64,
}

impl PerformanceTracker {
    /// Starts a tracker; elapsed time is measured from this call.
    pub fn new() -> Self {
        Self {
            started: Instant::now(),
            frame_wait_ns: MetricWindow::new(),
            capture_latency_ns: MetricWindow::new(),
            buffer_copy_ns: MetricWindow::new(),
            cpu_percent: MetricWindow::new(),
            memory_bytes: MetricWindow::new(),
            frames_captured: 0,
            fresh_frames: 0,
            frames_overwritten: 0,
            capture_errors: 0,
            topology_events: 0,
            recoveries: 0,
            native_sessions_created: 0,
            frame_wait_configured: false,
            process_samples: 0,
            process_sample_errors: 0,
        }
    }

    /// Records whether the backend accepted the configured frame wait.
    pub fn record_frame_wait_configuration(&mut self, configured: bool) {
        self.frame_wait_configured = configured;
    }

    /// Records one successful capture.
    pub fn record_frame(&mut self, timing: FrameTiming) {
        self.frames_captured = self.frames_captured.wrapping_add(1);
        if timing.fresh {
            self.fresh_frames = self.fresh_frames.wrapping_add(1);
        }
        if timing.overwritten {
            self.frames_overwritten = self.frames_overwritten.wrapping_add(1);
        }
        if timing.native_session_created {
            self.native_sessions_created = self.native_sessions_created.wrapping_add(1);
        }
        self.frame_wait_ns
            .record(timing.frame_wait.as_nanos() as f64);
        self.capture_latency_ns
            .record(timing.capture_latency.as_nanos() as f64);
        self.buffer_copy_ns
            .record(timing.buffer_copy.as_nanos() as f64);
    }

    /// Records a capture error.
    pub fn record_capture_error(&mut self) {
        self.capture_errors = self.capture_errors.wrapping_add(1);
    }

    /// Records a capture error caused by a display-topology change.
    pub fn record_topology_event(&mut self) {
        self.topology_events = self.topology_events.wrapping_add(1);
    }

    /// Records a successful topology recovery.
    pub fn record_recovery(&mut self) {
        self.recoveries = self.recoveries.wrapping_add(1);
    }

    /// Records one process CPU/memory sample.
    pub fn record_process(&mut self, sample: ProcessSample) {
        self.process_samples = self.process_samples.wrapping_add(1);
        self.cpu_percent.record(sample.cpu_percent);
        self.memory_bytes.record(sample.memory_bytes as f64);
    }

    /// Records a process sampler failure.
    pub fn record_process_error(&mut self) {
        self.process_sample_errors = self.process_sample_errors.wrapping_add(1);
    }

    /// Returns a consistent snapshot of all counters and distributions.
    pub fn snapshot(&self) -> PerformanceSnapshot {
        let elapsed = self.started.elapsed();
        let frames_published = self.frames_captured;
        PerformanceSnapshot {
            elapsed,
            frames_captured: self.frames_captured,
            frames_published,
            fresh_frames: self.fresh_frames,
            frames_overwritten: self.frames_overwritten,
            capture_errors: self.capture_errors,
            topology_events: self.topology_events,
            recoveries: self.recoveries,
            native_sessions_created: self.native_sessions_created,
            frame_wait_configured: self.frame_wait_configured,
            process_sample_errors: self.process_sample_errors,
            fps: if elapsed.is_zero() {
                0.0
            } else {
                frames_published as f64 / elapsed.as_secs_f64()
            },
            frame_wait_ns: self.frame_wait_ns.summary(),
            capture_latency_ns: self.capture_latency_ns.summary(),
            buffer_copy_ns: self.buffer_copy_ns.summary(),
            cpu_percent: if self.process_samples == 0 {
                None
            } else {
                Some(self.cpu_percent.summary())
            },
            memory_bytes: if self.process_samples == 0 {
                None
            } else {
                Some(self.memory_bytes.summary())
            },
        }
    }
}

impl Default for PerformanceTracker {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_metrics_report_zeros() {
        let tracker = PerformanceTracker::new();
        let snapshot = tracker.snapshot();
        assert_eq!(snapshot.frames_captured, 0);
        assert_eq!(snapshot.frame_wait_ns, DistributionSummary::empty());
        assert_eq!(snapshot.capture_latency_ns, DistributionSummary::empty());
        assert_eq!(snapshot.buffer_copy_ns, DistributionSummary::empty());
        assert!(snapshot.cpu_percent.is_none());
        assert!(snapshot.memory_bytes.is_none());
    }

    #[test]
    fn percentiles_use_nearest_rank() {
        let mut window = MetricWindow::new();
        for value in 1..=100 {
            window.record(value as f64);
        }
        let summary = window.summary();
        assert_eq!(summary.count, 100);
        assert_eq!(summary.avg, 50.5);
        assert_eq!(summary.median, 50.0);
        assert_eq!(summary.p95, 95.0);
        assert_eq!(summary.p99, 99.0);
        assert_eq!(summary.min, 1.0);
        assert_eq!(summary.max, 100.0);
    }

    #[test]
    fn single_sample_has_identical_statistics() {
        let mut window = MetricWindow::new();
        window.record(7.5);
        let summary = window.summary();
        assert_eq!(summary.count, 1);
        assert_eq!(summary.avg, 7.5);
        assert_eq!(summary.median, 7.5);
        assert_eq!(summary.p95, 7.5);
        assert_eq!(summary.p99, 7.5);
    }

    #[test]
    fn recent_window_is_bounded_while_lifetime_statistics_are_not() {
        let mut window = MetricWindow::new();
        for value in 0..25_000 {
            window.record(value as f64);
        }
        assert_eq!(window.recent.len(), RECENT_SAMPLE_CAPACITY);

        let summary = window.summary();
        assert_eq!(summary.count, 25_000);
        assert_eq!(summary.min, 0.0);
        assert_eq!(summary.max, 24_999.0);
        // The recent window holds values 15000..=24999.
        assert_eq!(summary.median, 19_999.0);
        assert_eq!(summary.p95, 24_499.0);
        assert_eq!(summary.p99, 24_899.0);
        assert!((summary.avg - 12_499.5).abs() < 1e-9);
    }

    #[test]
    fn tracker_accumulates_frames_errors_and_process_samples() {
        let mut tracker = PerformanceTracker::new();
        std::thread::sleep(Duration::from_millis(2));
        for index in 0..10 {
            tracker.record_frame(FrameTiming {
                frame_wait: Duration::from_micros(index),
                capture_latency: Duration::from_micros(100 + index),
                buffer_copy: Duration::from_micros(50 + index),
                fresh: index % 2 == 0,
                overwritten: index >= 8,
                native_session_created: index == 0,
            });
        }
        tracker.record_capture_error();
        tracker.record_topology_event();
        tracker.record_recovery();
        tracker.record_process(ProcessSample {
            cpu_percent: 12.5,
            memory_bytes: 64 * 1024 * 1024,
        });
        tracker.record_process(ProcessSample {
            cpu_percent: 17.5,
            memory_bytes: 65 * 1024 * 1024,
        });
        tracker.record_process_error();

        let snapshot = tracker.snapshot();
        assert_eq!(snapshot.frames_captured, 10);
        assert_eq!(snapshot.frames_published, 10);
        assert_eq!(snapshot.fresh_frames, 5);
        assert_eq!(snapshot.frames_overwritten, 2);
        assert_eq!(snapshot.native_sessions_created, 1);
        assert_eq!(snapshot.capture_errors, 1);
        assert_eq!(snapshot.topology_events, 1);
        assert_eq!(snapshot.recoveries, 1);
        assert_eq!(snapshot.process_sample_errors, 1);
        assert_eq!(snapshot.frames_dropped(), 3);
        assert!(snapshot.fps > 0.0);
        assert_eq!(snapshot.frame_wait_ns.count, 10);
        assert_eq!(snapshot.frame_wait_ns.min, 0.0);
        assert_eq!(snapshot.frame_wait_ns.max, 9_000.0);
        assert_eq!(snapshot.capture_latency_ns.min, 100_000.0);
        assert_eq!(snapshot.buffer_copy_ns.min, 50_000.0);
        let cpu = snapshot.cpu_percent.expect("cpu samples");
        assert_eq!(cpu.count, 2);
        assert_eq!(cpu.avg, 15.0);
        let memory = snapshot.memory_bytes.expect("memory samples");
        assert_eq!(memory.count, 2);
        assert_eq!(memory.max, (65 * 1024 * 1024) as f64);
    }
}
