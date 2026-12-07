//! Phase 3 real-desktop tests: multi-monitor, DPI, and coordinates.
//!
//! These tests require an interactive desktop session (the console user's
//! interactive logon token) and are `#[ignore]` so that a normal
//! `cargo test -p screenshot-windows` never substitutes a non-interactive
//! environment. Run them explicitly:
//!
//! ```text
//! cargo test -p screenshot-windows --test phase3_desktop -- --ignored --nocapture --test-threads=1
//! ```
//!
//! Samples and logs are written to `results/phase3/`.

use screenshot_core::{
    virtual_desktop_bounds, CaptureBackend, CaptureSource, Error, Frame, MonitorId, PixelFormat,
    Rect,
};
use screenshot_windows::dpi::{
    dpi_awareness, ensure_per_monitor_v2, logical_rect_to_physical, logical_to_physical,
    physical_rect_to_logical, physical_to_logical, scale_factor, DpiAwareness, STANDARD_SCALES,
};
use screenshot_windows::{
    display::hmonitor_from_monitor_id, DxgiBackend, GdiBackend, WgcBackend,
};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::process::Command;
use std::sync::mpsc::channel;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{
    COLORREF, ERROR_CLASS_ALREADY_EXISTS, GetLastError, HINSTANCE, HWND, LPARAM, LRESULT, RECT,
    WPARAM,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, CreateSolidBrush, DeleteObject, EndPaint, FillRect, HBRUSH, HDC,
    HGDIOBJ, PAINTSTRUCT, UpdateWindow,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::GetDpiForWindow;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DispatchMessageW, GetClientRect, GetMessageW, GetSystemMetrics,
    GetWindowRect, LoadCursorW, MoveWindow, PostMessageW, PostQuitMessage, RegisterClassW,
    ShowWindow, TranslateMessage, CS_HREDRAW, CS_VREDRAW, IDC_ARROW, MSG, SM_CMONITORS,
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SW_SHOW,
    WM_CLOSE, WM_DESTROY, WM_PAINT, WINDOW_EX_STYLE, WNDCLASSW, WS_OVERLAPPEDWINDOW, WS_VISIBLE,
};

const TITLE_PREFIX: &str = "Phase3 Screenshot Test";
const BG_GREEN: (u8, u8, u8) = (24, 180, 96);
const MARKER_RED: (u8, u8, u8) = (220, 32, 32);

// ------------------------------------------------------------------ reporting

fn results_dir() -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("results")
        .join("phase3");
    fs::create_dir_all(&dir).expect("create results/phase3");
    dir
}

fn note(message: &str) {
    println!("[phase3] {message}");
}

