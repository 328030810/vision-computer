//! Implementations of the `screenshot-cli` commands.

use crate::args::{
    BenchmarkArgs, CapturePlan, CaptureTarget, ImageFormat, MonitorSelector,
};
use crate::encode;
use crate::json;
use crate::output::{format_bytes, format_scale, optional, truncate, Table};
use screenshot_benchmark::{
    collect_environment, render_table, run_backends, to_json, BenchmarkConfig, EnvironmentInfo,
};
use screenshot_core::{
    virtual_desktop_bounds, CaptureBackend, CaptureSource, Error, Frame, MonitorId, MonitorInfo,
    Rect, WindowCaptureMode, WindowCaptureOptions, WindowInfo,
};
use screenshot_windows::dpi::{dpi_awareness, ensure_per_monitor_v2};
use screenshot_windows::winerror::{has_interactive_token, is_network_logon};
use screenshot_windows::{enumerate_monitors, enumerate_windows, BackendKind, WindowsCapture};
use std::fmt::Write as _;
use std::path::Path;
use std::time::{Duration, Instant};

/// A command failure with an optional remediation hint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommandError {
    /// Human-readable failure description.
    pub message: String,
    /// Optional remediation hint.
    pub hint: Option<String>,
}

impl CommandError {
    /// Creates an error without a hint.
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            hint: None,
        }
    }

    /// Creates an error with a hint.
    pub fn with_hint(message: impl Into<String>, hint: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            hint: Some(hint.into()),
        }
    }
}

/// Whether the command completed successfully.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// Everything requested succeeded.
    Success,
    /// The command ran but reported an unhealthy result (doctor/benchmark).
    Unhealthy,
}

const TOKEN_HINT: &str = "Screen capture requires the console user's interactive logon token. \
Launch the CLI from the interactive desktop, or run it through a scheduled task with \
LogonType=Interactive. See docs/USER_GUIDE.md (Troubleshooting).";

fn capture_error(error: &Error) -> CommandError {
    let hint = match error {
        Error::PermissionDenied { .. } => Some(TOKEN_HINT.to_string()),
        Error::BackendUnavailable { .. } => Some(
            "Run `screenshot-cli doctor` to test every backend and see the native error. \
             An interactive logon token is required for all capture backends."
                .to_string(),
        ),
        Error::MonitorNotFound { .. } => Some(
            "Run `screenshot-cli monitors` to list current monitor ids, then retry."
                .to_string(),
        ),
        Error::WindowNotFound { .. } => Some(
            "The window may have closed, minimized, or become uncapturable. Run \
             `screenshot-cli windows` to list current windows."
                .to_string(),
        ),
        Error::WindowIdentityChanged { .. } => Some(
            "The native handle was recycled for a different window. Run \
             `screenshot-cli windows` and retry with a current window id."
                .to_string(),
        ),
        Error::WindowMinimized { .. } => {
            Some("Restore the window, then retry the capture.".to_string())
        }
        Error::DisplayTopologyChanged { .. } => {
            Some("The display layout changed during capture. Re-enumerate and retry.".to_string())
        }
        Error::NotSupported { .. } => Some(
            "This backend does not implement the requested operation. Window capture requires \
             WGC; use --backend wgc (or auto)."
                .to_string(),
        ),
        Error::DeviceLost { .. } => Some(
            "The capture device was lost. Retry; if it persists, run `screenshot-cli doctor`."
                .to_string(),
        ),
        _ => None,
    };
    CommandError {
        message: error.to_string(),
        hint,
    }
}

fn write_error(path: &Path, error: &std::io::Error) -> CommandError {
    CommandError::with_hint(
        format!("cannot write '{}': {error}", path.display()),
        "Check that the directory exists and that the process can write to it.",
    )
}

fn capture_source_name(source: CaptureSource) -> &'static str {
    match source {
        CaptureSource::MonitorOutput => "MonitorOutput",
        CaptureSource::DesktopRegion => "DesktopRegion",
        CaptureSource::WindowSurface => "WindowSurface",
        CaptureSource::VirtualDesktopComposite => "VirtualDesktopComposite",
        _ => "Unknown",
    }
}

fn capabilities_summary(caps: &screenshot_core::BackendCapabilities) -> String {
    let mut parts: Vec<String> = Vec::new();
    if caps.monitor_enumeration {
        parts.push("monitors".to_string());
    }
    if caps.screen_capture {
        parts.push("screen".to_string());
    }
    if caps.virtual_desktop_capture {
        parts.push("virtual-desktop".to_string());
    }
    let mut regions = Vec::new();
    if caps.region_capture_virtual_desktop {
        regions.push("desktop");
    }
    if caps.region_capture_monitor {
        regions.push("monitor");
    }
    if caps.region_capture_window_client {
        regions.push("client");
    }
    if !regions.is_empty() {
        parts.push(format!("region[{}]", regions.join(",")));
    }
    if caps.window_enumeration {
        parts.push("window-list".to_string());
    }
    let mut windows = Vec::new();
    if caps.window_capture_full {
        windows.push("full");
    }
    if caps.window_capture_client {
        windows.push("client");
    }
    if !windows.is_empty() {
        parts.push(format!("window[{}]", windows.join(",")));
    }
    if caps.window_capture_by_handle {
        parts.push("hwnd".to_string());
    }
    if caps.hdr_pixel_formats {
        parts.push("hdr".to_string());
    }
    if parts.is_empty() {
        "none".to_string()
    } else {
        parts.join(", ")
    }
}

