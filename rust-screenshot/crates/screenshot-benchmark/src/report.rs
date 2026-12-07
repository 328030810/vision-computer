//! Benchmark result model, JSON serialization, and human-readable table.

use crate::environment::EnvironmentInfo;
use screenshot_feedback::DistributionSummary;
use std::fmt::Write as _;

/// Outcome of one backend benchmark.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BenchmarkStatus {
    /// The backend initialized, captured frames, and the session completed.
    Completed,
    /// The backend could not initialize for this benchmark.
    Unavailable,
    /// The backend initialized but the capture session failed or produced no
    /// frames.
    Failed,
}

impl BenchmarkStatus {
    /// Returns the stable JSON/table name.
    pub const fn name(self) -> &'static str {
        match self {
            Self::Completed => "completed",
            Self::Unavailable => "unavailable",
            Self::Failed => "failed",
        }
    }
}

/// A distribution converted to milliseconds (or percent for CPU).
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Dist {
    /// Number of samples.
    pub samples: u64,
    /// Arithmetic mean over the session.
    pub avg: f64,
    /// Median of the recent-sample window.
    pub median: f64,
    /// 95th percentile.
    pub p95: f64,
    /// 99th percentile.
    pub p99: f64,
    /// Minimum sample.
    pub min: f64,
    /// Maximum sample.
    pub max: f64,
}

impl Dist {
    /// Converts a nanosecond distribution to milliseconds.
    pub fn from_ns(summary: DistributionSummary) -> Self {
        const NS_PER_MS: f64 = 1_000_000.0;
        Self {
            samples: summary.count,
            avg: summary.avg / NS_PER_MS,
            median: summary.median / NS_PER_MS,
            p95: summary.p95 / NS_PER_MS,
            p99: summary.p99 / NS_PER_MS,
            min: summary.min / NS_PER_MS,
            max: summary.max / NS_PER_MS,
        }
    }

    /// Converts a percent distribution; values are already percentages.
    pub fn from_percent(summary: DistributionSummary) -> Self {
        Self {
            samples: summary.count,
            avg: summary.avg,
            median: summary.median,
            p95: summary.p95,
            p99: summary.p99,
            min: summary.min,
            max: summary.max,
        }
    }

    /// Returns whether this distribution has no samples.
    pub fn is_empty(&self) -> bool {
        self.samples == 0
    }
}

/// Process memory summary in mebibytes.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct MemoryStats {
    /// Number of samples.
    pub samples: u64,
    /// Average working set in MiB.
    pub avg_mib: f64,
    /// Peak working set in MiB.
    pub max_mib: f64,
}

impl MemoryStats {
    /// Converts a byte distribution to MiB.
    pub fn from_bytes(summary: DistributionSummary) -> Self {
        const BYTES_PER_MIB: f64 = 1024.0 * 1024.0;
        Self {
            samples: summary.count,
            avg_mib: summary.avg / BYTES_PER_MIB,
            max_mib: summary.max / BYTES_PER_MIB,
        }
    }
}

/// Measured results for one backend.
#[derive(Debug, Clone, PartialEq)]
pub struct BackendBenchmark {
    /// Backend name (`wgc`, `dxgi`, `gdi`).
    pub backend: &'static str,
    /// Outcome.
    pub status: BenchmarkStatus,
    /// Error text when the status is not `Completed`.
    pub error: Option<String>,
    /// Wall-clock duration of the measurement.
    pub measured_secs: f64,
    /// Frames captured successfully.
    pub frames_captured: u64,
    /// Frames whose pixels came from a newly delivered compositor frame.
    pub fresh_frames: u64,
    /// Frames overwritten in the mailbox plus capture errors.
    pub dropped_frames: u64,
    /// Measured captures per second.
    pub fps: f64,
    /// Full capture-call latency.
    pub latency: Dist,
    /// Time spent waiting for a compositor frame.
    pub frame_wait: Dist,
    /// Time spent copying pixels.
    pub buffer_copy: Dist,
    /// Process CPU percentage, when sampled.
    pub cpu_percent: Option<Dist>,
    /// Process working-set memory, when sampled.
    pub memory: Option<MemoryStats>,
}

impl BackendBenchmark {
    /// Returns whether this backend produced a completed measurement.
    pub fn is_completed(&self) -> bool {
        self.status == BenchmarkStatus::Completed
    }
}