fn append_notes(line: &str) {
    let path = results_dir().join("real_test_notes.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

fn prepare() {
    ensure_per_monitor_v2().expect("Per-Monitor-V2 DPI awareness");
    assert_eq!(
        dpi_awareness(),
        DpiAwareness::PerMonitorAwareV2,
        "the test process must run Per-Monitor-V2 aware"
    );
}

struct Stats {
    min: u8,
    max: u8,
    mean: f64,
    nonzero_fraction: f64,
    distinct: usize,
}

fn stats(frame: &Frame) -> Stats {
    let mut min = 255u8;
    let mut max = 0u8;
    let mut sum = 0u64;
    let mut nonzero = 0u64;
    let mut total = 0u64;
    let mut seen = [false; 256];
    for y in 0..frame.height() {
        let row = frame.row(y).expect("valid row");
        for &byte in row {
            min = min.min(byte);
            max = max.max(byte);
            sum += u64::from(byte);
            if byte != 0 {
                nonzero += 1;
            }
            seen[byte as usize] = true;
            total += 1;
        }
    }
    Stats {
        min,
        max,
        mean: if total == 0 {
            0.0
        } else {
            sum as f64 / total as f64
        },
        nonzero_fraction: if total == 0 {
            0.0
        } else {
            nonzero as f64 / total as f64
        },
        distinct: seen.iter().filter(|seen| **seen).count(),
    }
}

fn pixel(frame: &Frame, x: u32, y: u32) -> [u8; 4] {
    let row = frame.row(y).expect("row exists");
    let start = x as usize * 4;
    [
        row[start],
        row[start + 1],
        row[start + 2],
        row[start + 3],
    ]
}

fn assert_color_near(
    frame: &Frame,
    x: u32,
    y: u32,
    expected: (u8, u8, u8),
    tolerance: u8,
    label: &str,
) {
    let actual = pixel(frame, x, y);
    let close = |a: u8, b: u8| a.abs_diff(b) <= tolerance;
    assert!(
        close(actual[0], expected.2)
            && close(actual[1], expected.1)
            && close(actual[2], expected.0),
        "{label}: pixel at ({x},{y}) is BGRA {:?}, expected RGB {expected:?} within {tolerance}",
        actual
    );
}

fn save_bmp(tag: &str, frame: &Frame) -> PathBuf {
    let path = results_dir().join(format!("{tag}.bmp"));
    let row_bytes = frame.width() as usize * 4;
    let data_size = row_bytes * frame.height() as usize;
    let file_size = 54 + data_size;
    let mut out = Vec::with_capacity(file_size);
    out.extend_from_slice(b"BM");
    out.extend_from_slice(&(file_size as u32).to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&54u32.to_le_bytes());
    out.extend_from_slice(&40u32.to_le_bytes());
    out.extend_from_slice(&(frame.width() as i32).to_le_bytes());
    out.extend_from_slice(&(frame.height() as i32).to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes());
    out.extend_from_slice(&32u16.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&(data_size as u32).to_le_bytes());
    out.extend_from_slice(&2835i32.to_le_bytes());
    out.extend_from_slice(&2835i32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    for y in (0..frame.height()).rev() {
        out.extend_from_slice(frame.row(y).expect("valid row"));
    }
    fs::write(&path, out).expect("write BMP");
    path
}

fn save_frame(tag: &str, frame: &Frame, extra: &str) -> PathBuf {
    let bmp = save_bmp(tag, frame);
    let stats = stats(frame);
    let metadata = format!(
        "tag: {tag}\n\
         width: {}\nheight: {}\nstride: {}\nformat: {}\n\
         origin: ({},{})\nmonitor: {}\ncapture_source: {:?}\n\
         frame_id: {}\ntimestamp_ns: {}\n\
         stats: min={} max={} mean={:.2} nonzero={:.3} distinct={}\n{extra}\n",
        frame.width(),
        frame.height(),
        frame.stride(),
        frame.pixel_format(),
        frame.origin_x(),
        frame.origin_y(),
        frame.monitor_id(),
        frame.capture_source(),
        frame.frame_id(),
        frame.timestamp_ns(),
        stats.min,
        stats.max,
        stats.mean,
        stats.nonzero_fraction,
        stats.distinct,
    );
    fs::write(results_dir().join(format!("{tag}.txt")), metadata).expect("write metadata");
    bmp
}

fn assert_frame_layout(frame: &Frame, label: &str) {
    assert!(frame.width() > 0, "{label}: empty width");
    assert!(frame.height() > 0, "{label}: empty height");
    assert_eq!(frame.pixel_format(), PixelFormat::Bgra8, "{label}: format");
    assert!(
        frame.stride() >= frame.width() * 4,
        "{label}: stride {} < width*4 {}",
        frame.stride(),
        frame.width() * 4
    );
    let required = frame.stride() as usize * frame.height() as usize;
    assert!(
        frame.bytes().len() >= required,
        "{label}: buffer {} < required {required}",
        frame.bytes().len()
    );
}

fn assert_real_content(frame: &Frame, label: &str) {
    assert_frame_layout(frame, label);
    let stats = stats(frame);
    assert!(
        stats.distinct > 8,
        "{label}: frame looks blank (distinct byte values {})",
        stats.distinct
    );
    note(&format!(
        "{label}: {}x{} stride {} origin ({},{}) distinct {} mean {:.2}",
        frame.width(),
        frame.height(),
        frame.stride(),
        frame.origin_x(),
        frame.origin_y(),
        stats.distinct,
        stats.mean
    ));
}

// ------------------------------------------------------------------ test window

struct TestWindow {
    hwnd: isize,
    join: Option<JoinHandle<()>>,
}

impl TestWindow {
    fn new(title: &str, x: i32, y: i32, width: i32, height: i32) -> Self {
        let title = title.to_string();
        let thread_title = title.clone();
        let (sender, receiver) = channel::<Result<isize, String>>();
        let join = thread::spawn(move || unsafe {
            let class_name = "ScreenshotPhase3Window\0";
            let wide_class: Vec<u16> = class_name.encode_utf16().collect();
            let wide_title: Vec<u16> = thread_title
                .encode_utf16()
                .chain(std::iter::once(0))
                .collect();
            let module = match GetModuleHandleW(None) {
                Ok(module) => module,
                Err(error) => {
                    let _ = sender.send(Err(format!("GetModuleHandleW: {error}")));
                    return;
                }
            };
            let instance = HINSTANCE(module.0);
            let class = WNDCLASSW {
                style: CS_HREDRAW | CS_VREDRAW,
                lpfnWndProc: Some(test_wndproc),
                cbClsExtra: 0,
                cbWndExtra: 0,
                hInstance: instance,
                hIcon: Default::default(),
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                hbrBackground: HBRUSH::default(),
                lpszMenuName: PCWSTR::null(),
                lpszClassName: PCWSTR(wide_class.as_ptr()),
            };
            let atom = RegisterClassW(&class);
            if atom == 0 {
                let error = GetLastError();
                if error != ERROR_CLASS_ALREADY_EXISTS {
                    let _ = sender.send(Err(format!(
                        "RegisterClassW failed (GetLastError={})",
                        error.0
                    )));
                    return;
                }
            }
            let hwnd = match CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(wide_class.as_ptr()),
                PCWSTR(wide_title.as_ptr()),
                WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                x,
                y,
                width,
                height,
                None,
                None,
                Some(instance),
                None,
            ) {
                Ok(hwnd) => hwnd,
                Err(error) => {
                    let _ = sender.send(Err(format!("CreateWindowExW: {error}")));
                    return;
                }
            };
            let _ = ShowWindow(hwnd, SW_SHOW);
            let _ = UpdateWindow(hwnd);
            let _ = sender.send(Ok(hwnd.0 as usize as isize));

            let mut message = MSG::default();
            while GetMessageW(&mut message, None, 0, 0).0 > 0 {
                let _ = TranslateMessage(&message);
                let _ = DispatchMessageW(&message);
            }
        });
        let hwnd = receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("window thread did not start")
            .expect("window creation failed");
        Self {
            hwnd,
            join: Some(join),
        }
    }

    fn native(&self) -> HWND {
        HWND(self.hwnd as usize as *mut core::ffi::c_void)
    }

    fn handle(&self) -> screenshot_core::WindowHandle {
        screenshot_windows::handle_from_hwnd(self.hwnd)
    }

    fn client_size(&self) -> (u32, u32) {
        unsafe {
            let mut rect = RECT::default();
            GetClientRect(self.native(), &mut rect).expect("GetClientRect");
            (
                (rect.right - rect.left).max(0) as u32,
                (rect.bottom - rect.top).max(0) as u32,
            )
        }
    }

    fn client_origin(&self) -> (i32, i32) {
        unsafe {
            let mut point = windows::Win32::Foundation::POINT { x: 0, y: 0 };
            assert!(ClientToScreen(self.native(), &mut point).as_bool());
            (point.x, point.y)
        }
    }

    fn window_rect(&self) -> (i32, i32, u32, u32) {
        unsafe {
            let mut rect = RECT::default();
            GetWindowRect(self.native(), &mut rect).expect("GetWindowRect");
            (
                rect.left,
                rect.top,
                (rect.right - rect.left).max(0) as u32,
                (rect.bottom - rect.top).max(0) as u32,
            )
        }
    }

    fn dpi(&self) -> u32 {
        unsafe { GetDpiForWindow(self.native()) }
    }

    fn move_to(&self, x: i32, y: i32, width: i32, height: i32) {
        unsafe {
            MoveWindow(self.native(), x, y, width, height, true).expect("MoveWindow");
        }
        thread::sleep(Duration::from_millis(300));
    }

    fn close(&mut self) {
        if let Some(join) = self.join.take() {
            unsafe {
                let _ = PostMessageW(Some(self.native()), WM_CLOSE, WPARAM(0), LPARAM(0));
            }
            let _ = join.join();
            thread::sleep(Duration::from_millis(100));
        }
    }
}

impl Drop for TestWindow {
    fn drop(&mut self) {
        self.close();
    }
}

unsafe extern "system" fn test_wndproc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match message {
        WM_PAINT => {
            let mut paint = PAINTSTRUCT::default();
            let hdc = BeginPaint(hwnd, &mut paint);
            paint_client(hdc);
            let _ = EndPaint(hwnd, &paint);
            LRESULT(0)
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            LRESULT(0)
        }
        _ => DefWindowProcW(hwnd, message, wparam, lparam),
    }
}

fn colorref(rgb: (u8, u8, u8)) -> COLORREF {
    let (r, g, b) = rgb;
    COLORREF(u32::from(r) | (u32::from(g) << 8) | (u32::from(b) << 16))
}

unsafe fn fill(hdc: HDC, rect: RECT, rgb: (u8, u8, u8)) {
    let brush = CreateSolidBrush(colorref(rgb));
    FillRect(hdc, &rect, brush);
    let _ = DeleteObject(HGDIOBJ(brush.0));
}

unsafe fn paint_client(hdc: HDC) {
    let full = RECT {
        left: 0,
        top: 0,
        right: 16_384,
        bottom: 16_384,
    };
    fill(hdc, full, BG_GREEN);
    // Marker square at client-local (10,10)-(130,90).
    let marker = RECT {
        left: 10,
        top: 10,
        right: 130,
        bottom: 90,
    };
    fill(hdc, marker, MARKER_RED);
}

fn unique_title(suffix: &str) -> String {
    format!("{TITLE_PREFIX} {suffix} {}", std::process::id())
}

fn window_inside_monitor(
    title: &str,
    monitor: &screenshot_core::MonitorInfo,
    local_x: i32,
    local_y: i32,
    width: i32,
    height: i32,
) -> TestWindow {
    prepare();
    TestWindow::new(
        title,
        monitor.origin_x + local_x,
        monitor.origin_y + local_y,
        width,
        height,
    )
}

// ------------------------------------------------------------------ display probe

#[derive(Debug)]
struct ProbeMonitor {
    name: String,
    x: i32,
    y: i32,
    width: i32,
    height: i32,
    mode_width: u32,
    mode_height: u32,
}

struct ProbeResult {
    output: String,
    actual: String,
    monitors: Vec<ProbeMonitor>,
    sm_monitors: i32,
    virtual_screen: (i32, i32, i32, i32),
}

fn run_dpi_probe(mode: &str) -> ProbeResult {
    let exe = env!("CARGO_BIN_EXE_dpi_probe");
    let output = Command::new(exe)
        .arg(mode)
        .output()
        .expect("run dpi_probe");
    assert!(
        output.status.success(),
        "dpi_probe {mode} failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let text = String::from_utf8_lossy(&output.stdout).to_string();
    let mut actual = String::new();
    let mut monitors = Vec::new();
    let mut sm_monitors = 0;
    let mut virtual_screen = (0, 0, 0, 0);
    for line in text.lines() {
        if let Some(value) = line.strip_prefix("actual=") {
            actual = value.trim().to_string();
        } else if line.starts_with("monitor name=") {
            let name = line
                .split("name=")
                .nth(1)
                .and_then(|rest| rest.split(' ').next())
                .expect("probe monitor name")
                .to_string();
            let rect_part = line
                .split("rect=(")
                .nth(1)
                .and_then(|rest| rest.split(')').next())
                .expect("probe rect");
            let (xy, size) = rect_part.split_once(' ').expect("rect x,y and size");
            let xy: Vec<i32> = xy.split(',').map(|v| v.parse().unwrap()).collect();
            let size: Vec<i32> = size.split('x').map(|v| v.parse().unwrap()).collect();
            let mode_part = line
                .split("display_mode=")
                .nth(1)
                .and_then(|rest| rest.split(' ').next())
                .expect("probe display mode");
            let mode_size: Vec<u32> = mode_part.split('x').map(|v| v.parse().unwrap()).collect();
            monitors.push(ProbeMonitor {
                name,
                x: xy[0],
                y: xy[1],
                width: size[0],
                height: size[1],
                mode_width: mode_size[0],
                mode_height: mode_size[1],
            });
        } else if let Some(value) = line.strip_prefix("sm_monitors=") {
            sm_monitors = value
                .split(' ')
                .next()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0);
        } else if let Some(rest) = line.strip_prefix("virtual_screen=(") {
            let coords = rest.split(')').next().expect("virtual screen");
            let (xy, size) = coords.split_once(' ').expect("virtual screen parts");
            let xy: Vec<i32> = xy.split(',').map(|v| v.parse().unwrap()).collect();
            let size: Vec<i32> = size.split('x').map(|v| v.parse().unwrap()).collect();
            virtual_screen = (xy[0], xy[1], size[0], size[1]);
        }
    }
    assert_eq!(
        monitors.len(),
        sm_monitors as usize,
        "probe monitor count vs SM_CMONITORS\n{text}"
    );
    ProbeResult {
        output: text,
        actual,
        monitors,
        sm_monitors,
        virtual_screen,
    }
}

fn probe_monitor<'a>(probe: &'a ProbeResult, name: &str) -> &'a ProbeMonitor {
    probe
        .monitors
        .iter()
        .find(|monitor| monitor.name == name)
        .unwrap_or_else(|| panic!("probe did not report monitor {name:?}: {}", probe.output))
}

