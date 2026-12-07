//! Command-line parsing for `screenshot-cli`.
//!
//! Parsing is deliberately dependency-free. Every command validates its own
//! flags and produces a clear usage error instead of guessing.

use screenshot_core::WindowCaptureMode;
use screenshot_windows::BackendKind;
use std::path::PathBuf;

pub const USAGE: &str = "\
screenshot-cli — Windows screenshot engine command-line interface

USAGE:
    screenshot-cli <COMMAND> [OPTIONS]

COMMANDS:
    info        Show environment, monitors, DPI, backends, and capabilities
    monitors    List monitors with bounds, DPI, and scale
    windows     List top-level windows (id, PID, title, geometry)
    capture     Capture a screenshot to a BMP or PNG file
    benchmark   Measure fps, latency percentiles, CPU, and memory
    doctor      Diagnose the environment and test every backend
    help        Print this help

GLOBAL:
    -h, --help       Print help (command-specific help is also supported)
    -V, --version    Print the version

Run `screenshot-cli <COMMAND> --help` for command-specific options.
";

pub const CAPTURE_HELP: &str = "\
screenshot-cli capture — capture a screenshot to a file

USAGE:
    screenshot-cli capture [OPTIONS]

TARGET (choose at most one of --monitor / --window; --region refines):
    (none)                  Primary monitor (default)
    --monitor primary       Primary monitor
    --monitor all           Virtual desktop (all monitors composed)
    --monitor <ID>          One monitor by decimal or 0x-hex id
    --window <QUERY>        One window: id, HWND, PID, or title substring.
                            Multiple matches are an error; candidates are listed.
    --region <x,y,w,h>      Desktop region (physical pixels), monitor-local
                            region with --monitor, or client-area-relative
                            region with --window.
    --window-mode <MODE>    full | client (default: full)
    --allow-desktop-fallback  Allow WGC to crop the desktop when native window
                            capture is unavailable (provenance is reported)

OUTPUT:
    --output <PATH>         Output file (default: capture.<format>)
    --format <FORMAT>       bmp | png (default: inferred from the output
                            extension, otherwise png)
    --backend <NAME>        auto | wgc | dxgi | gdi (default: auto = wgc, dxgi, gdi)
    --json                  Print capture metadata as JSON to stdout

EXAMPLES:
    screenshot-cli capture
    screenshot-cli capture --monitor primary --output screen.png
    screenshot-cli capture --monitor 0x1234 --region 0,0,800,600 --format bmp
    screenshot-cli capture --window Notepad --output notepad.png
    screenshot-cli capture --window Notepad --region 10,10,400,300 --output part.png
";

pub const BENCHMARK_HELP: &str = "\
screenshot-cli benchmark — measure the capture backends

USAGE:
    screenshot-cli benchmark [OPTIONS]

OPTIONS:
    --duration <SECONDS>    Measurement time per backend (default: 5)
    --backend <NAME>        all | wgc | dxgi | gdi (default: all)
    --fps <N>               Target capture rate (default: 30)
    --frame-wait-ms <N>     Wait for a new compositor frame (default: 5)
    --json <PATH|->         Also write the JSON report; '-' prints it to stdout
";

pub const INFO_HELP: &str = "\
screenshot-cli info — environment, monitors, DPI, backends, capabilities

USAGE:
    screenshot-cli info [--json]
";

pub const MONITORS_HELP: &str = "\
screenshot-cli monitors — list monitors

USAGE:
    screenshot-cli monitors [--json]
";

pub const WINDOWS_HELP: &str = "\
screenshot-cli windows — list top-level windows

USAGE:
    screenshot-cli windows [--json] [--visible]
";

pub const DOCTOR_HELP: &str = "\
screenshot-cli doctor — diagnose the environment and test every backend

USAGE:
    screenshot-cli doctor [--json]

Checks the OS, logon token type, DPI awareness, monitor enumeration, and runs
one real capture on WGC, DXGI, and GDI. Exits 0 when no check fails.
";

/// Which command to run.
#[derive(Debug, Clone, PartialEq)]
pub enum Command {
    /// Environment and backend information.
    Info { json: bool },
    /// Monitor list.
    Monitors { json: bool },
    /// Top-level window list.
    Windows { json: bool, visible_only: bool },
    /// Capture to a file.
    Capture(CaptureArgs),
    /// Backend benchmark.
    Benchmark(BenchmarkArgs),
    /// Environment diagnostics.
    Doctor { json: bool },
}

