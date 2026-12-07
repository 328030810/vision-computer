//! Capture benchmark harness, environment collection, and report rendering.
//!
//! The harness drives the real Windows backends through a
//! [`screenshot_feedback::CaptureSession`] and reports measured frame rate,
//! capture-latency percentiles, frame-wait time, buffer-copy time, process CPU,
//! and process memory. It never invents a result: a backend that cannot
//! initialize or capture is reported as unavailable/failed with the native
//! error text.
//!
//! Both the `screenshot-benchmark` binary and `screenshot-cli benchmark` use
//! this library, so the two entry points produce the same measurements and the
//! same JSON schema.
//!
//! # Example
//!
//! ```no_run
//! use screenshot_benchmark::{run_benchmark, BenchmarkConfig};
//! use std::time::Duration;
//!
//! let report = run_benchmark(&BenchmarkConfig {
//!     duration: Duration::from_secs(5),
//!     ..Default::default()
//! });
//! println!("{}", screenshot_benchmark::render_table(&report));
//! # Ok::<(), screenshot_core::Error>(())
//! ```
#![deny(missing_docs)]

pub mod environment;
pub mod report;
pub mod runner;
pub mod sampler;

pub use environment::{collect_environment, EnvironmentInfo, MonitorSummary};
pub use report::{
    BackendBenchmark, BenchmarkReport, BenchmarkStatus, Dist, MemoryStats, render_table, to_json,
};
pub use runner::{run_benchmark, run_backends, BenchmarkConfig};
pub use sampler::WindowsProcessSampler;