// ------------------------------------------------------------------ t10 topology

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t10_display_topology_and_virtual_desktop_bounds() {
    prepare();
    assert!(
        screenshot_windows::winerror::has_interactive_token(),
        "the process does not hold an interactive logon token"
    );
    let monitors = screenshot_windows::enumerate_monitors().expect("enumerate monitors");
    assert!(!monitors.is_empty(), "no monitors");

    let primaries: Vec<_> = monitors.iter().filter(|m| m.is_primary).collect();
    assert_eq!(primaries.len(), 1, "exactly one primary monitor");
    let primary = primaries[0];
    assert_eq!(
        (primary.origin_x, primary.origin_y),
        (0, 0),
        "the primary monitor's origin is (0,0)"
    );

    let mut names = std::collections::HashSet::new();
    for monitor in &monitors {
        assert!(monitor.width > 0 && monitor.height > 0);
        assert!(names.insert(monitor.name.clone()), "duplicate monitor name");
        assert!(!monitor.name.is_empty());
        assert_eq!(monitor.dpi_x, monitor.dpi_y, "square pixels");
        assert!(
            monitor.dpi_x >= 96 && monitor.dpi_x % 24 == 0,
            "unexpected DPI {} (scale {:.2})",
            monitor.dpi_x,
            monitor.scale_x()
        );
        assert!((monitor.scale_x() - monitor.dpi_x as f32 / 96.0).abs() < 1e-6);
        let (dpi_x, dpi_y) =
            screenshot_windows::dpi::dpi_for_monitor(hmonitor_from_monitor_id(monitor.id).0 as usize as isize);
        assert_eq!(
            (dpi_x, dpi_y),
            (monitor.dpi_x, monitor.dpi_y),
            "GetDpiForMonitor must agree with MonitorInfo for {}",
            monitor.name
        );
    }

    // Monitor rectangles must not overlap.
    for (index, a) in monitors.iter().enumerate() {
        for b in &monitors[index + 1..] {
            assert_eq!(
                a.bounds().intersection(&b.bounds()),
                None,
                "monitors {:?} and {:?} overlap",
                a.name,
                b.name
            );
        }
    }

    let union = virtual_desktop_bounds(&monitors).expect("union");
    note(&format!("monitors: {monitors:?}"));
    note(&format!("virtual desktop: {union:?}"));
    unsafe {
        assert_eq!(GetSystemMetrics(SM_CMONITORS), monitors.len() as i32);
        assert_eq!(GetSystemMetrics(SM_XVIRTUALSCREEN), union.x);
        assert_eq!(GetSystemMetrics(SM_YVIRTUALSCREEN), union.y);
        assert_eq!(GetSystemMetrics(SM_CXVIRTUALSCREEN), union.width as i32);
        assert_eq!(GetSystemMetrics(SM_CYVIRTUALSCREEN), union.height as i32);
    }

    let text = monitors
        .iter()
        .map(|monitor| {
            format!(
                "id={} name={:?} bounds=({},{} {}x{}) dpi={}x{} scale={:.3} primary={}",
                monitor.id,
                monitor.name,
                monitor.origin_x,
                monitor.origin_y,
                monitor.width,
                monitor.height,
                monitor.dpi_x,
                monitor.dpi_y,
                monitor.scale_x(),
                monitor.is_primary
            )
        })
        .collect::<Vec<_>>()
        .join("\n");
    fs::write(
        results_dir().join("topology.txt"),
        format!("monitor_count: {}\nvirtual_desktop: {union:?}\n{text}\n", monitors.len()),
    )
    .expect("write topology.txt");
    append_notes(&format!(
        "topology: {} monitor(s), virtual desktop {union:?}",
        monitors.len()
    ));
}