/// Parsed command line.
#[derive(Debug, Clone, PartialEq)]
pub struct Cli {
    /// The selected command.
    pub command: Command,
}

/// Result of parsing.
#[derive(Debug, Clone, PartialEq)]
pub enum ParseOutcome {
    /// Run this command.
    Run(Cli),
    /// Print help text and exit successfully.
    Help(&'static str),
    /// Print the version and exit successfully.
    Version,
}

/// A rectangle specified on the command line.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RectSpec {
    /// Left/top-relative x in physical pixels.
    pub x: i32,
    /// Top-relative y in physical pixels.
    pub y: i32,
    /// Width in physical pixels.
    pub width: u32,
    /// Height in physical pixels.
    pub height: u32,
}

impl RectSpec {
    /// Parses `x,y,width,height`.
    pub fn parse(text: &str) -> Result<Self, String> {
        let parts: Vec<&str> = text.split(',').map(str::trim).collect();
        if parts.len() != 4 {
            return Err(format!(
                "invalid region '{text}'; expected x,y,width,height (for example 0,0,800,600)"
            ));
        }
        let x = parts[0]
            .parse::<i32>()
            .map_err(|_| format!("invalid region x '{}': expected an integer", parts[0]))?;
        let y = parts[1]
            .parse::<i32>()
            .map_err(|_| format!("invalid region y '{}': expected an integer", parts[1]))?;
        let width = parts[2]
            .parse::<u32>()
            .map_err(|_| format!("invalid region width '{}': expected a positive integer", parts[2]))?;
        let height = parts[3]
            .parse::<u32>()
            .map_err(|_| format!("invalid region height '{}': expected a positive integer", parts[3]))?;
        if width == 0 || height == 0 {
            return Err("region width and height must be greater than zero".to_string());
        }
        Ok(Self {
            x,
            y,
            width,
            height,
        })
    }
}

/// Monitor selector from `--monitor`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MonitorSelector {
    /// The primary monitor.
    Primary,
    /// The composed virtual desktop.
    All,
    /// A specific monitor id.
    Id(u64),
}

impl MonitorSelector {
    /// Parses `primary`, `all`, a decimal id, or a `0x`-prefixed id.
    pub fn parse(text: &str) -> Result<Self, String> {
        match text {
            "primary" => Ok(Self::Primary),
            "all" => Ok(Self::All),
            other => parse_u64_auto(other)
                .map(Self::Id)
                .ok_or_else(|| {
                    format!(
                        "invalid monitor '{other}'; expected primary, all, a decimal id, or a 0x-hex id"
                    )
                }),
        }
    }
}

/// Parses a decimal or `0x`-prefixed hexadecimal unsigned integer.
pub fn parse_u64_auto(text: &str) -> Option<u64> {
    let text = text.trim();
    if let Some(hex) = text
        .strip_prefix("0x")
        .or_else(|| text.strip_prefix("0X"))
    {
        u64::from_str_radix(hex, 16).ok()
    } else {
        text.parse::<u64>().ok()
    }
}

/// Output image format.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ImageFormat {
    /// 32-bit uncompressed Windows bitmap.
    Bmp,
    /// 8-bit RGBA PNG.
    Png,
}

impl ImageFormat {
    /// Parses `bmp` or `png` (ASCII case-insensitive).
    pub fn parse(text: &str) -> Result<Self, String> {
        match text.to_ascii_lowercase().as_str() {
            "bmp" => Ok(Self::Bmp),
            "png" => Ok(Self::Png),
            other => Err(format!("invalid format '{other}'; expected bmp or png")),
        }
    }

    /// Returns the lowercase name.
    pub const fn name(self) -> &'static str {
        match self {
            Self::Bmp => "bmp",
            Self::Png => "png",
        }
    }

    /// Returns the file extension without a dot.
    pub const fn extension(self) -> &'static str {
        self.name()
    }
}