fn capabilities_json(caps: &screenshot_core::BackendCapabilities) -> String {
    format!(
        "{{ \"monitor_enumeration\": {}, \"screen_capture\": {}, \
         \"virtual_desktop_capture\": {}, \"region_capture_virtual_desktop\": {}, \
         \"region_capture_monitor\": {}, \"region_capture_window_client\": {}, \
         \"window_enumeration\": {}, \"window_capture_full\": {}, \
         \"window_capture_client\": {}, \"window_capture_by_handle\": {}, \
         \"hdr_pixel_formats\": {} }}",
        json::boolean(caps.monitor_enumeration),
        json::boolean(caps.screen_capture),
        json::boolean(caps.virtual_desktop_capture),
        json::boolean(caps.region_capture_virtual_desktop),
        json::boolean(caps.region_capture_monitor),
        json::boolean(caps.region_capture_window_client),
        json::boolean(caps.window_enumeration),
        json::boolean(caps.window_capture_full),
        json::boolean(caps.window_capture_client),
        json::boolean(caps.window_capture_by_handle),
        json::boolean(caps.hdr_pixel_formats)
    )
}

struct BackendReport {
    kind: BackendKind,
    available: bool,
    error: Option<String>,
    capabilities: Option<screenshot_core::BackendCapabilities>,
}

fn initialize_backend(kind: BackendKind) -> BackendReport {
    match WindowsCapture::new(&[kind]) {
        Ok(mut capture) => {
            let capabilities = capture.capabilities();
            let _ = capture.shutdown();
            BackendReport {
                kind,
                available: true,
                error: None,
                capabilities: Some(capabilities),
            }
        }
        Err(error) => BackendReport {
            kind,
            available: false,
            error: Some(error.to_string()),
            capabilities: None,
        },
    }
}

fn environment_backends() -> Vec<BackendReport> {
    [BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi]
        .into_iter()
        .map(initialize_backend)
        .collect()
}

fn monitor_json(monitor: &MonitorInfo) -> String {
    format!(
        "{{ \"id\": {}, \"id_hex\": {}, \"name\": {}, \"width\": {}, \"height\": {}, \
         \"origin_x\": {}, \"origin_y\": {}, \"dpi_x\": {}, \"dpi_y\": {}, \
         \"scale\": {:.3}, \"primary\": {} }}",
        monitor.id.raw(),
        json::string(&format!("0x{:X}", monitor.id.raw())),
        json::string(&monitor.name),
        monitor.width,
        monitor.height,
        monitor.origin_x,
        monitor.origin_y,
        monitor.dpi_x,
        monitor.dpi_y,
        monitor.scale_x(),
        json::boolean(monitor.is_primary)
    )
}

fn environment_json(environment: &EnvironmentInfo) -> String {
    let mut out = String::new();
    out.push_str("{\n");
    let _ = writeln!(out, "  \"os_version\": {},", json::string(&environment.os_version));
    let _ = writeln!(
        out,
        "  \"windows_build\": {},",
        json::option(environment.windows_build.as_deref())
    );
    let _ = writeln!(
        out,
        "  \"architecture\": {},",
        json::string(&environment.architecture)
    );
    let _ = writeln!(out, "  \"processor\": {},", json::string(&environment.processor));
    let _ = writeln!(
        out,
        "  \"logical_processors\": {},",
        environment.logical_processors
    );
    let gpus: Vec<String> = environment.gpus.iter().map(|gpu| json::string(gpu)).collect();
    let _ = writeln!(out, "  \"gpus\": [{}],", gpus.join(", "));
    let _ = writeln!(out, "  \"gpu_error\": {},", json::option(environment.gpu_error.as_deref()));
    let monitors: Vec<String> = environment
        .monitors
        .iter()
        .map(|monitor| {
            format!(
                "{{ \"name\": {}, \"width\": {}, \"height\": {}, \"origin_x\": {}, \
                 \"origin_y\": {}, \"dpi_x\": {}, \"dpi_y\": {}, \"scale\": {:.3}, \
                 \"primary\": {} }}",
                json::string(&monitor.name),
                monitor.width,
                monitor.height,
                monitor.origin_x,
                monitor.origin_y,
                monitor.dpi_x,
                monitor.dpi_y,
                monitor.scale,
                json::boolean(monitor.is_primary)
            )
        })
        .collect();
    let _ = writeln!(out, "  \"monitors\": [{}],", monitors.join(", "));
    let _ = writeln!(
        out,
        "  \"monitor_error\": {}",
        json::option(environment.monitor_error.as_deref())
    );
    out.push('}');
    out
}

fn print_monitor_table(monitors: &[MonitorInfo]) {
    let mut table = Table::new(&["ID", "Name", "Primary", "Origin", "Size", "DPI", "Scale"]);
    for monitor in monitors {
        table.push(&[
            format!("0x{:X}", monitor.id.raw()),
            monitor.name.clone(),
            if monitor.is_primary { "yes" } else { "no" }.to_string(),
            format!("{},{}", monitor.origin_x, monitor.origin_y),
            format!("{}x{}", monitor.width, monitor.height),
            format!("{}x{}", monitor.dpi_x, monitor.dpi_y),
            format_scale(monitor.scale_x()),
        ]);
    }
    print!("{}", table.render());
}

