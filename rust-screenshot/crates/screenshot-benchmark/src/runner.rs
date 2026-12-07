//! Benchmark runner built on a real persistent capture session.

use crate::environment::{collect_environment, EnvironmentInfo};
use crate::report::{
    BackendBenchmark, BenchmarkReport, BenchmarkStatus, Dist, MemoryStats,
};
use crate::sampler::WindowsProcessSampler;
use screenshot_feedback::{
    CaptureSession, CaptureSessionConfig, PerformanceSnapshot, SessionState, SessionTarget,
};
use screenshot_windows::{BackendKind, WindowsCapture};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// Benchmark configuration.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BenchmarkConfig {
    /// Measurement duration per backend.
    pub duration: Duration,
    /// Requested capture rate.
    pub target_fps: u32,
    /// Maximum wait for a new compositor frame per capture call.
    pub frame_wait: Duration,
    /// Interval between process CPU/memory samples.
    pub process_sample_interval: Duration,
}

impl Default for BenchmarkConfig {
    fn default() -> Self {
        Self {
            duration: Duration::from_secs(5),
            target_fps: 30,
            frame_wait: Duration::from_millis(5),
            process_sample_interval: Duration::from_millis(500),
        }
    }
}

impl BenchmarkConfig {
    /// Validates the configuration.
    ///
    /// # Errors
    ///
    /// Returns [`screenshot_core::Error::InvalidArgument`] when the duration is
    /// zero, the target FPS is zero, or the sample interval is zero.
    pub fn validate(&self) -> Result<(), screenshot_core::Error> {
        if self.duration.is_zero() {
            return Err(screenshot_core::Error::invalid_argument(
                "benchmark duration must be greater than zero",
            ));
        }
        if self.target_fps == 0 {
            return Err(screenshot_core::Error::invalid_argument(
                "benchmark target_fps must be at least 1",
            ));
        }
        if self.process_sample_interval.is_zero() {
            return Err(screenshot_core::Error::invalid_argument(
                "benchmark process_sample_interval must be greater than zero",
            ));
        }
        Ok(())
    }
}

fn now_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| u64::try_from(elapsed.as_millis()).unwrap_or(u64::MAX))
        .unwrap_or(0)
}

fn failed_result(
    backend: &'static str,
    status: BenchmarkStatus,
    error: String,
    measured: Duration,
) -> BackendBenchmark {
    BackendBenchmark {
        backend,
        status,
        error: Some(error),
        measured_secs: measured.as_secs_f64(),
        frames_captured: 0,
        fresh_frames: 0,
        dropped_frames: 0,
        fps: 0.0,
        latency: Dist::default(),
        frame_wait: Dist::default(),
        buffer_copy: Dist::default(),
        cpu_percent: None,
        memory: None,
    }
}

fn result_from_snapshot(
    backend: &'static str,
    snapshot: PerformanceSnapshot,
    failure: Option<String>,
    measured: Duration,
) -> BackendBenchmark {
    let mut status = if failure.is_some() || snapshot.frames_captured == 0 {
        BenchmarkStatus::Failed
    } else {
        BenchmarkStatus::Completed
    };
    let mut error = failure;
    if status == BenchmarkStatus::Failed && error.is_none() {
        error = Some("the capture session produced no frames".to_string());
        status = BenchmarkStatus::Failed;
    }
    BackendBenchmark {
        backend,
        status,
        error,
        measured_secs: measured.as_secs_f64(),
        frames_captured: snapshot.frames_captured,
        fresh_frames: snapshot.fresh_frames,
        dropped_frames: snapshot.frames_dropped(),
        fps: snapshot.fps,
        latency: Dist::from_ns(snapshot.capture_latency_ns),
        frame_wait: Dist::from_ns(snapshot.frame_wait_ns),
        buffer_copy: Dist::from_ns(snapshot.buffer_copy_ns),
        cpu_percent: snapshot.cpu_percent.map(Dist::from_percent),
        memory: snapshot.memory_bytes.map(MemoryStats::from_bytes),
    }
}

