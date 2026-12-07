//! Real-desktop integration tests for the Windows capture backends.
//!
//! These tests create real top-level windows, capture real pixels, and verify
//! dimensions, stride, provenance, window modes, regions, lifecycle errors, and
//! occlusion behavior. They require an interactive desktop session (the console
//! user's interactive logon token). They are `#[ignore]` so that a normal
//! `cargo test -p screenshot-windows` never fakes or skips real capture
//! silently; run them explicitly in Session 1:
//!
//! ```text
//! cargo test -p screenshot-windows --test real_desktop -- --ignored --nocapture --test-threads=1
//! ```
//!
//! Samples are written to `results/phase2/` next to the workspace root.

use screenshot_core::{
    CaptureBackend, CaptureSource, Error, Frame, PixelFormat, Rect, WindowCaptureMode,
    WindowCaptureOptions, WindowHandle, WindowId,
};
use screenshot_windows::{
    enumerate_windows, find_windows_by_pid, find_windows_by_title_exact,
    find_windows_by_title_fuzzy, handle_from_hwnd, select_unique_window, window_id_from_hwnd,
    DxgiBackend, GdiBackend, WgcBackend, WindowLookupError,
};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::channel;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{
    COLORREF, ERROR_CLASS_ALREADY_EXISTS, GetLastError, HINSTANCE, HWND, LPARAM, LRESULT,
    RECT, WPARAM,
};
use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, CreateSolidBrush, DeleteObject, EndPaint, FillRect,
    HBRUSH, HDC, HGDIOBJ, PAINTSTRUCT, UpdateWindow,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DispatchMessageW, GetClientRect, GetMessageW, GetWindowRect,
    LoadCursorW, MoveWindow, PostMessageW, PostQuitMessage, RegisterClassW, ShowWindow,
    TranslateMessage, CS_HREDRAW, CS_VREDRAW, IDC_ARROW, MSG, SW_MAXIMIZE, SW_MINIMIZE,
    SW_RESTORE, SW_SHOW, WM_CLOSE, WM_DESTROY, WM_PAINT, WINDOW_EX_STYLE, WNDCLASSW,
    WS_OVERLAPPEDWINDOW, WS_VISIBLE,
};

// ------------------------------------------------------------------ constants

const TITLE_PREFIX: &str = "Phase2 Screenshot Test";
const BG_GREEN: (u8, u8, u8) = (24, 180, 96);
const MARKER_RED: (u8, u8, u8) = (220, 32, 32);
const BG_ORANGE: (u8, u8, u8) = (250, 140, 0);
const MARKER_BLUE: (u8, u8, u8) = (32, 64, 220);

fn colorref(rgb: (u8, u8, u8)) -> COLORREF {
    let (r, g, b) = rgb;
    COLORREF(u32::from(r) | (u32::from(g) << 8) | (u32::from(b) << 16))
}

// ------------------------------------------------------------------ reporting

fn results_dir() -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("results")
        .join("phase2");
    fs::create_dir_all(&dir).expect("create results/phase2");
    dir
}

fn note(message: &str) {
    println!("[phase2] {message}");
}