/// Implements `screenshot-cli info`.
pub fn info(json_output: bool) -> Result<Outcome, CommandError> {
    let initial_awareness = dpi_awareness();
    let dpi_enforced = ensure_per_monitor_v2();
    let final_awareness = dpi_awareness();
    let environment = collect_environment();
    let interactive = has_interactive_token();
    let network = is_network_logon();
    let backends = environment_backends();
    let monitors = match enumerate_monitors() {
        Ok(monitors) => monitors,
        Err(error) => return Err(capture_error(&error)),
    };
    let bounds = virtual_desktop_bounds(&monitors);

    if json_output {
        let backend_json: Vec<String> = backends
            .iter()
            .map(|backend| {
                format!(
                    "{{ \"name\": {}, \"available\": {}, \"error\": {}, \"capabilities\": {} }}",
                    json::string(backend.kind.name()),
                    json::boolean(backend.available),
                    json::option(backend.error.as_deref()),
                    backend
                        .capabilities
                        .as_ref()
                        .map_or_else(|| "null".to_string(), capabilities_json)
                )
            })
            .collect();
        let monitors_json: Vec<String> = monitors.iter().map(monitor_json).collect();
        let bounds_json = bounds.map_or_else(
            || "null".to_string(),
            |bounds| {
                format!(
                    "{{ \"x\": {}, \"y\": {}, \"width\": {}, \"height\": {} }}",
                    bounds.x, bounds.y, bounds.width, bounds.height
                )
            },
        );
        println!(
            "{{\n  \"version\": {},\n  \"environment\": {},\n  \"interactive_token\": {},\n  \
             \"network_logon\": {},\n  \"dpi\": {{ \"initial\": {}, \"final\": {}, \
             \"enforced\": {}, \"error\": {} }},\n  \"monitors\": [{}],\n  \
             \"virtual_desktop\": {},\n  \"backends\": [{}]\n}}",
            json::string(env!("CARGO_PKG_VERSION")),
            environment_json(&environment),
            json::boolean(interactive),
            json::boolean(network),
            json::string(initial_awareness.name()),
            json::string(final_awareness.name()),
            json::boolean(dpi_enforced.is_ok()),
            json::option(dpi_enforced.as_ref().err().map(ToString::to_string).as_deref()),
            monitors_json.join(", "),
            bounds_json,
            backend_json.join(", ")
        );
        return Ok(Outcome::Success);
    }

    println!("Screenshot engine {}", env!("CARGO_PKG_VERSION"));
    println!("==========================");
    println!("OS:              {}", environment.os_version);
    println!("Architecture:    {}", environment.architecture);
    println!("Processor:       {}", environment.processor);
    println!("Logical CPUs:    {}", environment.logical_processors);
    if environment.gpus.is_empty() {
        println!(
            "GPU:             unavailable ({})",
            environment.gpu_error.as_deref().unwrap_or("unknown")
        );
    } else {
        println!("GPU:             {}", environment.gpus.join("; "));
    }
    println!(
        "Logon token:     {}{}",
        if interactive {
            "interactive"
        } else {
            "NOT interactive (capture will fail with access denied)"
        },
        if network { " [network logon token]" } else { "" }
    );
    println!(
        "DPI awareness:   {} (initial {}), {}",
        final_awareness,
        initial_awareness,
        if dpi_enforced.is_ok() {
            "per-monitor-v2 enforced"
        } else {
            "enforcement FAILED"
        }
    );
    if let Err(error) = &dpi_enforced {
        println!("DPI error:       {error}");
    }
    match bounds {
        Some(bounds) => println!(
            "Virtual desktop: {},{} {}x{} across {} monitor(s)",
            bounds.x,
            bounds.y,
            bounds.width,
            bounds.height,
            monitors.len()
        ),
        None => println!("Virtual desktop: unavailable"),
    }
    println!("\nMonitors:");
    print_monitor_table(&monitors);
    println!("\nBackends (initialization check; run `screenshot-cli doctor` for a capture test):");
    let mut table = Table::new(&["Backend", "Status", "Capabilities"]);
    for backend in &backends {
        table.push(&[
            backend.kind.name().to_string(),
            if backend.available {
                "available".to_string()
            } else {
                "unavailable".to_string()
            },
            backend.capabilities.as_ref().map_or_else(
                || optional(backend.error.as_deref()),
                capabilities_summary,
            ),
        ]);
    }
    print!("{}", table.render());
    for backend in &backends {
        if let Some(error) = &backend.error {
            println!("\n{}: {error}", backend.kind.name());
        }
    }
    if !interactive {
        println!("\nWarning: no interactive logon token. Screen capture requires one.");
        println!("{TOKEN_HINT}");
    }
    Ok(Outcome::Success)
}

/// Implements `screenshot-cli monitors`.
pub fn monitors(json_output: bool) -> Result<Outcome, CommandError> {
    let monitors = enumerate_monitors().map_err(|error| capture_error(&error))?;
    if json_output {
        let entries: Vec<String> = monitors.iter().map(monitor_json).collect();
        println!("{{ \"monitors\": [{}] }}", entries.join(", "));
        return Ok(Outcome::Success);
    }
    print_monitor_table(&monitors);
    Ok(Outcome::Success)
}