/// A full benchmark report.
#[derive(Debug, Clone, PartialEq)]
pub struct BenchmarkReport {
    /// Tool version that produced the report.
    pub tool_version: String,
    /// Wall-clock time in milliseconds since the Unix epoch.
    pub generated_at_unix_ms: u64,
    /// Requested duration per backend.
    pub requested_duration_secs: f64,
    /// Requested capture rate.
    pub target_fps: u32,
    /// Machine, display, and OS metadata.
    pub environment: EnvironmentInfo,
    /// One result per attempted backend, in execution order.
    pub backends: Vec<BackendBenchmark>,
}

impl BenchmarkReport {
    /// Returns whether at least one backend completed.
    pub fn any_completed(&self) -> bool {
        self.backends.iter().any(BackendBenchmark::is_completed)
    }
}

fn escape_json(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 8);
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04X}", c as u32);
            }
            c => out.push(c),
        }
    }
    out
}

fn json_string(text: &str) -> String {
    format!("\"{}\"", escape_json(text))
}

fn json_opt_string(value: &Option<String>) -> String {
    value.as_deref().map_or_else(|| "null".to_string(), json_string)
}

fn dist_json(dist: &Dist) -> String {
    format!(
        "{{ \"samples\": {}, \"avg_ms\": {:.4}, \"median_ms\": {:.4}, \"p95_ms\": {:.4}, \
         \"p99_ms\": {:.4}, \"min_ms\": {:.4}, \"max_ms\": {:.4} }}",
        dist.samples, dist.avg, dist.median, dist.p95, dist.p99, dist.min, dist.max
    )
}

fn percent_json(dist: &Dist) -> String {
    format!(
        "{{ \"samples\": {}, \"avg_percent\": {:.4}, \"median_percent\": {:.4}, \
         \"p95_percent\": {:.4}, \"p99_percent\": {:.4}, \"min_percent\": {:.4}, \
         \"max_percent\": {:.4} }}",
        dist.samples, dist.avg, dist.median, dist.p95, dist.p99, dist.min, dist.max
    )
}

fn percent_or_null_json(dist: &Option<Dist>) -> String {
    dist.as_ref().map_or_else(|| "null".to_string(), percent_json)
}

fn memory_json(memory: &Option<MemoryStats>) -> String {
    match memory {
        Some(memory) => format!(
            "{{ \"samples\": {}, \"avg_mib\": {:.4}, \"max_mib\": {:.4} }}",
            memory.samples, memory.avg_mib, memory.max_mib
        ),
        None => "null".to_string(),
    }
}

fn environment_json(environment: &EnvironmentInfo) -> String {
    let mut out = String::new();
    out.push_str("{\n");
    let _ = writeln!(
        out,
        "    \"os_version\": {},",
        json_string(&environment.os_version)
    );
    let _ = writeln!(
        out,
        "    \"windows_build\": {},",
        json_opt_string(&environment.windows_build)
    );
    let _ = writeln!(
        out,
        "    \"architecture\": {},",
        json_string(&environment.architecture)
    );
    let _ = writeln!(
        out,
        "    \"processor\": {},",
        json_string(&environment.processor)
    );
    let _ = writeln!(
        out,
        "    \"logical_processors\": {},",
        environment.logical_processors
    );
    let gpus: Vec<String> = environment.gpus.iter().map(|gpu| json_string(gpu)).collect();
    let _ = writeln!(out, "    \"gpus\": [{}],", gpus.join(", "));
    let _ = writeln!(
        out,
        "    \"gpu_error\": {},",
        json_opt_string(&environment.gpu_error)
    );
    out.push_str("    \"monitors\": [");
    if environment.monitors.is_empty() {
        out.push_str("],\n");
    } else {
        out.push('\n');
        for (index, monitor) in environment.monitors.iter().enumerate() {
            let comma = if index + 1 == environment.monitors.len() {
                ""
            } else {
                ","
            };
            let _ = writeln!(
                out,
                "      {{ \"name\": {}, \"width\": {}, \"height\": {}, \"origin_x\": {}, \
                 \"origin_y\": {}, \"dpi_x\": {}, \"dpi_y\": {}, \"scale\": {:.3}, \
                 \"primary\": {} }}{comma}",
                json_string(&monitor.name),
                monitor.width,
                monitor.height,
                monitor.origin_x,
                monitor.origin_y,
                monitor.dpi_x,
                monitor.dpi_y,
                monitor.scale,
                monitor.is_primary
            );
        }
        out.push_str("    ],\n");
    }
    let _ = writeln!(
        out,
        "    \"monitor_error\": {}",
        json_opt_string(&environment.monitor_error)
    );
    out.push_str("  }");
    out
}