// ------------------------------------------------------------------ t11 per-monitor capture

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t11_per_monitor_capture_all_backends() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let mut windows = Vec::new();
    for (index, monitor) in monitors.iter().enumerate() {
        let width = monitor.width.min(700) as i32;
        let height = monitor.height.min(500) as i32;
        let x = monitor.width as i32 / 2 - width / 2;
        let y = monitor.height as i32 / 2 - height / 2;
        windows.push(window_inside_monitor(
            &unique_title(&format!("permonitor{index}")),
            monitor,
            x,
            y,
            width,
            height,
        ));
    }
    thread::sleep(Duration::from_millis(500));

    struct Backend {
        name: &'static str,
        kind: fn() -> Box<dyn CaptureBackend>,
    }
    let backends = [
        Backend {
            name: "wgc",
            kind: || {
                let mut backend = WgcBackend::new();
                backend.initialize().expect("WGC initialize");
                Box::new(backend)
            },
        },
        Backend {
            name: "dxgi",
            kind: || {
                let mut backend = DxgiBackend::new();
                backend.initialize().expect("DXGI initialize");
                Box::new(backend)
            },
        },
        Backend {
            name: "gdi",
            kind: || {
                let mut backend = GdiBackend::new();
                backend.initialize().expect("GDI initialize");
                Box::new(backend)
            },
        },
    ];

    for backend_spec in backends {
        let mut backend = (backend_spec.kind)();
        for (index, monitor) in monitors.iter().enumerate() {
            let frame = backend
                .capture_screen(monitor.id)
                .unwrap_or_else(|error| {
                    panic!(
                        "{} capture_screen monitor {} ({}) failed: {error}",
                        backend_spec.name, monitor.id, monitor.name
                    )
                });
            assert_eq!(frame.width(), monitor.width, "{} width", backend_spec.name);
            assert_eq!(frame.height(), monitor.height, "{} height", backend_spec.name);
            assert_eq!(frame.origin_x(), monitor.origin_x, "{} origin x", backend_spec.name);
            assert_eq!(frame.origin_y(), monitor.origin_y, "{} origin y", backend_spec.name);
            assert_eq!(frame.monitor_id(), monitor.id);
            assert_eq!(frame.capture_source(), CaptureSource::MonitorOutput);
            assert_real_content(
                &frame,
                &format!("{}_{}", backend_spec.name, index),
            );

            // The marker window is inside this monitor. Its pixel position in
            // the monitor frame proves the frame contains this monitor's
            // content at the correct monitor-local origin.
            let (client_x, client_y) = windows[index].client_origin();
            let marker_x = client_x - monitor.origin_x + 70;
            let marker_y = client_y - monitor.origin_y + 50;
            assert!(
                marker_x >= 0 && marker_y >= 0,
                "{backend}: marker outside monitor frame",
                backend = backend_spec.name
            );
            assert_color_near(
                &frame,
                marker_x as u32,
                marker_y as u32,
                MARKER_RED,
                3,
                &format!("{} monitor {} marker", backend_spec.name, index),
            );
            append_notes(&format!(
                "{} monitor {}: {}x{} origin ({},{}) marker ({marker_x},{marker_y}) ok",
                backend_spec.name,
                index,
                frame.width(),
                frame.height(),
                frame.origin_x(),
                frame.origin_y()
            ));
            if index == 0 {
                save_frame(
                    &format!("per_monitor_{}_monitor{index}", backend_spec.name),
                    &frame,
                    &format!("monitor: {}\nmarker: {marker_x},{marker_y}", monitor.name),
                );
            }
        }
        backend.shutdown().ok();
    }
    drop(windows);
}