fn rect_json(rect: &Rect) -> String {
    format!(
        "{{ \"x\": {}, \"y\": {}, \"width\": {}, \"height\": {} }}",
        rect.x, rect.y, rect.width, rect.height
    )
}

fn window_json(window: &WindowInfo) -> String {
    let handle = match window.handle.raw() {
        0 => "null".to_string(),
        raw => json::string(&format!("0x{raw:X}")),
    };
    format!(
        "{{ \"id\": {}, \"handle\": {}, \"pid\": {}, \"process_creation_time\": {}, \
         \"class_name\": {}, \"title\": {}, \
         \"bounds\": {}, \"client_bounds\": {}, \"visible\": {}, \"minimized\": {}, \
         \"monitor_id\": {} }}",
        window.id.raw(),
        handle,
        window.process_id,
        window.process_creation_time,
        json::string(&window.class_name),
        json::string(&window.title),
        rect_json(&window.bounds),
        rect_json(&window.client_bounds),
        json::boolean(window.is_visible),
        json::boolean(window.is_minimized),
        window
            .monitor_id
            .map_or_else(|| "null".to_string(), |id| id.raw().to_string())
    )
}

/// Implements `screenshot-cli windows`.
pub fn windows(json_output: bool, visible_only: bool) -> Result<Outcome, CommandError> {
    let mut windows = enumerate_windows().map_err(|error| capture_error(&error))?;
    if visible_only {
        windows.retain(|window| window.is_visible);
    }
    if json_output {
        let entries: Vec<String> = windows.iter().map(window_json).collect();
        println!("{{ \"windows\": [{}] }}", entries.join(", "));
        return Ok(Outcome::Success);
    }
    let mut table = Table::new(&[
        "ID", "HWND", "PID", "Title", "Window", "Client", "Visible", "Min", "Monitor",
    ]);
    for window in &windows {
        table.push(&[
            window.id.raw().to_string(),
            format!("0x{:X}", window.handle.raw()),
            window.process_id.to_string(),
            truncate(&window.title, 56),
            monitor_bounds_text_from_rect(&window.bounds),
            monitor_bounds_text_from_rect(&window.client_bounds),
            if window.is_visible { "yes" } else { "no" }.to_string(),
            if window.is_minimized { "yes" } else { "no" }.to_string(),
            window.monitor_id.map_or_else(|| "-".to_string(), |id| id.to_string()),
        ]);
    }
    print!("{}", table.render());
    Ok(Outcome::Success)
}

fn monitor_bounds_text_from_rect(rect: &Rect) -> String {
    format!("{},{} {}x{}", rect.x, rect.y, rect.width, rect.height)
}

fn window_candidates_text(query: &str, candidates: &[WindowInfo]) -> String {
    let mut message = format!(
        "window query '{query}' matched {} windows; choose exactly one with --window <id>",
        candidates.len()
    );
    for window in candidates.iter().take(10) {
        let _ = write!(
            message,
            "\n  id {}  hwnd 0x{:X}  pid {}  \"{}\"",
            window.id.raw(),
            window.handle.raw(),
            window.process_id,
            truncate(&window.title, 60)
        );
    }
    if candidates.len() > 10 {
        let _ = write!(message, "\n  ... and {} more", candidates.len() - 10);
    }
    message
}

fn resolve_window(query: &str) -> Result<WindowInfo, CommandError> {
    let windows = enumerate_windows().map_err(|error| capture_error(&error))?;
    let candidates: Vec<WindowInfo> = if let Some(number) = crate::args::parse_u64_auto(query) {
        windows
            .into_iter()
            .filter(|window| {
                window.id.raw() == number
                    || window.handle.raw() == number
                    || u64::from(window.process_id) == number
            })
            .collect()
    } else {
        let needle = query.to_ascii_lowercase();
        windows
            .into_iter()
            .filter(|window| window.title.to_ascii_lowercase().contains(&needle))
            .collect()
    };
    match candidates.len() {
        0 => Err(CommandError::with_hint(
            format!("no window matches '{query}'"),
            "Run `screenshot-cli windows` to list window ids and titles. A numeric query \
             matches a window id, HWND, or PID; otherwise the title is matched as a substring.",
        )),
        1 => Ok(candidates.into_iter().next().expect("length is one")),
        _ => Err(CommandError::new(window_candidates_text(query, &candidates))),
    }
}

fn resolve_primary_monitor(
    capture: &mut WindowsCapture,
) -> Result<MonitorInfo, CommandError> {
    let monitors = capture
        .enumerate_monitors()
        .map_err(|error| capture_error(&error))?;
    monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .or_else(|| monitors.first())
        .cloned()
        .ok_or_else(|| CommandError::new("monitor enumeration returned no monitors"))
}

fn resolve_monitor_selector(
    capture: &mut WindowsCapture,
    selector: MonitorSelector,
) -> Result<MonitorId, CommandError> {
    match selector {
        MonitorSelector::Primary => Ok(resolve_primary_monitor(capture)?.id),
        MonitorSelector::Id(id) => Ok(MonitorId::new(id)),
        MonitorSelector::All => Err(CommandError::new(
            "a region cannot target 'all'; omit --monitor for a virtual-desktop region",
        )),
    }
}

