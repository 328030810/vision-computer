//! Command-line benchmark for the Windows screenshot backends.
//!
//! Measures WGC, DXGI Desktop Duplication, and GDI with a real persistent
//! capture session and writes both a JSON report and a human-readable table.

use screenshot_benchmark::{
    render_table, run_backends, to_json, BenchmarkConfig,
};
use screenshot_windows::BackendKind;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

const USAGE: &str = "\
screenshot-benchmark — measure the real Windows screenshot backends

USAGE:
    screenshot-benchmark [OPTIONS]

OPTIONS:
    --duration <SECONDS>    Measurement time per backend (default: 5)
    --backend <NAME>        all | wgc | dxgi | gdi (default: all)
    --fps <N>               Target capture rate (default: 30)
    --frame-wait-ms <N>     Wait for a new compositor frame per capture (default: 5)
    --json <PATH>           Write the JSON report to PATH; '-' means stdout
                            (default: benchmark-results.json)
    --no-table              Do not print the human-readable table
    -h, --help              Print this help
    -V, --version           Print the version

NOTES:
    Real capture requires an interactive logon token. A backend that cannot
    initialize or capture is reported as unavailable/failed with its error;
    no statistics are invented.
";

struct Options {
    duration_secs: u64,
    backend: String,
    fps: u32,
    frame_wait_ms: u64,
    json: PathBuf,
    table: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            duration_secs: 5,
            backend: "all".to_string(),
            fps: 30,
            frame_wait_ms: 5,
            json: PathBuf::from("benchmark-results.json"),
            table: true,
        }
    }
}

fn usage_error(message: &str) -> ExitCode {
    eprintln!("error: {message}\n\n{USAGE}");
    ExitCode::from(2)
}

fn value_of<'a>(
    args: &'a [String],
    index: &mut usize,
    flag: &str,
) -> Result<&'a str, ExitCode> {
    *index += 1;
    args.get(*index)
        .map(String::as_str)
        .ok_or_else(|| usage_error(&format!("{flag} requires a value")))
}

fn parse_options(args: &[String]) -> Result<Option<Options>, ExitCode> {
    let mut options = Options::default();
    let mut index = 0;
    while index < args.len() {
        let arg = args[index].as_str();
        match arg {
            "-h" | "--help" => {
                print!("{USAGE}");
                return Ok(None);
            }
            "-V" | "--version" => {
                println!("screenshot-benchmark {}", env!("CARGO_PKG_VERSION"));
                return Ok(None);
            }
            "--duration" => {
                let value = value_of(args, &mut index, "--duration")?;
                options.duration_secs = value.parse().map_err(|_| {
                    usage_error(&format!("invalid --duration value: {value}"))
                })?;
                if options.duration_secs == 0 || options.duration_secs > 3600 {
                    return Err(usage_error("--duration must be between 1 and 3600 seconds"));
                }
            }
            "--backend" => {
                let value = value_of(args, &mut index, "--backend")?;
                match value {
                    "all" | "wgc" | "dxgi" | "gdi" => options.backend = value.to_string(),
                    other => {
                        return Err(usage_error(&format!(
                            "invalid --backend value '{other}'; expected all, wgc, dxgi, or gdi"
                        )));
                    }
                }
            }
            "--fps" => {
                let value = value_of(args, &mut index, "--fps")?;
                options.fps = value
                    .parse()
                    .map_err(|_| usage_error(&format!("invalid --fps value: {value}")))?;
                if options.fps == 0 || options.fps > 1000 {
                    return Err(usage_error("--fps must be between 1 and 1000"));
                }
            }
            "--frame-wait-ms" => {
                let value = value_of(args, &mut index, "--frame-wait-ms")?;
                options.frame_wait_ms = value
                    .parse()
                    .map_err(|_| usage_error(&format!("invalid --frame-wait-ms value: {value}")))?;
                if options.frame_wait_ms > 60_000 {
                    return Err(usage_error("--frame-wait-ms must be at most 60000"));
                }
            }
            "--json" => {
                let value = value_of(args, &mut index, "--json")?;
                options.json = PathBuf::from(value);
            }
            "--no-table" => options.table = false,
            other => {
                return Err(usage_error(&format!("unknown argument: {other}")));
            }
        }
        index += 1;
    }
    Ok(Some(options))
}

fn selected_backends(name: &str) -> Vec<BackendKind> {
    match name {
        "wgc" => vec![BackendKind::Wgc],
        "dxgi" => vec![BackendKind::Dxgi],
        "gdi" => vec![BackendKind::Gdi],
        _ => vec![BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi],
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let options = match parse_options(&args) {
        Ok(Some(options)) => options,
        Ok(None) => return ExitCode::SUCCESS,
        Err(code) => return code,
    };

    let config = BenchmarkConfig {
        duration: Duration::from_secs(options.duration_secs),
        target_fps: options.fps,
        frame_wait: Duration::from_millis(options.frame_wait_ms),
        ..Default::default()
    };
    eprintln!(
        "Benchmarking {} for {} s per backend...",
        options.backend, options.duration_secs
    );
    let report = run_backends(&selected_backends(&options.backend), &config);
    if options.table {
        print!("{}", render_table(&report));
    }

    let json = to_json(&report);
    if options.json.as_os_str() == "-" {
        println!("{json}");
    } else {
        if let Some(parent) = options.json.parent() {
            if !parent.as_os_str().is_empty() && !parent.exists() {
                eprintln!(
                    "error: cannot write JSON report: directory '{}' does not exist",
                    parent.display()
                );
                return ExitCode::from(1);
            }
        }
        if let Err(error) = std::fs::write(&options.json, &json) {
            eprintln!(
                "error: cannot write JSON report to '{}': {error}",
                options.json.display()
            );
            return ExitCode::from(1);
        }
        if options.table {
            eprintln!("\nJSON report written to {}", options.json.display());
        } else {
            println!("{}", options.json.display());
        }
    }

    if report.any_completed() {
        ExitCode::SUCCESS
    } else {
        eprintln!("error: no backend completed the benchmark");
        ExitCode::from(1)
    }
}