/// How a capture target was selected.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CaptureTarget {
    /// The primary monitor.
    PrimaryMonitor,
    /// The composed virtual desktop.
    VirtualDesktop,
    /// One monitor by id.
    Monitor(u64),
    /// One window.
    Window {
        /// Window id, HWND, PID, or title substring.
        query: String,
        /// Full window or client area.
        mode: WindowCaptureMode,
        /// Whether a desktop crop may be substituted.
        allow_desktop_fallback: bool,
    },
    /// A client-area-relative region inside one window.
    WindowClientRegion {
        /// Window id, HWND, PID, or title substring.
        query: String,
        /// Region relative to the client-area origin.
        rect: RectSpec,
    },
    /// A monitor-local region.
    MonitorRegion {
        /// Monitor selector (never `all`).
        monitor: MonitorSelector,
        /// Region relative to the monitor origin.
        rect: RectSpec,
    },
    /// A virtual-desktop region.
    VirtualDesktopRegion(RectSpec),
}

/// Parsed `capture` arguments before output resolution.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CaptureArgs {
    /// Output path, when explicitly given.
    pub output: Option<PathBuf>,
    /// Explicit format.
    pub format: Option<ImageFormat>,
    /// Monitor selector.
    pub monitor: Option<MonitorSelector>,
    /// Window query.
    pub window: Option<String>,
    /// Region.
    pub region: Option<RectSpec>,
    /// Window capture mode.
    pub window_mode: WindowCaptureMode,
    /// Whether desktop fallback is allowed for window capture.
    pub allow_desktop_fallback: bool,
    /// Backend selection; `None` means automatic.
    pub backend: Option<BackendKind>,
    /// Print metadata JSON.
    pub json: bool,
}

/// A fully resolved capture plan.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CapturePlan {
    /// Target to capture.
    pub target: CaptureTarget,
    /// Output path including the resolved extension.
    pub output: PathBuf,
    /// Output encoding.
    pub format: ImageFormat,
    /// Backend selection.
    pub backend: Option<BackendKind>,
    /// Print metadata JSON.
    pub json: bool,
}

impl CaptureArgs {
    /// Validates flag combinations and resolves the output path and format.
    pub fn plan(&self) -> Result<CapturePlan, String> {
        if self.monitor.is_some() && self.window.is_some() {
            return Err("--monitor and --window cannot be used together".to_string());
        }
        let target = match (&self.window, &self.monitor, self.region) {
            (Some(query), None, Some(rect)) => {
                if query.trim().is_empty() {
                    return Err("--window requires a non-empty id, PID, or title".to_string());
                }
                CaptureTarget::WindowClientRegion {
                    query: query.clone(),
                    rect,
                }
            }
            (Some(query), None, None) => {
                if query.trim().is_empty() {
                    return Err("--window requires a non-empty id, PID, or title".to_string());
                }
                CaptureTarget::Window {
                    query: query.clone(),
                    mode: self.window_mode,
                    allow_desktop_fallback: self.allow_desktop_fallback,
                }
            }
            (None, Some(MonitorSelector::All), Some(_)) => {
                return Err(
                    "--region cannot be combined with --monitor all; use --region without \
                     --monitor for a virtual-desktop region"
                        .to_string(),
                );
            }
            (None, Some(selector), Some(rect)) => CaptureTarget::MonitorRegion {
                monitor: *selector,
                rect,
            },
            (None, Some(MonitorSelector::Primary), None) => CaptureTarget::PrimaryMonitor,
            (None, Some(MonitorSelector::All), None) => CaptureTarget::VirtualDesktop,
            (None, Some(MonitorSelector::Id(id)), None) => CaptureTarget::Monitor(*id),
            (None, None, Some(rect)) => CaptureTarget::VirtualDesktopRegion(rect),
            (None, None, None) => CaptureTarget::PrimaryMonitor,
            (Some(_), Some(_), _) => {
                return Err("--monitor and --window cannot be used together".to_string());
            }
        };

        if self.allow_desktop_fallback && !matches!(target, CaptureTarget::Window { .. }) {
            return Err(
                "--allow-desktop-fallback is only valid with --window (without --region)"
                    .to_string(),
            );
        }

        let (format, output) = resolve_output(self.output.as_deref(), self.format)?;
        Ok(CapturePlan {
            target,
            output,
            format,
            backend: self.backend,
            json: self.json,
        })
    }
}