fn backend_json(backend: &BackendBenchmark) -> String {
    let mut out = String::new();
    out.push_str("    {\n");
    let _ = writeln!(
        out,
        "      \"backend\": {},",
        json_string(backend.backend)
    );
    let _ = writeln!(
        out,
        "      \"status\": {},",
        json_string(backend.status.name())
    );
    let _ = writeln!(out, "      \"error\": {},", json_opt_string(&backend.error));
    let _ = writeln!(
        out,
        "      \"measured_secs\": {:.3},",
        backend.measured_secs
    );
    let _ = writeln!(out, "      \"fps\": {:.3},", backend.fps);
    let _ = writeln!(
        out,
        "      \"frames_captured\": {},",
        backend.frames_captured
    );
    let _ = writeln!(out, "      \"fresh_frames\": {},", backend.fresh_frames);
    let _ = writeln!(out, "      \"dropped_frames\": {},", backend.dropped_frames);
    let _ = writeln!(
        out,
        "      \"capture_latency\": {},",
        dist_json(&backend.latency)
    );
    let _ = writeln!(
        out,
        "      \"frame_wait\": {},",
        dist_json(&backend.frame_wait)
    );
    let _ = writeln!(
        out,
        "      \"buffer_copy\": {},",
        dist_json(&backend.buffer_copy)
    );
    let _ = writeln!(
        out,
        "      \"cpu\": {},",
        percent_or_null_json(&backend.cpu_percent)
    );
    let _ = writeln!(
        out,
        "      \"memory\": {}",
        memory_json(&backend.memory)
    );
    out.push_str("    }");
    out
}

/// Serializes a report to pretty-printed JSON.
pub fn to_json(report: &BenchmarkReport) -> String {
    let mut out = String::new();
    out.push_str("{\n");
    let _ = writeln!(
        out,
        "  \"tool\": \"screenshot-benchmark\","
    );
    let _ = writeln!(
        out,
        "  \"version\": {},",
        json_string(&report.tool_version)
    );
    let _ = writeln!(
        out,
        "  \"generated_at_unix_ms\": {},",
        report.generated_at_unix_ms
    );
    let _ = writeln!(
        out,
        "  \"requested_duration_secs\": {:.3},",
        report.requested_duration_secs
    );
    let _ = writeln!(
        out,
        "  \"target_fps\": {},",
        report.target_fps
    );
    let _ = writeln!(
        out,
        "  \"environment\": {},",
        environment_json(&report.environment)
    );
    out.push_str("  \"backends\": [\n");
    for (index, backend) in report.backends.iter().enumerate() {
        let comma = if index + 1 == report.backends.len() {
            ""
        } else {
            ","
        };
        let _ = writeln!(out, "{}{comma}", backend_json(backend));
    }
    out.push_str("  ]\n}\n");
    out
}

