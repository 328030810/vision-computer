//! Process CPU and memory sampling interface.
//!
//! Sampling is platform-specific, so the capture session only depends on this
//! small trait. A Windows implementation supplied by the caller uses
//! `GetProcessTimes` and `GetProcessMemoryInfo`; a session without a sampler
//! simply reports no CPU/memory distributions.

use screenshot_core::Error;

/// One process CPU/memory observation.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ProcessSample {
    /// Process CPU usage since the previous sample, as a percentage of one
    /// logical CPU. Values above 100 mean the process used more than one core.
    pub cpu_percent: f64,
    /// Process memory in bytes. Implementations should use a stable committed
    /// or private-byte measure and document which one.
    pub memory_bytes: u64,
}

/// Supplies process CPU/memory samples to a capture session.
pub trait ProcessSampler: Send {
    /// Returns one sample.
    ///
    /// The first call may report `0.0` CPU because no previous timestamp
    /// exists. Errors are counted by the session and never stop capture.
    fn sample(&mut self) -> Result<ProcessSample, Error>;
}