fn resolve_output(
    output: Option<&std::path::Path>,
    format: Option<ImageFormat>,
) -> Result<(ImageFormat, PathBuf), String> {
    match output {
        None => {
            let format = format.unwrap_or(ImageFormat::Png);
            Ok((format, PathBuf::from(format!("capture.{}", format.extension()))))
        }
        Some(path) => {
            let extension = path
                .extension()
                .and_then(|extension| extension.to_str())
                .map(str::to_ascii_lowercase);
            let inferred = extension.as_deref().and_then(|extension| {
                match extension {
                    "bmp" => Some(ImageFormat::Bmp),
                    "png" => Some(ImageFormat::Png),
                    _ => None,
                }
            });
            match (format, inferred) {
                (Some(format), Some(inferred)) if format != inferred => Err(format!(
                    "--format {} conflicts with the output extension .{}",
                    format.name(),
                    inferred.name()
                )),
                (Some(format), _) => {
                    let mut output = path.to_path_buf();
                    if extension.is_none() {
                        output.set_extension(format.extension());
                    }
                    Ok((format, output))
                }
                (None, Some(inferred)) => Ok((inferred, path.to_path_buf())),
                (None, None) => {
                    let mut output = path.to_path_buf();
                    output.set_extension(ImageFormat::Png.extension());
                    Ok((ImageFormat::Png, output))
                }
            }
        }
    }
}

/// Parsed `benchmark` arguments.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BenchmarkArgs {
    /// Duration per backend in seconds.
    pub duration_secs: u64,
    /// Backend selection (`all`, `wgc`, `dxgi`, `gdi`).
    pub backend: String,
    /// Target capture rate.
    pub fps: u32,
    /// Compositor frame wait in milliseconds.
    pub frame_wait_ms: u64,
    /// Optional JSON output path; `-` means stdout.
    pub json_path: Option<String>,
}

impl Default for BenchmarkArgs {
    fn default() -> Self {
        Self {
            duration_secs: 5,
            backend: "all".to_string(),
            fps: 30,
            frame_wait_ms: 5,
            json_path: None,
        }
    }
}

struct Cursor<'a> {
    args: &'a [String],
    index: usize,
}

impl<'a> Cursor<'a> {
    fn new(args: &'a [String]) -> Self {
        Self { args, index: 0 }
    }

    fn next(&mut self) -> Option<&'a str> {
        let value = self.args.get(self.index)?;
        self.index += 1;
        Some(value.as_str())
    }

    fn value(&mut self, flag: &str) -> Result<&'a str, String> {
        self.next()
            .ok_or_else(|| format!("{flag} requires a value"))
    }
}

fn parse_backend(value: &str) -> Result<Option<BackendKind>, String> {
    match value.to_ascii_lowercase().as_str() {
        "auto" => Ok(None),
        "wgc" => Ok(Some(BackendKind::Wgc)),
        "dxgi" => Ok(Some(BackendKind::Dxgi)),
        "gdi" => Ok(Some(BackendKind::Gdi)),
        other => Err(format!(
            "invalid backend '{other}'; expected auto, wgc, dxgi, or gdi"
        )),
    }
}

fn parse_window_mode(value: &str) -> Result<WindowCaptureMode, String> {
    match value.to_ascii_lowercase().as_str() {
        "full" | "fullwindow" => Ok(WindowCaptureMode::FullWindow),
        "client" | "clientarea" => Ok(WindowCaptureMode::ClientArea),
        other => Err(format!(
            "invalid window mode '{other}'; expected full or client"
        )),
    }
}

fn parse_capture(args: &[String]) -> Result<ParseOutcome, String> {
    let mut cursor = Cursor::new(args);
    let mut capture = CaptureArgs {
        output: None,
        format: None,
        monitor: None,
        window: None,
        region: None,
        window_mode: WindowCaptureMode::FullWindow,
        allow_desktop_fallback: false,
        backend: None,
        json: false,
    };
    while let Some(arg) = cursor.next() {
        match arg {
            "-h" | "--help" => return Ok(ParseOutcome::Help(CAPTURE_HELP)),
            "--output" => capture.output = Some(PathBuf::from(cursor.value("--output")?)),
            "--format" => capture.format = Some(ImageFormat::parse(cursor.value("--format")?)?),
            "--monitor" => {
                capture.monitor = Some(MonitorSelector::parse(cursor.value("--monitor")?)?)
            }
            "--window" => capture.window = Some(cursor.value("--window")?.to_string()),
            "--region" => capture.region = Some(RectSpec::parse(cursor.value("--region")?)?),
            "--window-mode" => {
                capture.window_mode = parse_window_mode(cursor.value("--window-mode")?)?
            }
            "--allow-desktop-fallback" => capture.allow_desktop_fallback = true,
            "--backend" => capture.backend = parse_backend(cursor.value("--backend")?)?,
            "--json" => capture.json = true,
            other => return Err(format!("unknown capture argument: {other}")),
        }
    }
    // Validate combinations early so `capture --help`-style mistakes are
    // reported before any backend is initialized.
    capture.plan()?;
    Ok(ParseOutcome::Run(Cli {
        command: Command::Capture(capture),
    }))
}