// ------------------------------------------------------------------ t12 virtual desktop

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t12_virtual_desktop_capture_all_backends() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let union = virtual_desktop_bounds(&monitors).expect("union");

    let mut windows = Vec::new();
    for (index, monitor) in monitors.iter().enumerate() {
        let width = 500i32.min(monitor.width as i32 - 200).max(200);
        let height = 400i32.min(monitor.height as i32 - 200).max(150);
        windows.push(window_inside_monitor(
            &unique_title(&format!("vdesk{index}")),
            monitor,
            100 + index as i32 * 40,
            100 + index as i32 * 40,
            width,
            height,
        ));
    }
    thread::sleep(Duration::from_millis(500));

    struct Backend {
        name: &'static str,
        kind: fn() -> Box<dyn CaptureBackend>,
    }
    let backends = [
        Backend {
            name: "wgc",
            kind: || {
                let mut backend = WgcBackend::new();
                backend.initialize().expect("WGC initialize");
                Box::new(backend)
            },
        },
        Backend {
            name: "dxgi",
            kind: || {
                let mut backend = DxgiBackend::new();
                backend.initialize().expect("DXGI initialize");
                Box::new(backend)
            },
        },
        Backend {
            name: "gdi",
            kind: || {
                let mut backend = GdiBackend::new();
                backend.initialize().expect("GDI initialize");
                Box::new(backend)
            },
        },
    ];

    for backend_spec in backends {
        let mut backend = (backend_spec.kind)();
        let frame = backend
            .capture_virtual_desktop()
            .unwrap_or_else(|error| panic!("{} virtual desktop failed: {error}", backend_spec.name));
        assert_eq!(frame.width(), union.width, "{} union width", backend_spec.name);
        assert_eq!(frame.height(), union.height, "{} union height", backend_spec.name);
        assert_eq!(frame.origin_x(), union.x, "{} union origin x", backend_spec.name);
        assert_eq!(frame.origin_y(), union.y, "{} union origin y", backend_spec.name);
        assert_eq!(frame.monitor_id(), MonitorId::VIRTUAL_DESKTOP);
        assert_eq!(frame.capture_source(), CaptureSource::VirtualDesktopComposite);
        assert_real_content(&frame, &format!("vdesk_{}", backend_spec.name));

        for index in 0..monitors.len() {
            let (client_x, client_y) = windows[index].client_origin();
            let marker_x = client_x - union.x + 70;
            let marker_y = client_y - union.y + 50;
            assert!(
                marker_x >= 0
                    && marker_y >= 0
                    && (marker_x as u32) < frame.width()
                    && (marker_y as u32) < frame.height(),
                "{}: marker for monitor {index} is outside the virtual-desktop frame",
                backend_spec.name
            );
            assert_color_near(
                &frame,
                marker_x as u32,
                marker_y as u32,
                MARKER_RED,
                3,
                &format!("{} virtual desktop monitor {index} marker", backend_spec.name),
            );
        }

        // Verify gap pixels (if the layout has any) are opaque black.
        let gap = gap_sample(&monitors, &union);
        if let Some((x, y)) = gap {
            let pixel = pixel(&frame, x, y);
            assert_eq!(
                pixel,
                [0, 0, 0, 255],
                "{}: uncovered gap at ({x},{y}) must be opaque black, got {pixel:?}",
                backend_spec.name
            );
            note(&format!("{}: gap sample ({x},{y}) is opaque black", backend_spec.name));
        } else {
            note(&format!("{}: monitor layout has no uncovered gap", backend_spec.name));
        }

        append_notes(&format!(
            "{} virtual desktop: {}x{} origin ({},{}); {} monitors",
            backend_spec.name,
            frame.width(),
            frame.height(),
            frame.origin_x(),
            frame.origin_y(),
            monitors.len()
        ));
        save_frame(
            &format!("virtual_desktop_{}", backend_spec.name),
            &frame,
            &format!(
                "virtual_desktop: {:?}\nmonitors: {}",
                union,
                monitors.len()
            ),
        );
        backend.shutdown().ok();
    }
    drop(windows);
}