fn capture_frame(
    capture: &mut WindowsCapture,
    target: &CaptureTarget,
) -> Result<(Frame, String), CommandError> {
    match target {
        CaptureTarget::PrimaryMonitor => {
            let monitor = resolve_primary_monitor(capture)?;
            let description = format!(
                "primary monitor {} ({}x{} at {},{})",
                monitor.name, monitor.width, monitor.height, monitor.origin_x, monitor.origin_y
            );
            let frame = capture
                .capture_screen(monitor.id)
                .map_err(|error| capture_error(&error))?;
            Ok((frame, description))
        }
        CaptureTarget::VirtualDesktop => {
            let frame = capture
                .capture_virtual_desktop()
                .map_err(|error| capture_error(&error))?;
            Ok((frame, "virtual desktop (composed from all monitors)".to_string()))
        }
        CaptureTarget::Monitor(id) => {
            let frame = capture
                .capture_screen(MonitorId::new(*id))
                .map_err(|error| capture_error(&error))?;
            Ok((frame, format!("monitor {}", MonitorId::new(*id))))
        }
        CaptureTarget::Window {
            query,
            mode,
            allow_desktop_fallback,
        } => {
            let window = resolve_window(query)?;
            let options = WindowCaptureOptions {
                mode: *mode,
                allow_desktop_fallback: *allow_desktop_fallback,
            };
            let description = format!(
                "window 0x{:X} id {} ({} mode, pid {}): {}",
                window.handle.raw(),
                window.id.raw(),
                match mode {
                    WindowCaptureMode::FullWindow => "full-window",
                    WindowCaptureMode::ClientArea => "client-area",
                },
                window.process_id,
                truncate(&window.title, 80)
            );
            let frame = capture
                .capture_window(window.id, options)
                .map_err(|error| capture_error(&error))?;
            Ok((frame, description))
        }
        CaptureTarget::WindowClientRegion { query, rect } => {
            let window = resolve_window(query)?;
            let region = Rect::window_client(window.id, rect.x, rect.y, rect.width, rect.height);
            let description = format!(
                "client-area region {},{} {}x{} of window 0x{:X} \"{}\"",
                rect.x,
                rect.y,
                rect.width,
                rect.height,
                window.handle.raw(),
                truncate(&window.title, 60)
            );
            let frame = capture
                .capture_region(region)
                .map_err(|error| capture_error(&error))?;
            Ok((frame, description))
        }
        CaptureTarget::MonitorRegion { monitor, rect } => {
            let monitor_id = resolve_monitor_selector(capture, *monitor)?;
            let region = Rect::monitor(monitor_id, rect.x, rect.y, rect.width, rect.height);
            let description = format!(
                "monitor {} region {},{} {}x{}",
                monitor_id, rect.x, rect.y, rect.width, rect.height
            );
            let frame = capture
                .capture_region(region)
                .map_err(|error| capture_error(&error))?;
            Ok((frame, description))
        }
        CaptureTarget::VirtualDesktopRegion(rect) => {
            let region =
                Rect::virtual_desktop(rect.x, rect.y, rect.width, rect.height);
            let description = format!(
                "virtual-desktop region {},{} {}x{}",
                rect.x, rect.y, rect.width, rect.height
            );
            let frame = capture
                .capture_region(region)
                .map_err(|error| capture_error(&error))?;
            Ok((frame, description))
        }
    }
}

/// Implements `screenshot-cli capture`.
pub fn capture(plan: CapturePlan) -> Result<Outcome, CommandError> {
    let mut capture = match plan.backend {
        Some(kind) => WindowsCapture::new(&[kind]),
        None => WindowsCapture::new_auto(),
    }
    .map_err(|error| capture_error(&error))?;
    let backend = capture.backend_kind().name();

    let started = Instant::now();
    let (frame, target_description) = capture_frame(&mut capture, &plan.target)?;
    let capture_elapsed = started.elapsed();

    let encode_started = Instant::now();
    let encoded = match plan.format {
        ImageFormat::Bmp => encode::encode_bmp(&frame),
        ImageFormat::Png => encode::encode_png(&frame),
    }
    .map_err(|error| {
        CommandError::new(format!(
            "failed to encode {} output: {error}",
            plan.format.name()
        ))
    })?;
    let encode_elapsed = encode_started.elapsed();
    std::fs::write(&plan.output, &encoded).map_err(|error| write_error(&plan.output, &error))?;

    if frame.capture_source() == CaptureSource::DesktopRegion
        && matches!(plan.target, CaptureTarget::Window { .. })
    {
        eprintln!(
            "warning: the backend used the explicitly allowed desktop-crop fallback; this \
             frame is a desktop region, not an independent window capture (capture_source=DesktopRegion)"
        );
    }

    if plan.json {
        println!(
            "{{\n  \"output\": {},\n  \"format\": {},\n  \"file_bytes\": {},\n  \
             \"capture_ms\": {:.3},\n  \"encode_ms\": {:.3},\n  \"backend\": {},\n  \
             \"target\": {},\n  \"frame\": {{ \"frame_id\": {}, \"width\": {}, \
             \"height\": {}, \"stride\": {}, \"pixel_format\": {}, \"timestamp_ns\": {}, \
             \"monitor_id\": {}, \"origin_x\": {}, \"origin_y\": {}, \"capture_source\": {} }}\n}}",
            json::string(&plan.output.display().to_string()),
            json::string(plan.format.name()),
            encoded.len(),
            capture_elapsed.as_secs_f64() * 1000.0,
            encode_elapsed.as_secs_f64() * 1000.0,
            json::string(backend),
            json::string(&target_description),
            frame.frame_id(),
            frame.width(),
            frame.height(),
            frame.stride(),
            json::string(&frame.pixel_format().to_string()),
            frame.timestamp_ns(),
            frame.monitor_id().raw(),
            frame.origin_x(),
            frame.origin_y(),
            json::string(capture_source_name(frame.capture_source()))
        );
    } else {
        println!(
            "Captured {}x{} {} (stride {}) from {} via {} in {:.2} ms",
            frame.width(),
            frame.height(),
            frame.pixel_format(),
            frame.stride(),
            target_description,
            backend,
            capture_elapsed.as_secs_f64() * 1000.0
        );
        println!(
            "Frame {} | origin ({},{}) | source {} | timestamp {} ns",
            frame.frame_id(),
            frame.origin_x(),
            frame.origin_y(),
            capture_source_name(frame.capture_source()),
            frame.timestamp_ns()
        );
        println!(
            "Encoded {} in {:.2} ms",
            plan.format.name().to_ascii_uppercase(),
            encode_elapsed.as_secs_f64() * 1000.0
        );
        println!(
            "Wrote {} ({} bytes) to {}",
            format_bytes(encoded.len() as u64),
            encoded.len(),
            plan.output.display()
        );
    }
    Ok(Outcome::Success)
}