/// Renders the human-readable benchmark table.
pub fn render_table(report: &BenchmarkReport) -> String {
    let mut out = String::new();
    let _ = writeln!(
        out,
        "Environment: {} | {} | {} logical CPUs",
        report.environment.os_version,
        report.environment.architecture,
        report.environment.logical_processors
    );
    let _ = writeln!(out, "Processor:   {}", report.environment.processor);
    if report.environment.gpus.is_empty() {
        let _ = writeln!(
            out,
            "GPU:         unavailable ({})",
            report.environment.gpu_error.as_deref().unwrap_or("unknown")
        );
    } else {
        let _ = writeln!(out, "GPU:         {}", report.environment.gpus.join("; "));
    }
    if report.environment.monitors.is_empty() {
        let _ = writeln!(
            out,
            "Displays:    unavailable ({})",
            report
                .environment
                .monitor_error
                .as_deref()
                .unwrap_or("unknown")
        );
    } else {
        let monitors: Vec<String> = report
            .environment
            .monitors
            .iter()
            .map(|monitor| {
                format!(
                    "{} {}x{} @ ({},{}) {:.0}%{}",
                    monitor.name,
                    monitor.width,
                    monitor.height,
                    monitor.origin_x,
                    monitor.origin_y,
                    f64::from(monitor.scale) * 100.0,
                    if monitor.is_primary { " primary" } else { "" }
                )
            })
            .collect();
        let _ = writeln!(out, "Displays:    {}", monitors.join("; "));
    }
    let _ = writeln!(
        out,
        "\nBenchmark: {} s per backend, target {} fps\n",
        report.requested_duration_secs, report.target_fps
    );

    let headers = [
        "Backend",
        "Status",
        "FPS",
        "p50 ms",
        "p95 ms",
        "p99 ms",
        "wait p95",
        "copy p95",
        "CPU %",
        "Mem avg/peak MiB",
        "Frames",
        "Fresh",
        "Dropped",
    ];
    let rows: Vec<[String; 13]> = report
        .backends
        .iter()
        .map(|backend| {
            let dash = || "-".to_string();
            [
                backend.backend.to_string(),
                backend.status.name().to_string(),
                if backend.is_completed() {
                    format!("{:.2}", backend.fps)
                } else {
                    dash()
                },
                if backend.latency.is_empty() {
                    dash()
                } else {
                    format!("{:.2}", backend.latency.median)
                },
                if backend.latency.is_empty() {
                    dash()
                } else {
                    format!("{:.2}", backend.latency.p95)
                },
                if backend.latency.is_empty() {
                    dash()
                } else {
                    format!("{:.2}", backend.latency.p99)
                },
                if backend.frame_wait.is_empty() {
                    dash()
                } else {
                    format!("{:.2}", backend.frame_wait.p95)
                },
                if backend.buffer_copy.is_empty() {
                    dash()
                } else {
                    format!("{:.2}", backend.buffer_copy.p95)
                },
                match &backend.cpu_percent {
                    Some(cpu) if !cpu.is_empty() => format!("{:.1}", cpu.avg),
                    _ => dash(),
                },
                match &backend.memory {
                    Some(memory) if memory.samples > 0 => {
                        format!("{:.1} / {:.1}", memory.avg_mib, memory.max_mib)
                    }
                    _ => dash(),
                },
                backend.frames_captured.to_string(),
                backend.fresh_frames.to_string(),
                backend.dropped_frames.to_string(),
            ]
        })
        .collect();

    let mut widths = headers.map(str::len);
    for row in &rows {
        for (index, cell) in row.iter().enumerate() {
            widths[index] = widths[index].max(cell.len());
        }
    }
    let render_row = |cells: &[String; 13]| -> String {
        let mut line = String::new();
        for (index, cell) in cells.iter().enumerate() {
            if index > 0 {
                line.push_str("  ");
            }
            let _ = write!(line, "{cell:<width$}", width = widths[index]);
        }
        line.trim_end().to_string()
    };
    let header_cells: [String; 13] = headers.map(str::to_string);
    let _ = writeln!(out, "{}", render_row(&header_cells));
    let separator: [String; 13] = widths.map(|width| "-".repeat(width));
    let _ = writeln!(out, "{}", render_row(&separator));
    for row in &rows {
        let _ = writeln!(out, "{}", render_row(row));
    }
    for backend in &report.backends {
        if let Some(error) = &backend.error {
            let _ = writeln!(out, "\n{}: {error}", backend.backend);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_feedback::DistributionSummary;

    fn dist(values: &[f64]) -> DistributionSummary {
        let count = values.len() as u64;
        let sum: f64 = values.iter().sum();
        let mut sorted = values.to_vec();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
        DistributionSummary {
            count,
            avg: sum / count as f64,
            median: sorted[sorted.len() / 2],
            p95: *sorted.last().unwrap(),
            p99: *sorted.last().unwrap(),
            min: sorted[0],
            max: *sorted.last().unwrap(),
        }
    }

    fn environment() -> EnvironmentInfo {
        EnvironmentInfo {
            os_version: "Windows 11 Pro test".to_string(),
            windows_build: Some("26300".to_string()),
            architecture: "x86_64".to_string(),
            processor: "Test CPU".to_string(),
            logical_processors: 8,
            gpus: vec!["Test GPU".to_string()],
            gpu_error: None,
            monitors: vec![crate::environment::MonitorSummary {
                name: r"\\.\DISPLAY1".to_string(),
                width: 1920,
                height: 1080,
                origin_x: 0,
                origin_y: 0,
                dpi_x: 96,
                dpi_y: 96,
                scale: 1.0,
                is_primary: true,
            }],
            monitor_error: None,
        }
    }

    fn backend(status: BenchmarkStatus) -> BackendBenchmark {
        BackendBenchmark {
            backend: "wgc",
            status,
            error: if status == BenchmarkStatus::Completed {
                None
            } else {
                Some("capture failed".to_string())
            },
            measured_secs: 5.0,
            frames_captured: 150,
            fresh_frames: 12,
            dropped_frames: 2,
            fps: 30.0,
            latency: Dist::from_ns(dist(&[1_000_000.0, 2_000_000.0, 3_000_000.0])),
            frame_wait: Dist::from_ns(dist(&[500_000.0, 750_000.0])),
            buffer_copy: Dist::from_ns(dist(&[250_000.0, 500_000.0])),
            cpu_percent: Some(Dist::from_percent(dist(&[2.0, 4.0]))),
            memory: Some(MemoryStats::from_bytes(dist(&[
                100.0 * 1024.0 * 1024.0,
                120.0 * 1024.0 * 1024.0,
            ]))),
        }
    }

    fn report() -> BenchmarkReport {
        BenchmarkReport {
            tool_version: "0.1.0".to_string(),
            generated_at_unix_ms: 1_700_000_000_000,
            requested_duration_secs: 5.0,
            target_fps: 30,
            environment: environment(),
            backends: vec![
                backend(BenchmarkStatus::Completed),
                BackendBenchmark {
                    backend: "dxgi",
                    ..backend(BenchmarkStatus::Unavailable)
                },
            ],
        }
    }

    #[test]
    fn nanoseconds_become_milliseconds() {
        let summary = dist(&[1_000_000.0, 3_000_000.0]);
        let converted = Dist::from_ns(summary);
        assert_eq!(converted.samples, 2);
        assert!((converted.avg - 2.0).abs() < 1e-9);
        assert!((converted.min - 1.0).abs() < 1e-9);
        assert!((converted.max - 3.0).abs() < 1e-9);
    }

    #[test]
    fn memory_bytes_become_mib() {
        let summary = dist(&[(2.0 * 1024.0 * 1024.0), (4.0 * 1024.0 * 1024.0)]);
        let memory = MemoryStats::from_bytes(summary);
        assert!((memory.avg_mib - 3.0).abs() < 1e-9);
        assert!((memory.max_mib - 4.0).abs() < 1e-9);
        assert_eq!(memory.samples, 2);
    }

    #[test]
    fn json_is_well_formed_and_contains_all_sections() {
        let json = to_json(&report());
        assert!(json.starts_with('{'));
        assert!(json.trim_end().ends_with('}'));
        assert_eq!(json.matches('{').count(), json.matches('}').count());
        assert_eq!(json.matches('[').count(), json.matches(']').count());
        assert!(json.contains("\"environment\""));
        assert!(json.contains("\"backends\""));
        assert!(json.contains("\"capture_latency\""));
        assert!(json.contains("\"p99_ms\""));
        assert!(json.contains("\"cpu\": { \"samples\": 2, \"avg_percent\""));
        assert!(!json.contains("cpu_percent\": { \"samples\": 2, \"avg_ms\""));
        assert!(json.contains("\"status\": \"unavailable\""));
        assert!(json.contains("\"os_version\": \"Windows 11 Pro test\""));
    }

    #[test]
    fn json_escapes_special_characters() {
        let mut report = report();
        report.environment.processor = "quote\" back\\slash\nline".to_string();
        let json = to_json(&report);
        assert!(json.contains("quote\\\" back\\\\slash\\nline"), "{json}");
        assert!(!json.contains("quote\" back"));
    }

    #[test]
    fn table_contains_every_backend_and_header() {
        let table = render_table(&report());
        assert!(table.contains("Backend"));
        assert!(table.contains("p99 ms"));
        assert!(table.contains("wgc"));
        assert!(table.contains("dxgi"));
        assert!(table.contains("capture failed"));
        assert!(table.contains("Test GPU"));
    }

    #[test]
    fn failed_backends_do_not_show_fabricated_statistics() {
        let mut report = report();
        report.backends = vec![BackendBenchmark {
            backend: "dxgi",
            ..backend(BenchmarkStatus::Unavailable)
        }];
        assert!(!report.any_completed());
        let table = render_table(&report);
        assert!(table.contains("unavailable"));
    }
}