/// Returns a virtual-desktop pixel not covered by any monitor, if one exists.
fn gap_sample(
    monitors: &[screenshot_core::MonitorInfo],
    union: &Rect,
) -> Option<(u32, u32)> {
    for y in 0..union.height {
        for x in 0..union.width {
            let absolute_x = union.x + x as i32;
            let absolute_y = union.y + y as i32;
            let covered = monitors.iter().any(|monitor| {
                monitor
                    .bounds()
                    .contains(absolute_x, absolute_y)
            });
            if !covered {
                return Some((x, y));
            }
        }
    }
    None
}

// ------------------------------------------------------------------ t13 DPI

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t13_dpi_awareness_and_physical_logical_coordinates() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let primary = monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary");

    // The standard conversion matrix, including 100%..250%.
    for &(percent, dpi) in STANDARD_SCALES {
        assert!((scale_factor(dpi) - percent as f32 / 100.0).abs() < 1e-6);
        for logical in [0i32, 1, 10, 100, 960, 1920] {
            let physical = logical_to_physical(logical, dpi);
            let expected =
                (f64::from(logical) * f64::from(percent) / 100.0).round() as i32;
            assert_eq!(physical, expected);
            assert_eq!(physical_to_logical(physical, dpi), logical);
        }
        let logical_rect = Rect::virtual_desktop(0, 0, 1920, 1080);
        let physical_rect = logical_rect_to_physical(logical_rect, dpi, dpi);
        assert_eq!(
            (physical_rect.width, physical_rect.height),
            (1920 * percent / 100, 1080 * percent / 100)
        );
        assert_eq!(
            physical_rect_to_logical(physical_rect, dpi, dpi),
            logical_rect
        );
        note(&format!(
            "scale matrix {percent}%: 1920x1080 logical -> {}x{} physical at {dpi} DPI",
            physical_rect.width, physical_rect.height
        ));
    }

    // Real physical/logical virtualization of the attached display, measured
    // by an independent DPI-unaware child process.
    let unaware = run_dpi_probe("unaware");
    let v2 = run_dpi_probe("per-monitor-v2");
    fs::write(
        results_dir().join("dpi_probe_unaware.log"),
        &unaware.output,
    )
    .expect("write unaware probe");
    fs::write(results_dir().join("dpi_probe_v2.log"), &v2.output)
        .expect("write v2 probe");
    assert_eq!(v2.actual, "per-monitor-v2-aware");
    assert_eq!(unaware.actual, "unaware");
    assert_eq!(v2.sm_monitors, monitors.len() as i32);
    assert_eq!(unaware.sm_monitors, monitors.len() as i32);
    assert_eq!(
        v2.virtual_screen,
        (
            virtual_desktop_bounds(&monitors).unwrap().x,
            virtual_desktop_bounds(&monitors).unwrap().y,
            virtual_desktop_bounds(&monitors).unwrap().width as i32,
            virtual_desktop_bounds(&monitors).unwrap().height as i32
        )
    );

    for monitor in &monitors {
        let probe_v2 = probe_monitor(&v2, &monitor.name);
        assert_eq!(
            (
                probe_v2.x,
                probe_v2.y,
                probe_v2.width,
                probe_v2.height
            ),
            (
                monitor.origin_x,
                monitor.origin_y,
                monitor.width as i32,
                monitor.height as i32
            ),
            "Per-Monitor-V2 child must see physical monitor bounds for {}",
            monitor.name
        );
        assert_eq!(
            (probe_v2.mode_width, probe_v2.mode_height),
            (monitor.width, monitor.height),
            "EnumDisplaySettings physical mode for {}",
            monitor.name
        );
    }

    // A DPI-unaware process sees the system-virtualized (logical) rectangle.
    // The system DPI is the primary monitor's scale in this single-DPI test
    // environment; mixed-DPI layouts are handled per monitor by PMv2 callers.
    let probe_unaware = probe_monitor(&unaware, &primary.name);
    let probe_v2_primary = probe_monitor(&v2, &primary.name);
    let expected_logical = physical_rect_to_logical(primary.bounds(), primary.dpi_x, primary.dpi_y);
    note(&format!(
        "real scale: {} DPI ({:.2}x); physical {:?}; unaware sees ({},{} {}x{}); expected logical {:?}",
        primary.dpi_x,
        primary.scale_x(),
        primary.bounds(),
        probe_unaware.x,
        probe_unaware.y,
        probe_unaware.width,
        probe_unaware.height,
        expected_logical
    ));
    assert_eq!(
        (
            probe_unaware.x,
            probe_unaware.y,
            probe_unaware.width,
            probe_unaware.height
        ),
        (
            expected_logical.x,
            expected_logical.y,
            expected_logical.width as i32,
            expected_logical.height as i32
        ),
        "DPI-unaware child rectangle must equal physical_rect_to_logical of the real monitor"
    );
    assert_eq!(
        (probe_unaware.mode_width, probe_unaware.mode_height),
        (primary.width, primary.height),
        "EnumDisplaySettings must stay physical even in a DPI-unaware child"
    );

    // A real window on the monitor reports the monitor DPI.
    let window = window_inside_monitor(
        &unique_title("dpiwindow"),
        primary,
        200,
        200,
        600,
        400,
    );
    assert_eq!(
        window.dpi(),
        primary.dpi_x,
        "GetDpiForWindow must equal the monitor effective DPI"
    );
    let (w, h) = window.client_size();
    let (x, y) = window.client_origin();
    let logical_w = physical_to_logical(w as i32, primary.dpi_x);
    let logical_h = physical_to_logical(h as i32, primary.dpi_y);
    let expected_w = (w as f64 * 96.0 / primary.dpi_x as f64).round() as i32;
    assert_eq!(logical_w, expected_w);
    assert!(
        (logical_to_physical(logical_w, primary.dpi_x) - w as i32).abs() <= 2,
        "physical -> logical -> physical must stay within rounding error"
    );
    note(&format!(
        "window dpi {} client {}x{} at ({x},{y}) logical {}x{}",
        window.dpi(),
        w,
        h,
        logical_w,
        logical_h
    ));
    append_notes(&format!(
        "dpi: monitor {} DPI scale {:.2}; unaware-child rect ({},{} {}x{}); v2-child rect ({},{} {}x{})",
        primary.dpi_x,
        primary.scale_x(),
        probe_unaware.x,
        probe_unaware.y,
        probe_unaware.width,
        probe_unaware.height,
        probe_v2_primary.x,
        probe_v2_primary.y,
        probe_v2_primary.width,
        probe_v2_primary.height
    ));
}