fn parse_benchmark(args: &[String]) -> Result<ParseOutcome, String> {
    let mut cursor = Cursor::new(args);
    let mut benchmark = BenchmarkArgs::default();
    while let Some(arg) = cursor.next() {
        match arg {
            "-h" | "--help" => return Ok(ParseOutcome::Help(BENCHMARK_HELP)),
            "--duration" => {
                let value = cursor.value("--duration")?;
                benchmark.duration_secs = value
                    .parse()
                    .map_err(|_| format!("invalid --duration value: {value}"))?;
                if benchmark.duration_secs == 0 || benchmark.duration_secs > 3600 {
                    return Err("--duration must be between 1 and 3600 seconds".to_string());
                }
            }
            "--backend" => {
                let value = cursor.value("--backend")?;
                match value.to_ascii_lowercase().as_str() {
                    "all" | "wgc" | "dxgi" | "gdi" => {
                        benchmark.backend = value.to_ascii_lowercase()
                    }
                    other => {
                        return Err(format!(
                            "invalid benchmark backend '{other}'; expected all, wgc, dxgi, or gdi"
                        ));
                    }
                }
            }
            "--fps" => {
                let value = cursor.value("--fps")?;
                benchmark.fps = value
                    .parse()
                    .map_err(|_| format!("invalid --fps value: {value}"))?;
                if benchmark.fps == 0 || benchmark.fps > 1000 {
                    return Err("--fps must be between 1 and 1000".to_string());
                }
            }
            "--frame-wait-ms" => {
                let value = cursor.value("--frame-wait-ms")?;
                benchmark.frame_wait_ms = value
                    .parse()
                    .map_err(|_| format!("invalid --frame-wait-ms value: {value}"))?;
                if benchmark.frame_wait_ms > 60_000 {
                    return Err("--frame-wait-ms must be at most 60000".to_string());
                }
            }
            "--json" => benchmark.json_path = Some(cursor.value("--json")?.to_string()),
            other => return Err(format!("unknown benchmark argument: {other}")),
        }
    }
    Ok(ParseOutcome::Run(Cli {
        command: Command::Benchmark(benchmark),
    }))
}

/// Parses flags shared by the simple commands.
///
/// Returns `None` when help was requested.
fn parse_simple_flags(args: &[String]) -> Result<Option<(bool, bool)>, String> {
    let mut json = false;
    let mut visible_only = false;
    for arg in args {
        match arg.as_str() {
            "-h" | "--help" => return Ok(None),
            "--json" => json = true,
            "--visible" => visible_only = true,
            other => return Err(format!("unknown argument: {other}")),
        }
    }
    Ok(Some((json, visible_only)))
}