/// Benchmarks one backend by running a real persistent capture session.
///
/// A backend that cannot initialize is reported as
/// [`BenchmarkStatus::Unavailable`]; a session that fails or produces no frames
/// is [`BenchmarkStatus::Failed`]. Neither case fabricates statistics.
pub fn benchmark_backend(kind: BackendKind, config: &BenchmarkConfig) -> BackendBenchmark {
    if let Err(error) = config.validate() {
        return failed_result(kind.name(), BenchmarkStatus::Failed, error.to_string(), Duration::ZERO);
    }
    let session_config = CaptureSessionConfig {
        target: SessionTarget::PrimaryMonitor,
        target_fps: config.target_fps,
        frame_wait: config.frame_wait,
        process_sample_interval: config.process_sample_interval,
        ..Default::default()
    };
    let factory = move || WindowsCapture::new(&[kind]);
    let sampler = Box::new(WindowsProcessSampler::new());
    let started = Instant::now();
    let mut session = match CaptureSession::start_with_sampler(
        session_config,
        factory,
        Some(sampler),
    ) {
        Ok(session) => session,
        Err(error) => {
            return failed_result(
                kind.name(),
                BenchmarkStatus::Unavailable,
                error.to_string(),
                started.elapsed(),
            );
        }
    };

    let mut failure = None;
    while started.elapsed() < config.duration {
        let remaining = config.duration.saturating_sub(started.elapsed());
        std::thread::sleep(remaining.min(Duration::from_millis(50)));
        if let SessionState::Failed { error } = &session.snapshot().state {
            failure = Some(error.to_string());
            break;
        }
    }
    let snapshot = session.stop();
    if failure.is_none() {
        if let SessionState::Failed { error } = &snapshot.state {
            failure = Some(error.to_string());
        }
    }
    let measured = started.elapsed();
    result_from_snapshot(kind.name(), snapshot.performance, failure, measured)
}

/// Runs the requested backends and returns a complete report.
///
/// The environment is collected before capture starts, so DXGI adapter
/// enumeration does not disturb a running session.
pub fn run_backends(kinds: &[BackendKind], config: &BenchmarkConfig) -> BenchmarkReport {
    let environment: EnvironmentInfo = collect_environment();
    let backends = kinds
        .iter()
        .copied()
        .map(|kind| benchmark_backend(kind, config))
        .collect();
    BenchmarkReport {
        tool_version: env!("CARGO_PKG_VERSION").to_string(),
        generated_at_unix_ms: now_unix_ms(),
        requested_duration_secs: config.duration.as_secs_f64(),
        target_fps: config.target_fps,
        environment,
        backends,
    }
}

/// Runs WGC, DXGI, and GDI.
pub fn run_benchmark(config: &BenchmarkConfig) -> BenchmarkReport {
    run_backends(
        &[BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi],
        config,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_feedback::{DistributionSummary, PerformanceSnapshot};

    fn snapshot(frames: u64) -> PerformanceSnapshot {
        let summary = DistributionSummary {
            count: frames,
            avg: 2_000_000.0,
            median: 2_000_000.0,
            p95: 3_000_000.0,
            p99: 4_000_000.0,
            min: 1_000_000.0,
            max: 5_000_000.0,
        };
        PerformanceSnapshot {
            elapsed: Duration::from_secs(5),
            frames_captured: frames,
            frames_published: frames,
            fresh_frames: frames / 10,
            frames_overwritten: 2,
            capture_errors: 1,
            topology_events: 0,
            recoveries: 0,
            native_sessions_created: 1,
            frame_wait_configured: true,
            process_sample_errors: 0,
            fps: frames as f64 / 5.0,
            frame_wait_ns: summary,
            capture_latency_ns: summary,
            buffer_copy_ns: summary,
            cpu_percent: Some(summary),
            memory_bytes: Some(summary),
        }
    }

    #[test]
    fn completed_snapshot_converts_every_metric() {
        let result = result_from_snapshot(
            "wgc",
            snapshot(150),
            None,
            Duration::from_secs(5),
        );
        assert_eq!(result.status, BenchmarkStatus::Completed);
        assert_eq!(result.frames_captured, 150);
        assert_eq!(result.fresh_frames, 15);
        assert_eq!(result.dropped_frames, 3);
        assert!((result.fps - 30.0).abs() < 1e-9);
        assert!((result.latency.median - 2.0).abs() < 1e-9);
        assert!((result.latency.p99 - 4.0).abs() < 1e-9);
        assert!(result.cpu_percent.is_some());
        assert!(result.memory.is_some());
    }

    #[test]
    fn empty_session_is_failed_not_completed() {
        let result = result_from_snapshot(
            "dxgi",
            snapshot(0),
            None,
            Duration::from_secs(5),
        );
        assert_eq!(result.status, BenchmarkStatus::Failed);
        assert!(result.error.as_deref().unwrap().contains("no frames"));
    }

    #[test]
    fn session_failure_keeps_the_reported_error() {
        let result = result_from_snapshot(
            "dxgi",
            snapshot(10),
            Some("device lost".to_string()),
            Duration::from_secs(5),
        );
        assert_eq!(result.status, BenchmarkStatus::Failed);
        assert_eq!(result.error.as_deref(), Some("device lost"));
    }

    #[test]
    fn invalid_configuration_is_rejected() {
        let mut config = BenchmarkConfig::default();
        config.duration = Duration::ZERO;
        assert!(config.validate().is_err());
        config.duration = Duration::from_secs(1);
        config.target_fps = 0;
        assert!(config.validate().is_err());
        config.target_fps = 30;
        config.process_sample_interval = Duration::ZERO;
        assert!(config.validate().is_err());
    }
}