// ------------------------------------------------------------------ t14 regions

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t14_region_coordinate_spaces() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let mut windows = Vec::new();
    for (index, monitor) in monitors.iter().enumerate() {
        let width = 500i32.min(monitor.width as i32 - 300).max(300);
        let height = 400i32.min(monitor.height as i32 - 300).max(250);
        windows.push(window_inside_monitor(
            &unique_title(&format!("region{index}")),
            monitor,
            200 + index as i32 * 30,
            200 + index as i32 * 30,
            width,
            height,
        ));
    }
    thread::sleep(Duration::from_millis(500));

    let mut wgc = WgcBackend::new();
    wgc.initialize().expect("WGC initialize");

    for (index, monitor) in monitors.iter().enumerate() {
        let (client_x, client_y) = windows[index].client_origin();
        let local_x = client_x - monitor.origin_x;
        let local_y = client_y - monitor.origin_y;
        // The rectangle lies inside the red marker square (client 10..130 by
        // 10..90), so all pixels are a known solid color.
        let region_x = 20;
        let region_y = 20;
        let region_w = 80;
        let region_h = 60;

        let window_id = screenshot_windows::window_id_from_hwnd(windows[index].hwnd);
        let client_region = Rect::window_client(window_id, region_x, region_y, region_w, region_h);
        let client_frame = wgc
            .capture_region(client_region)
            .unwrap_or_else(|error| panic!("client region on monitor {index}: {error}"));
        assert_eq!(client_frame.capture_source(), CaptureSource::WindowSurface);
        assert_eq!(client_frame.origin_x(), client_x + region_x);
        assert_eq!(client_frame.origin_y(), client_y + region_y);
        assert_color_near(
            &client_frame,
            region_w as u32 / 2,
            region_h as u32 / 2,
            MARKER_RED,
            3,
            &format!("client region marker monitor {index}"),
        );

        let monitor_region = Rect::monitor(
            monitor.id,
            local_x + region_x,
            local_y + region_y,
            region_w,
            region_h,
        );
        let monitor_frame = wgc
            .capture_region(monitor_region)
            .unwrap_or_else(|error| panic!("monitor region on monitor {index}: {error}"));
        assert_eq!(monitor_frame.capture_source(), CaptureSource::MonitorOutput);
        assert_eq!(monitor_frame.origin_x(), client_x + region_x);
        assert_eq!(monitor_frame.origin_y(), client_y + region_y);
        assert_color_near(
            &monitor_frame,
            region_w as u32 / 2,
            region_h as u32 / 2,
            MARKER_RED,
            3,
            &format!("monitor region marker monitor {index}"),
        );

        let desktop_region = Rect::virtual_desktop(
            client_x + region_x,
            client_y + region_y,
            region_w,
            region_h,
        );
        let desktop_frame = wgc
            .capture_region(desktop_region)
            .unwrap_or_else(|error| panic!("desktop region on monitor {index}: {error}"));
        assert_eq!(desktop_frame.capture_source(), CaptureSource::MonitorOutput);
        assert_eq!(desktop_frame.origin_x(), client_x + region_x);
        assert_eq!(desktop_frame.origin_y(), client_y + region_y);
        assert_color_near(
            &desktop_frame,
            region_w as u32 / 2,
            region_h as u32 / 2,
            MARKER_RED,
            3,
            &format!("desktop region marker monitor {index}"),
        );

        // Monitor-space and virtual-desktop-space region origins must agree.
        assert_eq!(
            (monitor_frame.origin_x(), monitor_frame.origin_y()),
            (desktop_frame.origin_x(), desktop_frame.origin_y())
        );
        note(&format!(
            "monitor {index} region origins: client ({},{}), monitor ({},{}), desktop ({},{})",
            client_frame.origin_x(),
            client_frame.origin_y(),
            monitor_frame.origin_x(),
            monitor_frame.origin_y(),
            desktop_frame.origin_x(),
            desktop_frame.origin_y()
        ));
        append_notes(&format!(
            "region monitor {index}: client origin ({},{}), monitor origin ({},{}), desktop origin ({},{}) all match marker at ({},{})",
            client_frame.origin_x(),
            client_frame.origin_y(),
            monitor_frame.origin_x(),
            monitor_frame.origin_y(),
            desktop_frame.origin_x(),
            desktop_frame.origin_y(),
            client_x + region_x,
            client_y + region_y
        ));
        save_frame(
            &format!("region_monitor{index}_desktop_space"),
            &desktop_frame,
            &format!("region: virtual desktop ({},{},{}x{})", client_x + region_x, client_y + region_y, region_w, region_h),
        );

        // A region that crosses the monitor edge must be rejected, not clamped.
        // The size is deliberately larger than any monitor so that an adjacent
        // monitor cannot accidentally contain the rectangle.
        let outside = Rect::monitor(
            monitor.id,
            monitor.width as i32 - 10,
            monitor.height as i32 - 10,
            4000,
            4000,
        );
        match wgc.capture_region(outside) {
            Err(Error::InvalidArgument { .. }) => {}
            other => panic!(
                "expected InvalidArgument for a monitor-crossing region, got {:?}",
                other.map(|_| "ok")
            ),
        }
    }
    drop(windows);
}