fn selected_backends(name: &str) -> Vec<BackendKind> {
    match name {
        "wgc" => vec![BackendKind::Wgc],
        "dxgi" => vec![BackendKind::Dxgi],
        "gdi" => vec![BackendKind::Gdi],
        _ => vec![BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi],
    }
}

/// Implements `screenshot-cli benchmark`.
pub fn benchmark(args: &BenchmarkArgs) -> Result<Outcome, CommandError> {
    let config = BenchmarkConfig {
        duration: Duration::from_secs(args.duration_secs),
        target_fps: args.fps,
        frame_wait: Duration::from_millis(args.frame_wait_ms),
        ..Default::default()
    };
    let report = run_backends(&selected_backends(&args.backend), &config);
    print!("{}", render_table(&report));
    if let Some(path) = &args.json_path {
        let json = to_json(&report);
        if path == "-" {
            println!("{json}");
        } else {
            let path = Path::new(path);
            if let Some(parent) = path.parent() {
                if !parent.as_os_str().is_empty() && !parent.exists() {
                    return Err(CommandError::new(format!(
                        "cannot write JSON report: directory '{}' does not exist",
                        parent.display()
                    )));
                }
            }
            std::fs::write(path, json).map_err(|error| write_error(path, &error))?;
            eprintln!("\nJSON report written to {}", path.display());
        }
    }
    Ok(if report.any_completed() {
        Outcome::Success
    } else {
        Outcome::Unhealthy
    })
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CheckStatus {
    Ok,
    Warn,
    Fail,
}

impl CheckStatus {
    fn name(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::Warn => "warn",
            Self::Fail => "fail",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Ok => "OK",
            Self::Warn => "WARN",
            Self::Fail => "FAIL",
        }
    }
}

struct DoctorCheck {
    name: &'static str,
    status: CheckStatus,
    detail: String,
    hint: Option<String>,
}

impl DoctorCheck {
    fn new(name: &'static str, status: CheckStatus, detail: impl Into<String>) -> Self {
        Self {
            name,
            status,
            detail: detail.into(),
            hint: None,
        }
    }

    fn hint(mut self, hint: impl Into<String>) -> Self {
        self.hint = Some(hint.into());
        self
    }
}

fn backend_capture_check(kind: BackendKind) -> DoctorCheck {
    let name = match kind {
        BackendKind::Wgc => "Backend wgc",
        BackendKind::Dxgi => "Backend dxgi",
        BackendKind::Gdi => "Backend gdi",
    };
    let mut capture = match WindowsCapture::new(&[kind]) {
        Ok(capture) => capture,
        Err(error) => {
            return DoctorCheck::new(name, CheckStatus::Fail, error.to_string()).hint(TOKEN_HINT);
        }
    };
    let capabilities = capture.capabilities();
    let started = Instant::now();
    let monitor = match capture.enumerate_monitors() {
        Ok(monitors) => monitors
            .iter()
            .find(|monitor| monitor.is_primary)
            .or_else(|| monitors.first())
            .cloned(),
        Err(error) => {
            return DoctorCheck::new(name, CheckStatus::Fail, error.to_string()).hint(TOKEN_HINT);
        }
    };
    let Some(monitor) = monitor else {
        return DoctorCheck::new(name, CheckStatus::Fail, "no monitors were reported");
    };
    let result = capture.capture_screen(monitor.id);
    let elapsed = started.elapsed();
    let _ = capture.shutdown();
    match result {
        Ok(frame) => {
            let required = u64::from(frame.stride()) * u64::from(frame.height());
            if (frame.bytes().len() as u64) < required {
                return DoctorCheck::new(
                    name,
                    CheckStatus::Fail,
                    format!(
                        "captured buffer is {} bytes but layout requires {required}",
                        frame.bytes().len()
                    ),
                );
            }
            DoctorCheck::new(
                name,
                CheckStatus::Ok,
                format!(
                    "capture {}x{} {} in {:.2} ms; capabilities: {}",
                    frame.width(),
                    frame.height(),
                    frame.pixel_format(),
                    elapsed.as_secs_f64() * 1000.0,
                    capabilities_summary(&capabilities)
                ),
            )
        }
        Err(error) => {
            DoctorCheck::new(name, CheckStatus::Fail, error.to_string()).hint(match error {
                Error::PermissionDenied { .. } => TOKEN_HINT,
                _ => "This backend may be unavailable in the current session; WGC and GDI can \
                      still be used if they pass.",
            })
        }
    }
}