fn append_notes(line: &str) {
    let path = results_dir().join("real_test_notes.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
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

/// Copies a rectangle of a frame into tightly packed BGRA8 rows.
fn crop_rows(frame: &Frame, x: u32, y: u32, width: u32, height: u32) -> Vec<u8> {
    let mut data = Vec::with_capacity(width as usize * height as usize * 4);
    for row in y..y + height {
        let row = frame.row(row).expect("valid crop row");
        let start = x as usize * 4;
        data.extend_from_slice(&row[start..start + width as usize * 4]);
    }
    data
}

fn assert_frame_basics(frame: &Frame, label: &str) {
    assert_frame_layout(frame, label);
    let stats = stats(frame);
    assert!(
        stats.distinct > 8,
        "{label}: frame looks blank (distinct byte values {})",
        stats.distinct
    );
    note(&format!(
        "{label}: {}x{} stride {} origin ({},{}) source {:?} distinct {} mean {:.2}",
        frame.width(),
        frame.height(),
        frame.stride(),
        frame.origin_x(),
        frame.origin_y(),
        frame.capture_source(),
        stats.distinct,
        stats.mean
    ));
    append_notes(&format!(
        "{label}: {}x{} stride {} origin ({},{}) source {:?} distinct {}",
        frame.width(),
        frame.height(),
        frame.stride(),
        frame.origin_x(),
        frame.origin_y(),
        frame.capture_source(),
        stats.distinct
    ));
}

/// Layout checks only; solid-color regions are legitimate captures.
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

// ------------------------------------------------------------------ test window

struct TestWindow {
    hwnd: isize,
    title: String,
    join: Option<JoinHandle<()>>,
}

impl TestWindow {
    fn new(title: &str, x: i32, y: i32, width: i32, height: i32) -> Self {
        Self::spawn(title, x, y, width, height, false)
    }

    fn occluder(title: &str, x: i32, y: i32, width: i32, height: i32) -> Self {
        Self::spawn(title, x, y, width, height, true)
    }

    fn spawn(
        title: &str,
        x: i32,
        y: i32,
        width: i32,
        height: i32,
        occluder: bool,
    ) -> Self {
        let title = title.to_string();
        let thread_title = title.clone();
        let (sender, receiver) = channel::<Result<isize, String>>();
        let join = thread::spawn(move || unsafe {
            let class_name = if occluder {
                "ScreenshotPhase2Occluder\0"
            } else {
                "ScreenshotPhase2Window\0"
            };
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
                lpfnWndProc: Some(if occluder {
                    occluder_wndproc
                } else {
                    test_wndproc
                }),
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
                DispatchMessageW(&message);
            }
        });
        let hwnd = receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("window thread did not start")
            .expect("window creation failed");
        Self {
            hwnd,
            title,
            join: Some(join),
        }
    }

    fn native(&self) -> HWND {
        HWND(self.hwnd as usize as *mut core::ffi::c_void)
    }

    fn handle(&self) -> WindowHandle {
        handle_from_hwnd(self.hwnd)
    }

    fn id(&self) -> WindowId {
        window_id_from_hwnd(self.hwnd)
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
            rect_tuple(rect)
        }
    }

    fn dwm_frame_rect(&self) -> (i32, i32, u32, u32) {
        unsafe {
            let mut rect = RECT::default();
            let ok = DwmGetWindowAttribute(
                self.native(),
                DWMWA_EXTENDED_FRAME_BOUNDS,
                &mut rect as *mut _ as *mut core::ffi::c_void,
                std::mem::size_of::<RECT>() as u32,
            );
            if ok.is_err() {
                return self.window_rect();
            }
            rect_tuple(rect)
        }
    }

    fn move_to(&self, x: i32, y: i32, width: i32, height: i32) {
        unsafe {
            MoveWindow(self.native(), x, y, width, height, true).expect("MoveWindow");
        }
        thread::sleep(Duration::from_millis(250));
    }

    fn minimize(&self) {
        unsafe {
            let _ = ShowWindow(self.native(), SW_MINIMIZE);
        }
        thread::sleep(Duration::from_millis(250));
    }

    fn maximize(&self) {
        unsafe {
            let _ = ShowWindow(self.native(), SW_MAXIMIZE);
        }
        thread::sleep(Duration::from_millis(400));
    }

    fn restore(&self) {
        unsafe {
            let _ = ShowWindow(self.native(), SW_RESTORE);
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

fn rect_tuple(rect: RECT) -> (i32, i32, u32, u32) {
    (
        rect.left,
        rect.top,
        (rect.right - rect.left).max(0) as u32,
        (rect.bottom - rect.top).max(0) as u32,
    )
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
            paint_client(hdc, BG_GREEN);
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

unsafe extern "system" fn occluder_wndproc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match message {
        WM_PAINT => {
            let mut paint = PAINTSTRUCT::default();
            let hdc = BeginPaint(hwnd, &mut paint);
            paint_client(hdc, BG_ORANGE);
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

unsafe fn fill(hdc: HDC, rect: RECT, rgb: (u8, u8, u8)) {
    let brush = CreateSolidBrush(colorref(rgb));
    FillRect(hdc, &rect, brush);
    let _ = DeleteObject(HGDIOBJ(brush.0));
}

unsafe fn paint_client(hdc: HDC, background: (u8, u8, u8)) {
    let full = RECT {
        left: 0,
        top: 0,
        right: 16_384,
        bottom: 16_384,
    };
    fill(hdc, full, background);
    // The marker square is at client-local (10,10)-(130,90). It is the
    // reference for region-coordinate and occlusion checks.
    let marker = RECT {
        left: 10,
        top: 10,
        right: 130,
        bottom: 90,
    };
    if background == BG_GREEN {
        fill(hdc, marker, MARKER_RED);
        let blue = RECT {
            left: 300,
            top: 200,
            right: 420,
            bottom: 280,
        };
        fill(hdc, blue, MARKER_BLUE);
    }
}

fn unique_title(suffix: &str) -> String {
    format!("{TITLE_PREFIX} {suffix} {}", std::process::id())
}

// ------------------------------------------------------------------ WGC screen

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t1_wgc_capture_screen() {
    assert!(
        screenshot_windows::winerror::has_interactive_token(),
        "the process does not hold an interactive logon token; screen capture will fail"
    );
    let mut backend = WgcBackend::new();
    backend.initialize().expect("WGC initialize");
    let monitors = backend.enumerate_monitors().expect("enumerate monitors");
    assert!(!monitors.is_empty(), "no monitors");
    let primary = monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary monitor");
    note(&format!(
        "monitors: {:?}",
        monitors
            .iter()
            .map(|m| (&m.name, m.width, m.height, m.origin_x, m.origin_y, m.dpi_x))
            .collect::<Vec<_>>()
    ));

    let frame = backend.capture_screen(primary.id).expect("WGC screen capture");
    assert_eq!(frame.width(), primary.width, "WGC screen width");
    assert_eq!(frame.height(), primary.height, "WGC screen height");
    assert_eq!(frame.capture_source(), CaptureSource::MonitorOutput);
    assert_eq!(frame.origin_x(), primary.origin_x);
    assert_eq!(frame.origin_y(), primary.origin_y);
    assert_eq!(frame.monitor_id(), primary.id);
    assert_frame_basics(&frame, "wgc_screen");
    let path = save_frame(
        "wgc_screen",
        &frame,
        &format!("monitor_name: {}\nmonitor_dpi: {}x{}", primary.name, primary.dpi_x, primary.dpi_y),
    );
    note(&format!("saved {}", path.display()));
}

// ------------------------------------------------------------------ DXGI screen

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t2_dxgi_capture_screen() {
    let mut backend = DxgiBackend::new();
    backend.initialize().expect("DXGI initialize");
    let monitors = backend.enumerate_monitors().expect("enumerate monitors");
    let primary = monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary monitor");

    let frame = backend.capture_screen(primary.id).expect("DXGI screen capture");
    assert_eq!(frame.width(), primary.width, "DXGI screen width");
    assert_eq!(frame.height(), primary.height, "DXGI screen height");
    assert_eq!(frame.capture_source(), CaptureSource::MonitorOutput);
    assert_eq!(frame.origin_x(), primary.origin_x);
    assert_eq!(frame.origin_y(), primary.origin_y);
    assert_frame_basics(&frame, "dxgi_screen");
    let path = save_frame("dxgi_screen", &frame, "backend: dxgi desktop duplication");
    note(&format!("saved {}", path.display()));
}

// ------------------------------------------------------------------ GDI screen

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t3_gdi_capture_screen() {
    let mut backend = GdiBackend::new();
    backend.initialize().expect("GDI initialize");
    let monitors = backend.enumerate_monitors().expect("enumerate monitors");
    let primary = monitors
        .iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary monitor");

    let frame = backend.capture_screen(primary.id).expect("GDI screen capture");
    assert_eq!(frame.width(), primary.width, "GDI screen width");
    assert_eq!(frame.height(), primary.height, "GDI screen height");
    assert_eq!(frame.capture_source(), CaptureSource::MonitorOutput);
    assert_frame_basics(&frame, "gdi_screen");
    let path = save_frame("gdi_screen", &frame, "backend: gdi bitblt");
    note(&format!("saved {}", path.display()));
}

// ------------------------------------------------------------------ enumeration

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t4_window_enumeration_and_lookup() {
    let window = TestWindow::new(&unique_title("enum"), 100, 100, 640, 480);
    thread::sleep(Duration::from_millis(300));
    let pid = std::process::id();

    let all = enumerate_windows().expect("enumerate windows");
    let info = all
        .iter()
        .find(|info| info.handle == window.handle())
        .unwrap_or_else(|| panic!("test window 0x{:X} not enumerated", window.hwnd));
    assert_eq!(info.process_id, pid);
    assert_eq!(info.title, window.title);
    assert!(info.bounds.width > 0 && info.bounds.height > 0);
    assert!(info.client_bounds.width > 0 && info.client_bounds.height > 0);
    assert!(info.is_visible, "test window should be visible");
    assert!(!info.is_minimized, "test window should not be minimized");
    assert!(info.monitor_id.is_some(), "test window needs a monitor");

    let (window_x, window_y, window_w, window_h) = window.window_rect();
    assert_eq!(info.bounds.x, window_x);
    assert_eq!(info.bounds.y, window_y);
    assert_eq!(info.bounds.width, window_w);
    assert_eq!(info.bounds.height, window_h);
    let (client_w, client_h) = window.client_size();
    assert_eq!(info.client_bounds.width, client_w);
    assert_eq!(info.client_bounds.height, client_h);
    let (client_x, client_y) = window.client_origin();
    assert_eq!(info.client_bounds.x, client_x);
    assert_eq!(info.client_bounds.y, client_y);
    assert!(
        info.client_bounds.height < info.bounds.height,
        "a standard window has a title bar: client {} vs window {}",
        info.client_bounds.height,
        info.bounds.height
    );

    let by_pid = find_windows_by_pid(pid).expect("find by pid");
    assert!(by_pid.iter().any(|candidate| candidate.handle == window.handle()));
    let by_title = find_windows_by_title_exact(&window.title).expect("find exact");
    assert_eq!(by_title.len(), 1, "exact title should match one window");
    let fuzzy = find_windows_by_title_fuzzy("phase2 screenshot").expect("find fuzzy");
    assert!(
        fuzzy.iter().any(|candidate| candidate.handle == window.handle()),
        "case-insensitive fuzzy lookup should find the test window"
    );

    // Multiple matches must produce an explicit ambiguity, never a silent pick.
    let duplicate = TestWindow::new(&window.title, 300, 300, 500, 400);
    thread::sleep(Duration::from_millis(300));
    let duplicates = find_windows_by_title_exact(&window.title).expect("find duplicates");
    assert_eq!(duplicates.len(), 2);
    match select_unique_window("exact title", duplicates) {
        Err(WindowLookupError::Ambiguous { candidates, .. }) => {
            assert_eq!(candidates.len(), 2);
        }
        other => panic!("expected Ambiguous, got {other:?}"),
    }
    drop(duplicate);
    thread::sleep(Duration::from_millis(300));
    let remaining = find_windows_by_title_exact(&window.title).expect("find remaining");
    assert_eq!(remaining.len(), 1);
    let unique = select_unique_window("exact title", remaining).expect("unique window");
    assert_eq!(unique.handle, window.handle());

    // Cross-process enumeration sanity: the desktop has windows from other
    // processes too. Record them for the report.
    let foreign: Vec<_> = all
        .iter()
        .filter(|info| info.process_id != pid && !info.title.is_empty())
        .take(10)
        .map(|info| format!("pid={} title={:?}", info.process_id, info.title))
        .collect();
    note(&format!(
        "enumerated {} windows; sample foreign windows: {foreign:?}",
        all.len()
    ));
    append_notes(&format!(
        "enumerated {} windows ({} with titles); sample: {:?}",
        all.len(),
        all.iter().filter(|w| !w.title.is_empty()).count(),
        foreign
    ));
    let snapshot = all
        .iter()
        .map(|info| {
            format!(
                "handle=0x{:X} pid={} visible={} minimized={} bounds=({},{},{}x{}) client=({},{},{}x{}) title={:?}",
                info.handle.raw(),
                info.process_id,
                info.is_visible,
                info.is_minimized,
                info.bounds.x,
                info.bounds.y,
                info.bounds.width,
                info.bounds.height,
                info.client_bounds.x,
                info.client_bounds.y,
                info.client_bounds.width,
                info.client_bounds.height,
                info.title
            )
        })
        .collect::<Vec<_>>()
        .join("\n");
    fs::write(results_dir().join("window_enumeration.txt"), snapshot)
        .expect("write enumeration snapshot");
}

// ------------------------------------------------------------------ window modes

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t5_wgc_window_full_and_client() {
    let window = TestWindow::new(&unique_title("modes"), 120, 140, 640, 480);
    thread::sleep(Duration::from_millis(400));

    let mut backend = WgcBackend::new();
    backend.initialize().expect("WGC initialize");

    let full = backend
        .capture_window_by_hwnd(window.handle(), WindowCaptureOptions::default())
        .expect("WGC full-window capture");
    assert_eq!(full.capture_source(), CaptureSource::WindowSurface);
    assert_frame_basics(&full, "wgc_window_full");

    let client = backend
        .capture_window_by_hwnd(
            window.handle(),
            WindowCaptureOptions {
                mode: WindowCaptureMode::ClientArea,
                ..Default::default()
            },
        )
        .expect("WGC client-area capture");
    assert_eq!(client.capture_source(), CaptureSource::WindowSurface);
    assert_frame_basics(&client, "wgc_window_client");

    let (client_w, client_h) = window.client_size();
    assert_eq!(client.width(), client_w, "client frame width");
    assert_eq!(client.height(), client_h, "client frame height");
    let (client_x, client_y) = window.client_origin();
    assert_eq!(client.origin_x(), client_x, "client frame origin x");
    assert_eq!(client.origin_y(), client_y, "client frame origin y");

    let (win_x, win_y, win_w, win_h) = window.window_rect();
    let (dwm_x, dwm_y, dwm_w, dwm_h) = window.dwm_frame_rect();
    let matches_window = full.width().abs_diff(win_w) <= 2 && full.height().abs_diff(win_h) <= 2;
    let matches_dwm = full.width().abs_diff(dwm_w) <= 2 && full.height().abs_diff(dwm_h) <= 2;
    assert!(
        matches_window || matches_dwm,
        "full window frame {}x{} does not match window {}x{} or DWM frame {}x{}",
        full.width(),
        full.height(),
        win_w,
        win_h,
        dwm_w,
        dwm_h
    );
    let expected_origin = if matches_dwm && !matches_window {
        (dwm_x, dwm_y)
    } else if matches_window && !matches_dwm {
        (win_x, win_y)
    } else {
        // Both match; DWM bounds is what WGC captures.
        (dwm_x, dwm_y)
    };
    assert!(
        full.origin_x() == win_x || full.origin_x() == dwm_x,
        "full frame origin x {} matches neither window {} nor DWM {}",
        full.origin_x(),
        win_x,
        dwm_x
    );
    assert!(
        full.height() > client.height(),
        "FullWindow ({} px) must include the title bar above ClientArea ({} px)",
        full.height(),
        client.height()
    );
    assert!(
        full.width() > client.width(),
        "FullWindow ({} px) must include side borders beyond ClientArea ({} px)",
        full.width(),
        client.width()
    );

    // Client-area content: marker square center at client (70, 50).
    assert_color_near(&client, 70, 50, MARKER_RED, 3, "client marker");
    assert_color_near(&client, 200, 100, BG_GREEN, 3, "client background");
    // The same marker must appear in the full-window frame, shifted by the
    // client-area offset.
    let offset_x = client.origin_x() - full.origin_x() + 70;
    let offset_y = client.origin_y() - full.origin_y() + 50;
    assert!(
        offset_x >= 0 && offset_y >= 0,
        "client offset {offset_x},{offset_y} outside full frame"
    );
    assert_color_near(
        &full,
        offset_x as u32,
        offset_y as u32,
        MARKER_RED,
        3,
        "full marker",
    );

    // WindowId and WindowHandle paths must agree.
    let by_id = backend
        .capture_window(
            window.id(),
            WindowCaptureOptions {
                mode: WindowCaptureMode::ClientArea,
                ..Default::default()
            },
        )
        .expect("capture by WindowId");
    assert_eq!(by_id.width(), client.width());
    assert_eq!(by_id.height(), client.height());

    note(&format!(
        "full {}x{} origin ({},{}); client {}x{} origin ({},{}); window rect {}x{} at ({},{}); dwm {}x{} at ({},{})",
        full.width(),
        full.height(),
        full.origin_x(),
        full.origin_y(),
        client.width(),
        client.height(),
        client.origin_x(),
        client.origin_y(),
        win_w,
        win_h,
        win_x,
        win_y,
        dwm_w,
        dwm_h,
        dwm_x,
        dwm_y
    ));
    save_frame(
        "wgc_window_full",
        &full,
        &format!("window_rect: {win_x},{win_y},{win_w},{win_h}\ndwm_frame: {dwm_x},{dwm_y},{dwm_w},{dwm_h}"),
    );
    save_frame(
        "wgc_window_client",
        &client,
        &format!("client_origin: {client_x},{client_y} expected_origin: {expected_origin:?}"),
    );
}

// ------------------------------------------------------------------ region

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t6_wgc_region_in_client() {
    let window = TestWindow::new(&unique_title("region"), 160, 180, 700, 520);
    thread::sleep(Duration::from_millis(400));

    let mut backend = WgcBackend::new();
    backend.initialize().expect("WGC initialize");

    let client_options = WindowCaptureOptions {
        mode: WindowCaptureMode::ClientArea,
        ..Default::default()
    };
    let client = backend
        .capture_window_by_hwnd(window.handle(), client_options)
        .expect("client capture for reference");

    let (client_x, client_y) = window.client_origin();
    let region = Rect::window_client(window.id(), 10, 10, 120, 80);
    let region_frame = backend
        .capture_region(region)
        .expect("WGC client region capture");
    assert_frame_layout(&region_frame, "wgc_client_region");
    note(&format!(
        "wgc_client_region: {}x{} stride {} origin ({},{})",
        region_frame.width(),
        region_frame.height(),
        region_frame.stride(),
        region_frame.origin_x(),
        region_frame.origin_y()
    ));
    assert_eq!(region_frame.width(), 120);
    assert_eq!(region_frame.height(), 80);
    assert_eq!(region_frame.capture_source(), CaptureSource::WindowSurface);
    assert_eq!(region_frame.origin_x(), client_x + 10);
    assert_eq!(region_frame.origin_y(), client_y + 10);
    assert_color_near(&region_frame, 60, 40, MARKER_RED, 3, "region marker");

    // The region must equal the same crop of the client-area frame.
    let reference = crop_rows(&client, 10, 10, 120, 80);
    let mut max_diff = 0u8;
    let mut total_diff = 0u64;
    for y in 0..80u32 {
        let a = &reference[y as usize * 120 * 4..(y as usize + 1) * 120 * 4];
        let b = region_frame.row(y).expect("region row");
        for (pa, pb) in a.iter().zip(b.iter()) {
            let diff = pa.abs_diff(*pb);
            max_diff = max_diff.max(diff);
            total_diff += u64::from(diff);
        }
    }
    let pixel_bytes = 120u64 * 80 * 4;
    let mean_diff = total_diff as f64 / pixel_bytes as f64;
    note(&format!(
        "region vs client crop: max_diff={max_diff} mean_diff={mean_diff:.3}"
    ));
    assert!(
        mean_diff < 1.0,
        "region content differs from the client-area crop (mean {mean_diff:.3}, max {max_diff})"
    );

    // Out-of-bounds region must be rejected, not clamped silently.
    let (client_w, _) = window.client_size();
    let invalid = Rect::window_client(window.id(), client_w as i32 - 10, 0, 20, 20);
    match backend.capture_region(invalid) {
        Err(Error::InvalidArgument { .. }) => {}
        other => panic!("expected InvalidArgument for out-of-bounds region, got {:?}", other.map(|_| "ok")),
    }

    // Monitor-space region capture uses the monitor crop path.
    let monitors = backend.enumerate_monitors().expect("monitors");
    let primary = monitors.iter().find(|m| m.is_primary).expect("primary");
    let monitor_region = Rect::monitor(primary.id, 0, 0, 100, 100);
    let monitor_frame = backend
        .capture_region(monitor_region)
        .expect("monitor region capture");
    assert_eq!(monitor_frame.width(), 100);
    assert_eq!(monitor_frame.height(), 100);
    assert_eq!(monitor_frame.capture_source(), CaptureSource::MonitorOutput);
    assert_eq!(monitor_frame.origin_x(), primary.origin_x);
    assert_eq!(monitor_frame.origin_y(), primary.origin_y);

    save_frame("wgc_client_region", &region_frame, "region: client 10,10 120x80");
    save_frame("wgc_monitor_region", &monitor_frame, "region: monitor 0,0 100x100");
    append_notes(&format!(
        "region-in-client: dims {}x{} origin ({},{}) mean_diff_vs_client {:.3}",
        region_frame.width(),
        region_frame.height(),
        region_frame.origin_x(),
        region_frame.origin_y(),
        mean_diff
    ));
}

// ------------------------------------------------------------------ lifecycle

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t7_window_lifecycle_and_resize() {
    let mut window = TestWindow::new(&unique_title("lifecycle"), 100, 100, 640, 480);
    thread::sleep(Duration::from_millis(400));
    let handle = window.handle();

    let mut backend = WgcBackend::new();
    backend.initialize().expect("WGC initialize");
    let client_options = WindowCaptureOptions {
        mode: WindowCaptureMode::ClientArea,
        ..Default::default()
    };

    let first = backend
        .capture_window_by_hwnd(handle, client_options)
        .expect("initial client capture");
    let (first_w, first_h) = window.client_size();
    assert_eq!((first.width(), first.height()), (first_w, first_h));
    let (first_origin_x, first_origin_y) = window.client_origin();
    assert_eq!((first.origin_x(), first.origin_y()), (first_origin_x, first_origin_y));

    // Move and resize. The next capture must recreate the session and report
    // the new size and origin.
    window.move_to(300, 220, 800, 600);
    let resized = backend
        .capture_window_by_hwnd(handle, client_options)
        .expect("capture after move/resize");
    let (resized_w, resized_h) = window.client_size();
    assert_eq!((resized.width(), resized.height()), (resized_w, resized_h));
    assert!(
        resized.width() > first.width() && resized.height() > first.height(),
        "resized client {}x{} should exceed initial {}x{}",
        resized.width(),
        resized.height(),
        first.width(),
        first.height()
    );
    let (resized_origin_x, resized_origin_y) = window.client_origin();
    assert_eq!(
        (resized.origin_x(), resized.origin_y()),
        (resized_origin_x, resized_origin_y),
        "frame origin must follow the moved window"
    );
    note(&format!(
        "resize: {}x{} -> {}x{}; origin ({},{}) -> ({},{})",
        first.width(),
        first.height(),
        resized.width(),
        resized.height(),
        first_origin_x,
        first_origin_y,
        resized_origin_x,
        resized_origin_y
    ));

    // Maximize.
    window.maximize();
    let maximized = backend
        .capture_window_by_hwnd(handle, client_options)
        .expect("capture while maximized");
    assert!(
        maximized.width() > resized.width() && maximized.height() > resized.height(),
        "maximized client {}x{} should exceed restored {}x{}",
        maximized.width(),
        maximized.height(),
        resized.width(),
        resized.height()
    );
    save_frame("wgc_window_maximized", &maximized, "state: maximized");
    window.restore();

    // Minimized: capture must fail with a clear error, never fake success.
    window.minimize();
    match backend.capture_window_by_hwnd(handle, client_options) {
        Err(error) => {
            let text = error.to_string();
            note(&format!("minimized capture error: {text}"));
            assert!(
                text.contains("minimized"),
                "minimized error should mention minimization, got: {text}"
            );
        }
        Ok(frame) => panic!(
            "capture of a minimized window returned {}x{} instead of an error",
            frame.width(),
            frame.height()
        ),
    }
    // Even with the explicit fallback flag, a minimized window must not be
    // faked via a desktop crop.
    match backend.capture_window_by_hwnd(
        handle,
        WindowCaptureOptions {
            mode: WindowCaptureMode::ClientArea,
            allow_desktop_fallback: true,
        },
    ) {
        Err(error) => note(&format!("minimized fallback error: {error}")),
        Ok(frame) => panic!(
            "minimized capture with fallback returned {}x{} instead of an error",
            frame.width(),
            frame.height()
        ),
    }
    window.restore();

    // DXGI and GDI must not pretend to capture windows.
    let mut dxgi = DxgiBackend::new();
    dxgi.initialize().expect("DXGI initialize");
    assert!(matches!(
        dxgi.capture_window_by_hwnd(handle, client_options),
        Err(Error::NotSupported { .. })
    ));
    let mut gdi = GdiBackend::new();
    gdi.initialize().expect("GDI initialize");
    assert!(matches!(
        gdi.capture_window(window.id(), client_options),
        Err(Error::NotSupported { .. })
    ));

    // Close the window: the handle becomes invalid.
    window.close();
    thread::sleep(Duration::from_millis(300));
    match backend.capture_window_by_hwnd(handle, client_options) {
        Err(Error::WindowNotFound { .. }) => {}
        other => panic!(
            "expected WindowNotFound for a closed window, got {:?}",
            other.map(|_| "ok")
        ),
    }
    // A never-valid handle must also fail clearly.
    match backend.capture_window_by_hwnd(WindowHandle::new(0xDEAD_BEEF), client_options) {
        Err(Error::WindowNotFound { .. }) => {}
        other => panic!(
            "expected WindowNotFound for an invalid HWND, got {:?}",
            other.map(|_| "ok")
        ),
    }
}

// ------------------------------------------------------------------ occlusion

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t8_occlusion_behavior() {
    let target = TestWindow::new(&unique_title("occluded"), 180, 200, 700, 520);
    thread::sleep(Duration::from_millis(300));
    // The occluder is created after the target and covers it completely.
    let occluder = TestWindow::occluder(&unique_title("occluder"), 180, 200, 700, 520);
    thread::sleep(Duration::from_millis(500));

    let mut wgc = WgcBackend::new();
    wgc.initialize().expect("WGC initialize");
    let client_options = WindowCaptureOptions {
        mode: WindowCaptureMode::ClientArea,
        ..Default::default()
    };
    let captured = wgc
        .capture_window_by_hwnd(target.handle(), client_options)
        .expect("WGC capture of an occluded window");
    assert_frame_basics(&captured, "wgc_window_occluded");
    assert_color_near(&captured, 70, 50, MARKER_RED, 3, "occluded marker");
    assert_color_near(&captured, 200, 100, BG_GREEN, 3, "occluded background");
    note("occluded window: WGC captured the window surface (red marker present)");
    save_frame(
        "wgc_window_occluded",
        &captured,
        "occlusion: target covered by a later top-level window",
    );

    // A desktop capture of the same area must show the occluder instead.
    let (client_x, client_y) = target.client_origin();
    let (client_w, client_h) = target.client_size();
    let desktop_region = Rect::virtual_desktop(client_x, client_y, client_w, client_h);
    let mut gdi = GdiBackend::new();
    gdi.initialize().expect("GDI initialize");
    let desktop = gdi
        .capture_region(desktop_region)
        .expect("GDI desktop region capture");
    assert_eq!(desktop.capture_source(), CaptureSource::MonitorOutput);
    // (200,100) in target-client coordinates shows the occluder's orange.
    assert_color_near(&desktop, 200, 100, BG_ORANGE, 3, "occluder in desktop capture");
    assert_ne!(
        pixel(&desktop, 70, 50),
        pixel(&captured, 70, 50),
        "desktop capture should differ from the independent window capture"
    );
    note("occluded window: GDI desktop capture shows the occluder, as expected");
    save_frame(
        "gdi_desktop_occluded",
        &desktop,
        "occlusion: desktop region over the covered target",
    );

    drop(occluder);
}

// ------------------------------------------------------------------ manager

#[test]
#[ignore = "requires an interactive desktop session (Session 1); see module docs"]
fn t9_backend_selection() {
    let mut capture = screenshot_windows::WindowsCapture::new_auto().expect("auto backend");
    assert_eq!(
        capture.backend_kind(),
        screenshot_windows::BackendKind::Wgc,
        "WGC should be the primary backend in an interactive session"
    );
    assert_eq!(capture.name(), "wgc");
    let capabilities = capture.capabilities();
    assert!(capabilities.window_capture_full);
    assert!(capabilities.window_capture_client);
    let monitors = capture.enumerate_monitors().expect("monitors");
    let primary = monitors.iter().find(|m| m.is_primary).expect("primary");
    let frame = capture.capture_screen(primary.id).expect("auto capture");
    assert_frame_basics(&frame, "auto_selected_screen");
    note(&format!(
        "auto-selected backend: {} ({}x{})",
        capture.backend_kind(),
        frame.width(),
        frame.height()
    ));
}