// ------------------------------------------------------------------ t15 move + DPI

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t15_window_move_and_dpi_coordinates() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let first = &monitors[0];
    let start = window_inside_monitor(&unique_title("move"), first, 200, 200, 600, 400);
    assert_eq!(start.dpi(), first.dpi_x, "window starts at the first monitor's DPI");

    let mut wgc = WgcBackend::new();
    wgc.initialize().expect("WGC initialize");
    let options = screenshot_core::WindowCaptureOptions {
        mode: screenshot_core::WindowCaptureMode::ClientArea,
        ..Default::default()
    };
    let first_frame = wgc
        .capture_window_by_hwnd(start.handle(), options)
        .expect("client capture before move");
    let (w0, h0) = start.client_size();
    let (x0, y0) = start.client_origin();
    assert_eq!((first_frame.width(), first_frame.height()), (w0, h0));
    assert_eq!((first_frame.origin_x(), first_frame.origin_y()), (x0, y0));

    if monitors.len() >= 2 {
        let target = monitors
            .iter()
            .find(|monitor| monitor.dpi_x != first.dpi_x)
            .unwrap_or(&monitors[1]);
        start.move_to(
            target.origin_x + 150,
            target.origin_y + 150,
            600,
            400,
        );
        assert_eq!(
            start.dpi(),
            target.dpi_x,
            "GetDpiForWindow must follow the window to the target monitor"
        );
        let frame = wgc
            .capture_window_by_hwnd(start.handle(), options)
            .expect("client capture after cross-monitor move");
        let (w1, h1) = start.client_size();
        let (x1, y1) = start.client_origin();
        assert_eq!((frame.width(), frame.height()), (w1, h1));
        assert_eq!((frame.origin_x(), frame.origin_y()), (x1, y1));
        assert!(
            target.bounds().contains(x1, y1),
            "moved window client origin ({x1},{y1}) is not on the target monitor"
        );
        let (wx, wy, ww, wh) = start.window_rect();
        assert!(
            target
                .bounds()
                .intersection(&Rect::virtual_desktop(wx, wy, ww, wh))
                .is_some(),
            "moved window rect ({wx},{wy} {ww}x{wh}) does not intersect the target monitor"
        );
        assert!((frame.width() as i32 - w1 as i32).abs() <= 2);
        note(&format!(
            "cross-monitor move: {} DPI -> {} DPI; client origin ({x0},{y0}) -> ({x1},{y1}); frame {}x{}",
            first.dpi_x,
            target.dpi_x,
            frame.width(),
            frame.height()
        ));
        append_notes(&format!(
            "cross-monitor move: monitor {} ({} DPI) -> monitor {} ({} DPI); origins ({x0},{y0}) -> ({x1},{y1}) verified",
            first.id, first.dpi_x, target.id, target.dpi_x
        ));
        save_frame(
            "window_after_cross_monitor_move",
            &frame,
            &format!("target_monitor: {}\ntarget_dpi: {}", target.name, target.dpi_x),
        );
    } else {
        // Honest limitation: this machine has one monitor, so a real
        // cross-monitor DPI transition cannot be exercised.
        start.move_to(first.origin_x + 400, first.origin_y + 300, 600, 400);
        assert_eq!(start.dpi(), first.dpi_x);
        let frame = wgc
            .capture_window_by_hwnd(start.handle(), options)
            .expect("client capture after move");
        let (x1, y1) = start.client_origin();
        assert_eq!((frame.origin_x(), frame.origin_y()), (x1, y1));
        note(&format!(
            "NOT VERIFIED: cross-monitor DPI transition needs at least 2 monitors; \
             this session has {}. Same-monitor move verified: origin ({x0},{y0}) -> ({x1},{y1}) at {} DPI.",
            monitors.len(),
            start.dpi()
        ));
        append_notes(&format!(
            "NOT VERIFIED cross-monitor DPI: only {} monitor(s) attached; same-monitor move verified",
            monitors.len()
        ));
    }
}

// ------------------------------------------------------------------ t16 disconnect

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t16_monitor_disconnect_errors_and_recovery() {
    prepare();
    let monitors = screenshot_windows::enumerate_monitors().expect("monitors");
    let primary = monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary");
    let stale = MonitorId::new(0xDEAD_BEEF);

    let mut wgc = WgcBackend::new();
    wgc.initialize().expect("WGC initialize");
    match wgc.capture_screen(stale) {
        Err(Error::MonitorNotFound { .. }) => {}
        other => panic!(
            "expected MonitorNotFound for a disconnected/stale monitor id, got {:?}",
            other.map(|_| "ok")
        ),
    }
    match wgc.capture_region(Rect::monitor(stale, 0, 0, 32, 32)) {
        Err(Error::MonitorNotFound { .. }) => {}
        other => panic!(
            "expected MonitorNotFound for a stale monitor-space region, got {:?}",
            other.map(|_| "ok")
        ),
    }
    // Recovery: the backend remains usable with a current monitor id.
    let recovered = wgc
        .capture_screen(primary.id)
        .expect("capture after MonitorNotFound must recover");
    assert_eq!(recovered.width(), primary.width);
    assert_eq!(recovered.height(), primary.height);
    note("stale monitor id -> MonitorNotFound; subsequent capture recovered");

    let mut dxgi = DxgiBackend::new();
    dxgi.initialize().expect("DXGI initialize");
    assert!(matches!(
        dxgi.capture_screen(stale),
        Err(Error::MonitorNotFound { .. })
    ));
    assert!(dxgi.capture_screen(primary.id).is_ok());

    let mut gdi = GdiBackend::new();
    gdi.initialize().expect("GDI initialize");
    assert!(matches!(
        gdi.capture_screen(stale),
        Err(Error::MonitorNotFound { .. })
    ));
    assert!(gdi.capture_screen(primary.id).is_ok());

    append_notes(
        "monitor disconnect handling: stale IDs return MonitorNotFound on WGC/DXGI/GDI; \
         subsequent valid captures recover; a real hotplug was not performed in this session",
    );
}