fn dpi_check() -> DoctorCheck {
    match ensure_per_monitor_v2() {
        Ok(()) => {
            let awareness = dpi_awareness();
            if awareness.is_per_monitor_v2() {
                DoctorCheck::new(
                    "DPI awareness",
                    CheckStatus::Ok,
                    format!("{awareness} (physical-pixel coordinates are guaranteed)"),
                )
            } else {
                DoctorCheck::new(
                    "DPI awareness",
                    CheckStatus::Warn,
                    format!("requested per-monitor-v2 but active context is {awareness}"),
                )
            }
        }
        Err(error) => DoctorCheck::new("DPI awareness", CheckStatus::Fail, error.to_string())
            .hint(
                "Declare PerMonitorV2 in the host manifest or call the capture API before \
                 creating any window. A process cannot upgrade its DPI awareness afterwards.",
            ),
    }
}

/// Implements `screenshot-cli doctor`.
pub fn doctor(json_output: bool) -> Result<Outcome, CommandError> {
    let mut checks = Vec::new();

    let environment = collect_environment();
    checks.push(DoctorCheck::new(
        "Operating system",
        if environment.os_version.starts_with("Windows") {
            CheckStatus::Ok
        } else {
            CheckStatus::Warn
        },
        format!(
            "{} ({}, {} logical CPUs)",
            environment.os_version, environment.architecture, environment.logical_processors
        ),
    ));
    if environment.gpus.is_empty() {
        checks.push(DoctorCheck::new(
            "GPU",
            CheckStatus::Warn,
            format!(
                "DXGI adapter enumeration failed: {}",
                environment.gpu_error.as_deref().unwrap_or("unknown")
            ),
        ));
    } else {
        checks.push(DoctorCheck::new(
            "GPU",
            CheckStatus::Ok,
            environment.gpus.join("; "),
        ));
    }

    let interactive = has_interactive_token();
    let network = is_network_logon();
    if interactive {
        checks.push(DoctorCheck::new(
            "Logon token",
            if network { CheckStatus::Warn } else { CheckStatus::Ok },
            if network {
                "interactive groups present, but the token also carries a network logon SID"
            } else {
                "interactive logon token present"
            },
        ));
    } else {
        checks.push(
            DoctorCheck::new(
                "Logon token",
                CheckStatus::Fail,
                format!(
                    "no interactive logon token (network logon: {})",
                    if network { "yes" } else { "no" }
                ),
            )
            .hint(TOKEN_HINT),
        );
    }

    checks.push(dpi_check());

    match enumerate_monitors() {
        Ok(monitors) => {
            let bounds = virtual_desktop_bounds(&monitors);
            let primary = monitors.iter().find(|monitor| monitor.is_primary);
            let detail = match bounds {
                Some(bounds) => format!(
                    "{} monitor(s), virtual desktop {},{} {}x{}{}",
                    monitors.len(),
                    bounds.x,
                    bounds.y,
                    bounds.width,
                    bounds.height,
                    primary.map_or_else(String::new, |monitor| format!(
                        "; primary {} at {} DPI ({} scale)",
                        monitor.name,
                        monitor.dpi_x,
                        format_scale(monitor.scale_x())
                    ))
                ),
                None => "monitor enumeration returned no monitors".to_string(),
            };
            checks.push(DoctorCheck::new(
                "Display topology",
                if monitors.is_empty() {
                    CheckStatus::Fail
                } else {
                    CheckStatus::Ok
                },
                detail,
            ));
        }
        Err(error) => {
            checks.push(
                DoctorCheck::new("Display topology", CheckStatus::Fail, error.to_string())
                    .hint(TOKEN_HINT),
            );
        }
    }

    let mut backend_checks: Vec<DoctorCheck> = [BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi]
        .into_iter()
        .map(backend_capture_check)
        .collect();
    // A backend that is unavailable while another backend works is a warning,
    // not a failure: the engine's automatic selection can still capture. If
    // every backend fails, the failures stay failures.
    if backend_checks
        .iter()
        .any(|check| check.status == CheckStatus::Ok)
    {
        for check in &mut backend_checks {
            if check.status == CheckStatus::Fail {
                check.status = CheckStatus::Warn;
                if check.hint.is_none() {
                    check.hint = Some(
                        "Another backend passed, so the engine can still capture. This backend \
                         is unavailable in the current session."
                            .to_string(),
                    );
                }
            }
        }
    }
    checks.extend(backend_checks);

    let failures = checks
        .iter()
        .filter(|check| check.status == CheckStatus::Fail)
        .count();
    let warnings = checks
        .iter()
        .filter(|check| check.status == CheckStatus::Warn)
        .count();
    let healthy = failures == 0;

    if json_output {
        let entries: Vec<String> = checks
            .iter()
            .map(|check| {
                format!(
                    "{{ \"name\": {}, \"status\": {}, \"detail\": {}, \"hint\": {} }}",
                    json::string(check.name),
                    json::string(check.status.name()),
                    json::string(&check.detail),
                    json::option(check.hint.as_deref())
                )
            })
            .collect();
        println!(
            "{{\n  \"healthy\": {},\n  \"failures\": {},\n  \"warnings\": {},\n  \
             \"interactive_token\": {},\n  \"checks\": [{}]\n}}",
            json::boolean(healthy),
            failures,
            warnings,
            json::boolean(interactive),
            entries.join(", ")
        );
    } else {
        println!("screenshot-cli doctor");
        println!("====================");
        for check in &checks {
            println!(
                "[{:<4}] {:<18} {}",
                check.status.label(),
                check.name,
                check.detail
            );
            if let Some(hint) = &check.hint {
                println!("       hint: {hint}");
            }
        }
        println!();
        if healthy {
            println!(
                "Result: healthy ({} warning(s))",
                warnings
            );
        } else {
            println!(
                "Result: {} failure(s), {} warning(s). Fix the FAIL items above.",
                failures, warnings
            );
        }
    }

    Ok(if healthy {
        Outcome::Success
    } else {
        Outcome::Unhealthy
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capability_summary_lists_only_real_support() {
        let caps = screenshot_core::BackendCapabilities {
            monitor_enumeration: true,
            screen_capture: true,
            region_capture_virtual_desktop: true,
            window_capture_full: true,
            ..screenshot_core::BackendCapabilities::none()
        };
        let summary = capabilities_summary(&caps);
        assert!(summary.contains("monitors"));
        assert!(summary.contains("screen"));
        assert!(summary.contains("region[desktop]"));
        assert!(summary.contains("window[full]"));
        assert!(!summary.contains("client"));
        assert!(!summary.contains("hdr"));
    }

    #[test]
    fn capability_json_is_consistent_with_the_struct() {
        let caps = screenshot_core::BackendCapabilities {
            window_capture_client: true,
            ..screenshot_core::BackendCapabilities::none()
        };
        let json = capabilities_json(&caps);
        assert!(json.contains("\"window_capture_client\": true"));
        assert!(json.contains("\"window_capture_full\": false"));
    }

    #[test]
    fn window_candidate_text_lists_ids_and_titles() {
        let candidates = vec![
            WindowInfo {
                id: screenshot_core::WindowId::new(0x1234),
                handle: screenshot_core::WindowHandle::new(0x1234),
                process_id: 100,
                process_creation_time: 1_000,
                class_name: "FirstClass".to_string(),
                title: "First".to_string(),
                bounds: Rect::virtual_desktop(0, 0, 10, 10),
                client_bounds: Rect::virtual_desktop(0, 0, 10, 10),
                is_visible: true,
                is_minimized: false,
                monitor_id: None,
            },
            WindowInfo {
                id: screenshot_core::WindowId::new(0x5678),
                handle: screenshot_core::WindowHandle::new(0x5678),
                process_id: 200,
                process_creation_time: 2_000,
                class_name: "SecondClass".to_string(),
                title: "Second".to_string(),
                bounds: Rect::virtual_desktop(0, 0, 10, 10),
                client_bounds: Rect::virtual_desktop(0, 0, 10, 10),
                is_visible: true,
                is_minimized: false,
                monitor_id: None,
            },
        ];
        let text = window_candidates_text("query", &candidates);
        assert!(text.contains("matched 2 windows"));
        assert!(text.contains("0x1234"));
        assert!(text.contains("First"));
        assert!(text.contains("Second"));
    }

    #[test]
    fn capture_source_names_are_stable_identifiers() {
        assert_eq!(
            capture_source_name(CaptureSource::MonitorOutput),
            "MonitorOutput"
        );
        assert_eq!(
            capture_source_name(CaptureSource::DesktopRegion),
            "DesktopRegion"
        );
    }

    #[test]
    fn backend_selection_maps_names() {
        assert_eq!(selected_backends("wgc"), vec![BackendKind::Wgc]);
        assert_eq!(selected_backends("dxgi"), vec![BackendKind::Dxgi]);
        assert_eq!(selected_backends("gdi"), vec![BackendKind::Gdi]);
        assert_eq!(selected_backends("all").len(), 3);
    }

    #[test]
    fn error_hints_cover_common_failures() {
        let permission = capture_error(&Error::permission_denied("capture", "denied"));
        assert!(permission.hint.as_deref().unwrap().contains("interactive"));
        let unsupported = capture_error(&Error::not_supported("dxgi", "window capture"));
        assert!(unsupported.hint.as_deref().unwrap().contains("WGC"));
        let monitor = capture_error(&Error::monitor_not_found("gone"));
        assert!(monitor.hint.as_deref().unwrap().contains("monitors"));
        let window = capture_error(&Error::window_not_found("gone"));
        assert!(window.hint.as_deref().unwrap().contains("windows"));
    }
}