/// Parses the process arguments (without the program name).
pub fn parse(args: &[String]) -> Result<ParseOutcome, String> {
    let Some(command) = args.first() else {
        return Ok(ParseOutcome::Help(USAGE));
    };
    match command.as_str() {
        "-h" | "--help" | "help" => Ok(ParseOutcome::Help(USAGE)),
        "-V" | "--version" | "version" => Ok(ParseOutcome::Version),
        "info" => match parse_simple_flags(&args[1..])? {
            None => Ok(ParseOutcome::Help(INFO_HELP)),
            Some((json, _)) => Ok(ParseOutcome::Run(Cli {
                command: Command::Info { json },
            })),
        },
        "monitors" => match parse_simple_flags(&args[1..])? {
            None => Ok(ParseOutcome::Help(MONITORS_HELP)),
            Some((json, _)) => Ok(ParseOutcome::Run(Cli {
                command: Command::Monitors { json },
            })),
        },
        "windows" => match parse_simple_flags(&args[1..])? {
            None => Ok(ParseOutcome::Help(WINDOWS_HELP)),
            Some((json, visible_only)) => Ok(ParseOutcome::Run(Cli {
                command: Command::Windows { json, visible_only },
            })),
        },
        "capture" => parse_capture(&args[1..]),
        "benchmark" => parse_benchmark(&args[1..]),
        "doctor" => match parse_simple_flags(&args[1..])? {
            None => Ok(ParseOutcome::Help(DOCTOR_HELP)),
            Some((json, _)) => Ok(ParseOutcome::Run(Cli {
                command: Command::Doctor { json },
            })),
        },
        other => Err(format!(
            "unknown command '{other}'; expected info, monitors, windows, capture, benchmark, or doctor"
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    fn run(values: &[&str]) -> Cli {
        match parse(&args(values)).expect("parse succeeds") {
            ParseOutcome::Run(cli) => cli,
            other => panic!("expected Run, got {other:?}"),
        }
    }

    #[test]
    fn no_arguments_print_help() {
        assert_eq!(parse(&[]).unwrap(), ParseOutcome::Help(USAGE));
    }

    #[test]
    fn version_is_recognized() {
        assert_eq!(parse(&args(&["--version"])).unwrap(), ParseOutcome::Version);
        assert_eq!(parse(&args(&["version"])).unwrap(), ParseOutcome::Version);
    }

    #[test]
    fn simple_commands_accept_json() {
        assert_eq!(
            run(&["info", "--json"]).command,
            Command::Info { json: true }
        );
        assert_eq!(
            run(&["monitors", "--json"]).command,
            Command::Monitors { json: true }
        );
        assert_eq!(
            run(&["windows", "--visible", "--json"]).command,
            Command::Windows {
                json: true,
                visible_only: true
            }
        );
        assert_eq!(
            run(&["doctor"]).command,
            Command::Doctor { json: false }
        );
    }

    #[test]
    fn capture_defaults_to_primary_monitor_png() {
        let plan = match run(&["capture"]).command {
            Command::Capture(capture) => capture.plan().unwrap(),
            other => panic!("expected capture, got {other:?}"),
        };
        assert_eq!(plan.target, CaptureTarget::PrimaryMonitor);
        assert_eq!(plan.format, ImageFormat::Png);
        assert_eq!(plan.output, PathBuf::from("capture.png"));
    }

    #[test]
    fn capture_resolves_output_formats() {
        let plan = |values: &[&str]| match run(values).command {
            Command::Capture(capture) => capture.plan().unwrap(),
            other => panic!("expected capture, got {other:?}"),
        };
        let bmp = plan(&["capture", "--format", "bmp"]);
        assert_eq!(bmp.format, ImageFormat::Bmp);
        assert_eq!(bmp.output, PathBuf::from("capture.bmp"));

        let inferred = plan(&["capture", "--output", "shot.PNG"]);
        assert_eq!(inferred.format, ImageFormat::Png);
        assert_eq!(inferred.output, PathBuf::from("shot.PNG"));

        let appended = plan(&["capture", "--output", "shot"]);
        assert_eq!(appended.format, ImageFormat::Png);
        assert_eq!(appended.output, PathBuf::from("shot.png"));

        let explicit = plan(&["capture", "--output", "shot", "--format", "bmp"]);
        assert_eq!(explicit.output, PathBuf::from("shot.bmp"));
    }

    #[test]
    fn capture_rejects_conflicting_format_and_extension() {
        let values = args(&["capture", "--output", "shot.png", "--format", "bmp"]);
        assert!(parse(&values).is_err());
    }

    #[test]
    fn capture_targets_are_mutually_exclusive() {
        let values = args(&[
            "capture",
            "--monitor",
            "primary",
            "--window",
            "Notepad",
        ]);
        assert!(parse(&values).is_err());
    }

    #[test]
    fn region_targets_use_the_named_coordinate_space() {
        let plan = |values: &[&str]| match run(values).command {
            Command::Capture(capture) => capture.plan().unwrap(),
            other => panic!("expected capture, got {other:?}"),
        };
        assert_eq!(
            plan(&["capture", "--region", "-10,-20,800,600"]).target,
            CaptureTarget::VirtualDesktopRegion(RectSpec {
                x: -10,
                y: -20,
                width: 800,
                height: 600
            })
        );
        assert_eq!(
            plan(&["capture", "--monitor", "0x1234", "--region", "0,0,10,10"]).target,
            CaptureTarget::MonitorRegion {
                monitor: MonitorSelector::Id(0x1234),
                rect: RectSpec {
                    x: 0,
                    y: 0,
                    width: 10,
                    height: 10
                }
            }
        );
        assert_eq!(
            plan(&["capture", "--window", "Notepad", "--region", "5,6,7,8"]).target,
            CaptureTarget::WindowClientRegion {
                query: "Notepad".to_string(),
                rect: RectSpec {
                    x: 5,
                    y: 6,
                    width: 7,
                    height: 8
                }
            }
        );
    }

    #[test]
    fn region_parser_rejects_bad_input() {
        assert!(RectSpec::parse("1,2,3").is_err());
        assert!(RectSpec::parse("1,2,0,4").is_err());
        assert!(RectSpec::parse("a,2,3,4").is_err());
        assert!(RectSpec::parse(" 1, 2, 3, 4 ").is_ok());
    }

    #[test]
    fn backend_and_window_mode_parse() {
        let cli = run(&[
            "capture",
            "--backend",
            "gdi",
            "--window",
            "Notepad",
            "--window-mode",
            "client",
        ]);
        match cli.command {
            Command::Capture(capture) => {
                assert_eq!(capture.backend, Some(BackendKind::Gdi));
                assert_eq!(capture.window_mode, WindowCaptureMode::ClientArea);
            }
            other => panic!("expected capture, got {other:?}"),
        }
        assert!(parse(&args(&["capture", "--backend", "vulkan"])).is_err());
        assert!(parse(&args(&["capture", "--window", "x", "--window-mode", "weird"])).is_err());
    }

    #[test]
    fn monitor_selector_parses_all_forms() {
        assert_eq!(MonitorSelector::parse("primary").unwrap(), MonitorSelector::Primary);
        assert_eq!(MonitorSelector::parse("all").unwrap(), MonitorSelector::All);
        assert_eq!(MonitorSelector::parse("42").unwrap(), MonitorSelector::Id(42));
        assert_eq!(MonitorSelector::parse("0x2A").unwrap(), MonitorSelector::Id(42));
        assert!(MonitorSelector::parse("left").is_err());
    }

    #[test]
    fn benchmark_options_parse() {
        let cli = run(&[
            "benchmark",
            "--duration",
            "10",
            "--backend",
            "WGC",
            "--fps",
            "60",
            "--frame-wait-ms",
            "2",
            "--json",
            "out.json",
        ]);
        match cli.command {
            Command::Benchmark(benchmark) => {
                assert_eq!(benchmark.duration_secs, 10);
                assert_eq!(benchmark.backend, "wgc");
                assert_eq!(benchmark.fps, 60);
                assert_eq!(benchmark.frame_wait_ms, 2);
                assert_eq!(benchmark.json_path.as_deref(), Some("out.json"));
            }
            other => panic!("expected benchmark, got {other:?}"),
        }
        assert!(parse(&args(&["benchmark", "--duration", "0"])).is_err());
        assert!(parse(&args(&["benchmark", "--fps", "0"])).is_err());
        assert!(parse(&args(&["benchmark", "--backend", "vulkan"])).is_err());
    }

    #[test]
    fn unknown_flags_and_commands_are_errors() {
        assert!(parse(&args(&["nope"])).is_err());
        assert!(parse(&args(&["info", "--wat"])).is_err());
        assert!(parse(&args(&["capture", "--wat"])).is_err());
    }

    #[test]
    fn command_help_is_command_specific() {
        assert_eq!(
            parse(&args(&["capture", "--help"])).unwrap(),
            ParseOutcome::Help(CAPTURE_HELP)
        );
        assert_eq!(
            parse(&args(&["benchmark", "--help"])).unwrap(),
            ParseOutcome::Help(BENCHMARK_HELP)
        );
        assert_eq!(
            parse(&args(&["doctor", "--help"])).unwrap(),
            ParseOutcome::Help(DOCTOR_HELP)
        );
    }

    #[test]
    fn desktop_fallback_requires_a_window_target() {
        assert!(parse(&args(&["capture", "--allow-desktop-fallback"])).is_err());
        assert!(parse(&args(&[
            "capture",
            "--window",
            "Notepad",
            "--allow-desktop-fallback"
        ]))
        .is_ok());
    }
}
