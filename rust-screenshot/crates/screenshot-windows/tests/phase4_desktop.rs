//! Phase 4 real-desktop tests: persistent capture session, bounded mailbox,
//! performance tracking, and display-topology recovery.
//!
//! These tests require an interactive desktop session (the console user's
//! interactive logon token) and are `#[ignore]` so that a normal
//! `cargo test -p screenshot-windows` never substitutes a non-interactive
//! environment. Run them explicitly:
//!
//! ```text
//! cargo test -p screenshot-windows --test phase4_desktop -- --ignored --nocapture --test-threads=1 p4t
//! cargo test -p screenshot-windows --test phase4_desktop -- --ignored --nocapture --test-threads=1 p4_continuous
//! ```
//!
//! Results and logs are written to `results/phase4/`.

use screenshot_core::{Error, MonitorId};
use screenshot_feedback::{
    CaptureSession, CaptureSessionConfig, MailboxConfig, ProcessSample, ProcessSampler,
    SessionState, SessionTarget, StopReason,
};
use screenshot_windows::display::enumerate_monitors;
use screenshot_windows::dpi::ensure_per_monitor_v2;
use screenshot_windows::{BackendKind, WindowsCapture};
use std::fs::{self, File, OpenOptions};
use std::io::{BufWriter, Write};
use std::path::PathBuf;
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use windows::core::PCWSTR;
use windows::Win32::Foundation::FILETIME;
use windows::Win32::Graphics::Gdi::{
    ChangeDisplaySettingsExW, EnumDisplaySettingsW, CDS_TYPE, DEVMODEW, DEVMODE_FIELD_FLAGS,
    DISP_CHANGE_SUCCESSFUL, DM_BITSPERPEL, DM_DISPLAYFREQUENCY, DM_PELSHEIGHT, DM_PELSWIDTH,
    ENUM_CURRENT_SETTINGS, ENUM_DISPLAY_SETTINGS_MODE,
};
use windows::Win32::System::Power::{
    SetThreadExecutionState, ES_CONTINUOUS, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED,
    EXECUTION_STATE,
};
use windows::Win32::System::ProcessStatus::{
    GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS, PROCESS_MEMORY_COUNTERS_EX,
};
use windows::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes};
use windows::Win32::Foundation::{
    ERROR_CLASS_ALREADY_EXISTS, GetLastError, HINSTANCE, HWND, LPARAM, LRESULT, WPARAM,
};
use windows::Win32::Graphics::Gdi::{HBRUSH, UpdateWindow};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DispatchMessageW, LoadCursorW, MoveWindow,
    PeekMessageW, PostMessageW, PostQuitMessage, RegisterClassW, ShowWindow, TranslateMessage,
    CS_HREDRAW, CS_VREDRAW, IDC_ARROW, MSG, PM_REMOVE, SW_SHOW, WM_CLOSE, WM_DESTROY, WM_QUIT,
    WINDOW_EX_STYLE, WNDCLASSW, WS_OVERLAPPEDWINDOW, WS_VISIBLE,
};

// ------------------------------------------------------------------ reporting

fn results_dir() -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("results")
        .join("phase4");
    fs::create_dir_all(&dir).expect("create results/phase4");
    dir
}

fn note(message: &str) {
    println!("[phase4] {message}");
}

fn append_notes(line: &str) {
    let path = results_dir().join("real_test_notes.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

fn prepare() {
    ensure_per_monitor_v2().expect("Per-Monitor-V2 DPI awareness");
    screenshot_windows::winerror::has_interactive_token().then_some(()).expect(
        "the test must run with an interactive logon token (scheduled task, LogonType Interactive)",
    );
}

fn base_config(target: SessionTarget) -> CaptureSessionConfig {
    CaptureSessionConfig {
        target,
        target_fps: 30,
        frame_wait: Duration::from_millis(5),
        mailbox: MailboxConfig::default(),
        max_consecutive_errors: 20,
        error_backoff: Duration::from_millis(25),
        process_sample_interval: Duration::from_secs(1),
    }
}

fn wait_until(mut predicate: impl FnMut() -> bool, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if predicate() {
            return true;
        }
        thread::sleep(Duration::from_millis(10));
    }
    predicate()
}

// ------------------------------------------------------------ process sampling

fn filetime_to_u64(value: FILETIME) -> u64 {
    (u64::from(value.dwHighDateTime) << 32) | u64::from(value.dwLowDateTime)
}

fn process_cpu_time_100ns() -> Result<u64, String> {
    unsafe {
        let mut creation = FILETIME::default();
        let mut exit = FILETIME::default();
        let mut kernel = FILETIME::default();
        let mut user = FILETIME::default();
        GetProcessTimes(
            GetCurrentProcess(),
            &mut creation,
            &mut exit,
            &mut kernel,
            &mut user,
        )
        .map_err(|error| format!("GetProcessTimes failed: {error}"))?;
        Ok(filetime_to_u64(kernel) + filetime_to_u64(user))
    }
}

fn process_memory() -> Result<(u64, u64), String> {
    unsafe {
        let mut counters = PROCESS_MEMORY_COUNTERS_EX::default();
        counters.cb = std::mem::size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32;
        GetProcessMemoryInfo(
            GetCurrentProcess(),
            &mut counters as *mut _ as *mut PROCESS_MEMORY_COUNTERS,
            counters.cb,
        )
        .map_err(|error| format!("GetProcessMemoryInfo failed: {error}"))?;
        Ok((counters.PrivateUsage as u64, counters.WorkingSetSize as u64))
    }
}

struct WindowsProcessSampler {
    last: Option<(Instant, u64)>,
}

impl WindowsProcessSampler {
    fn new() -> Self {
        Self { last: None }
    }
}

impl ProcessSampler for WindowsProcessSampler {
    fn sample(&mut self) -> Result<ProcessSample, Error> {
        let cpu_100ns = process_cpu_time_100ns().map_err(|detail| {
            Error::operation_failed("process_sampler", "GetProcessTimes", detail)
        })?;
        let (memory_bytes, _working_set) = process_memory().map_err(|detail| {
            Error::operation_failed("process_sampler", "GetProcessMemoryInfo", detail)
        })?;
        let now = Instant::now();
        let cpu_percent = match self.last {
            Some((previous_time, previous_cpu)) => {
                let wall = now.duration_since(previous_time).as_secs_f64();
                let delta = cpu_100ns.saturating_sub(previous_cpu) as f64 / 10_000_000.0;
                if wall > 0.0 {
                    delta / wall * 100.0
                } else {
                    0.0
                }
            }
            None => 0.0,
        };
        self.last = Some((now, cpu_100ns));
        Ok(ProcessSample {
            cpu_percent,
            memory_bytes,
        })
    }
}

/// Keeps the display and system awake while a long capture runs.
struct ExecutionStateGuard;

impl ExecutionStateGuard {
    fn new() -> Self {
        unsafe {
            SetThreadExecutionState(
                EXECUTION_STATE(
                    ES_CONTINUOUS.0 | ES_SYSTEM_REQUIRED.0 | ES_DISPLAY_REQUIRED.0,
                ),
            );
        }
        Self
    }
}

impl Drop for ExecutionStateGuard {
    fn drop(&mut self) {
        unsafe {
            SetThreadExecutionState(ES_CONTINUOUS);
        }
    }
}

// ------------------------------------------------------------ desktop activity

/// A visible window that can be moved to generate real desktop composition
/// changes. DXGI only delivers frames when the desktop changes, so a live DXGI
/// session on an otherwise static desktop needs real activity.
struct ActivityWindow {
    hwnd: isize,
    join: Option<thread::JoinHandle<()>>,
}

impl ActivityWindow {
    fn new(title: &str) -> Self {
        let title = title.to_string();
        let (sender, receiver) = std::sync::mpsc::channel::<Result<isize, String>>();
        let join = thread::spawn(move || unsafe {
            let class_name: Vec<u16> =
                "ScreenshotPhase4Activity\0".encode_utf16().collect();
            let wide_title: Vec<u16> =
                title.encode_utf16().chain(std::iter::once(0)).collect();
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
                lpfnWndProc: Some(activity_wndproc),
                cbClsExtra: 0,
                cbWndExtra: 0,
                hInstance: instance,
                hIcon: Default::default(),
                hCursor: LoadCursorW(None, IDC_ARROW).unwrap_or_default(),
                hbrBackground: HBRUSH::default(),
                lpszMenuName: PCWSTR::null(),
                lpszClassName: PCWSTR(class_name.as_ptr()),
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
                PCWSTR(class_name.as_ptr()),
                PCWSTR(wide_title.as_ptr()),
                WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                100,
                100,
                420,
                300,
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

            // Keep moving the window so the desktop composition changes
            // continuously while a DXGI duplication is starting.
            let mut x = 300;
            let mut last_move = Instant::now();
            loop {
                let mut message = MSG::default();
                while PeekMessageW(&mut message, None, 0, 0, PM_REMOVE).as_bool() {
                    if message.message == WM_QUIT {
                        return;
                    }
                    let _ = TranslateMessage(&message);
                    let _ = DispatchMessageW(&message);
                }
                if last_move.elapsed() >= Duration::from_millis(60) {
                    x = if x == 300 { 700 } else { 300 };
                    let _ = MoveWindow(hwnd, x, x, 420, 300, true);
                    last_move = Instant::now();
                }
                thread::sleep(Duration::from_millis(10));
            }
        });
        let hwnd = receiver
            .recv_timeout(Duration::from_secs(5))
            .expect("activity window thread did not start")
            .expect("activity window creation failed");
        Self {
            hwnd,
            join: Some(join),
        }
    }

    fn native(&self) -> HWND {
        HWND(self.hwnd as usize as *mut core::ffi::c_void)
    }

    fn close(&mut self) {
        if let Some(join) = self.join.take() {
            unsafe {
                let _ = PostMessageW(Some(self.native()), WM_CLOSE, WPARAM(0), LPARAM(0));
            }
            let _ = join.join();
        }
    }
}

impl Drop for ActivityWindow {
    fn drop(&mut self) {
        self.close();
    }
}

unsafe extern "system" fn activity_wndproc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    if message == WM_DESTROY {
        unsafe { PostQuitMessage(0) };
        return LRESULT(0);
    }
    unsafe { DefWindowProcW(hwnd, message, wparam, lparam) }
}

// --------------------------------------------------------- display mode tools

fn wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(std::iter::once(0)).collect()
}

fn current_mode(device: &[u16]) -> Option<DEVMODEW> {
    let mut mode = DEVMODEW::default();
    mode.dmSize = std::mem::size_of::<DEVMODEW>() as u16;
    let ok = unsafe {
        EnumDisplaySettingsW(
            PCWSTR(device.as_ptr()),
            ENUM_CURRENT_SETTINGS,
            &mut mode,
        )
    };
    ok.as_bool().then_some(mode)
}

fn available_modes(device: &[u16]) -> Vec<DEVMODEW> {
    let mut modes: Vec<DEVMODEW> = Vec::new();
    for index in 0..512u32 {
        let mut mode = DEVMODEW::default();
        mode.dmSize = std::mem::size_of::<DEVMODEW>() as u16;
        let ok = unsafe {
            EnumDisplaySettingsW(
                PCWSTR(device.as_ptr()),
                ENUM_DISPLAY_SETTINGS_MODE(index),
                &mut mode,
            )
        };
        if !ok.as_bool() {
            break;
        }
        if mode.dmBitsPerPel != 32
            || mode.dmPelsWidth < 1280
            || mode.dmPelsHeight < 720
        {
            continue;
        }
        if modes.iter().any(|existing| {
            existing.dmPelsWidth == mode.dmPelsWidth
                && existing.dmPelsHeight == mode.dmPelsHeight
                && existing.dmDisplayFrequency == mode.dmDisplayFrequency
        }) {
            continue;
        }
        modes.push(mode);
    }
    modes
}

fn normalized(mut mode: DEVMODEW) -> DEVMODEW {
    mode.dmFields = DEVMODE_FIELD_FLAGS(
        DM_PELSWIDTH.0 | DM_PELSHEIGHT.0 | DM_BITSPERPEL.0 | DM_DISPLAYFREQUENCY.0,
    );
    mode
}

fn apply_display_mode(device: &[u16], mode: &DEVMODEW) -> bool {
    let mode = normalized(*mode);
    let result = unsafe {
        ChangeDisplaySettingsExW(
            PCWSTR(device.as_ptr()),
            Some(&mode),
            None,
            CDS_TYPE(0),
            None,
        )
    };
    result == DISP_CHANGE_SUCCESSFUL
}

struct DisplayRestore {
    device: Vec<u16>,
    original: DEVMODEW,
    changed: bool,
}

impl DisplayRestore {
    fn new(device: Vec<u16>, original: DEVMODEW) -> Self {
        Self {
            device,
            original,
            changed: false,
        }
    }

    fn apply(&mut self, mode: &DEVMODEW) -> bool {
        if apply_display_mode(&self.device, mode) {
            self.changed = true;
            true
        } else {
            false
        }
    }

    fn restore(&mut self) -> bool {
        if !self.changed {
            return true;
        }
        if apply_display_mode(&self.device, &self.original) {
            self.changed = false;
            true
        } else {
            false
        }
    }
}

impl Drop for DisplayRestore {
    fn drop(&mut self) {
        if self.changed {
            let _ = self.restore();
        }
    }
}

fn wait_for_frame_width(session: &CaptureSession, width: u32, timeout: Duration) -> bool {
    wait_until(
        || {
            if let Some(record) = session.mailbox().latest() {
                if record.frame.width() == width {
                    return true;
                }
            }
            !session.is_running()
        },
        timeout,
    ) && session
        .mailbox()
        .latest()
        .map(|record| record.frame.width() == width)
        .unwrap_or(false)
}

// ---------------------------------------------------------------------- tests

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p4t1_session_lifecycle_and_mailbox_bounds() {
    prepare();
    note("p4t1: starting persistent session");
    let config = base_config(SessionTarget::PrimaryMonitor);
    let mut session =
        CaptureSession::start(config, || WindowsCapture::new_auto()).expect("session starts");

    assert!(session.is_running());
    assert!(
        wait_until(|| session.snapshot().performance.frames_captured >= 30, Duration::from_secs(10)),
        "session did not capture 30 frames within 10 s"
    );
    let snapshot = session.snapshot();
    assert!(matches!(snapshot.state, SessionState::Running { .. }));
    let backend = snapshot.backend.expect("backend name");
    assert_eq!(backend, "wgc", "default backend selection should be WGC");
    note(&format!(
        "p4t1: backend={backend} frames={} fps={:.1} mailbox={}/{} ({} bytes) native_sessions={}",
        snapshot.performance.frames_captured,
        snapshot.performance.fps,
        snapshot.mailbox.len,
        snapshot.mailbox.capacity,
        snapshot.mailbox.total_bytes,
        snapshot.performance.native_sessions_created
    ));

    let record = session.mailbox().latest().expect("latest frame");
    let monitor = enumerate_monitors()
        .expect("enumerate monitors")
        .into_iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary monitor");
    assert_eq!(record.frame.width(), monitor.width);
    assert_eq!(record.frame.height(), monitor.height);
    assert_eq!(record.frame.origin_x(), monitor.origin_x);
    assert_eq!(record.frame.origin_y(), monitor.origin_y);
    assert_eq!(record.monitor_id(), monitor.id);
    assert_eq!(
        record.region,
        screenshot_core::Rect::virtual_desktop(
            monitor.origin_x,
            monitor.origin_y,
            monitor.width,
            monitor.height
        )
    );
    assert_eq!(
        snapshot.performance.native_sessions_created, 1,
        "the WGC capture session must be reused across frames"
    );
    assert!(snapshot.mailbox.len <= snapshot.mailbox.capacity);
    assert!(snapshot.mailbox.total_bytes <= snapshot.mailbox.capacity * record.frame.data().len());

    let stopped = session.stop();
    assert_eq!(
        stopped.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        }
    );
    let first_id = record.frame_id();
    note(&format!(
        "p4t1: first observed frame_id={first_id} timestamp_ns={}",
        record.timestamp_ns()
    ));

    // Restart: a stopped session must be replaceable by a new one.
    let mut second =
        CaptureSession::start(base_config(SessionTarget::PrimaryMonitor), || {
            WindowsCapture::new_auto()
        })
        .expect("second session starts");
    assert!(
        wait_until(|| second.snapshot().performance.frames_captured >= 10, Duration::from_secs(10)),
        "second session did not capture 10 frames"
    );
    let second_snapshot = second.stop();
    assert_eq!(
        second_snapshot.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        }
    );
    note("p4t1: PASS");
    append_notes(&format!(
        "p4t1 PASS backend={backend} first_frame_id={first_id} frames={} native_sessions={} mailbox_cap={}",
        stopped.performance.frames_captured,
        stopped.performance.native_sessions_created,
        stopped.mailbox.capacity
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p4t2_performance_metrics() {
    prepare();
    note("p4t2: recording performance metrics for 5 s");
    let mut session = CaptureSession::start_with_sampler(
        base_config(SessionTarget::PrimaryMonitor),
        || WindowsCapture::new_auto(),
        Some(Box::new(WindowsProcessSampler::new())),
    )
    .expect("session starts");
    thread::sleep(Duration::from_secs(5));
    let snapshot = session.stop();

    assert_eq!(
        snapshot.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        }
    );
    let perf = &snapshot.performance;
    assert!(perf.frames_captured >= 30, "too few frames: {}", perf.frames_captured);
    assert!(perf.fps > 0.0);
    assert_eq!(perf.frame_wait_ns.count, perf.frames_captured);
    assert_eq!(perf.capture_latency_ns.count, perf.frames_captured);
    assert_eq!(perf.buffer_copy_ns.count, perf.frames_captured);
    assert!(perf.capture_latency_ns.median >= perf.capture_latency_ns.min);
    assert!(perf.capture_latency_ns.p95 >= perf.capture_latency_ns.median);
    assert!(perf.capture_latency_ns.p99 >= perf.capture_latency_ns.p95);
    assert!(perf.buffer_copy_ns.max > 0.0, "no buffer-copy time was recorded");
    assert!(perf.frame_wait_ns.max > 0.0, "no frame-wait time was recorded");
    assert!(perf.frame_wait_configured);
    assert_eq!(perf.native_sessions_created, 1);
    assert_eq!(snapshot.mailbox.overwritten, perf.frames_overwritten);
    assert_eq!(perf.capture_errors, 0);

    let cpu = perf.cpu_percent.expect("CPU samples");
    let memory = perf.memory_bytes.expect("memory samples");
    assert!(cpu.count >= 2, "too few CPU samples: {}", cpu.count);
    assert!(memory.count >= 2, "too few memory samples: {}", memory.count);
    assert!(cpu.max >= 0.0);
    assert!(memory.max > 0.0);

    note(&format!(
        "p4t2: frames={} fps={:.2} wait p50={:.3}ms p95={:.3}ms p99={:.3}ms",
        perf.frames_captured,
        perf.fps,
        perf.frame_wait_ns.median / 1e6,
        perf.frame_wait_ns.p95 / 1e6,
        perf.frame_wait_ns.p99 / 1e6
    ));
    note(&format!(
        "p4t2: latency p50={:.3}ms p95={:.3}ms p99={:.3}ms copy max={:.3}ms cpu avg={:.2}% mem max={:.1}MiB",
        perf.capture_latency_ns.median / 1e6,
        perf.capture_latency_ns.p95 / 1e6,
        perf.capture_latency_ns.p99 / 1e6,
        perf.buffer_copy_ns.max / 1e6,
        cpu.avg,
        memory.max / (1024.0 * 1024.0)
    ));
    note(&format!(
        "p4t2: fresh={} repeated={} overwritten={} errors={} native_sessions={}",
        perf.fresh_frames,
        perf.frames_captured - perf.fresh_frames,
        perf.frames_overwritten,
        perf.capture_errors,
        perf.native_sessions_created
    ));

    let path = results_dir().join("performance_metrics.txt");
    let mut file = File::create(path).expect("create performance_metrics.txt");
    writeln!(file, "backend={:?}", snapshot.backend).unwrap();
    writeln!(file, "frames_captured={}", perf.frames_captured).unwrap();
    writeln!(file, "fps={:.3}", perf.fps).unwrap();
    writeln!(file, "native_sessions_created={}", perf.native_sessions_created).unwrap();
    writeln!(file, "fresh_frames={}", perf.fresh_frames).unwrap();
    writeln!(file, "frames_overwritten={}", perf.frames_overwritten).unwrap();
    writeln!(file, "capture_errors={}", perf.capture_errors).unwrap();
    writeln!(file, "frame_wait_ns={:?}", perf.frame_wait_ns).unwrap();
    writeln!(file, "capture_latency_ns={:?}", perf.capture_latency_ns).unwrap();
    writeln!(file, "buffer_copy_ns={:?}", perf.buffer_copy_ns).unwrap();
    writeln!(file, "cpu_percent={:?}", perf.cpu_percent).unwrap();
    writeln!(file, "memory_bytes={:?}", perf.memory_bytes).unwrap();
    drop(file);

    note("p4t2: PASS");
    append_notes(&format!(
        "p4t2 PASS frames={} fps={:.2} native_sessions={} cpu_samples={} mem_samples={}",
        perf.frames_captured, perf.fps, perf.native_sessions_created, cpu.count, memory.count
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p4t3_monitor_loss_clear_error() {
    prepare();
    note("p4t3: checking explicit-monitor and stale-monitor behavior");
    let monitors = enumerate_monitors().expect("enumerate monitors");
    let primary = monitors.iter().find(|m| m.is_primary).expect("primary");

    let mut valid = CaptureSession::start(
        base_config(SessionTarget::Monitor(primary.id)),
        || WindowsCapture::new_auto(),
    )
    .expect("explicit current monitor starts");
    assert!(
        wait_until(|| valid.snapshot().performance.frames_captured >= 10, Duration::from_secs(10)),
        "explicit monitor session captured too few frames"
    );
    let valid_snapshot = valid.stop();
    assert_eq!(valid_snapshot.performance.capture_errors, 0);

    let stale = MonitorId::new(0xDEAD_BEEF);
    match CaptureSession::start(
        base_config(SessionTarget::Monitor(stale)),
        || WindowsCapture::new_auto(),
    ) {
        Err(Error::MonitorNotFound { detail }) => {
            note(&format!("p4t3: stale monitor rejected: {detail}"));
        }
        other => panic!(
            "expected MonitorNotFound for a stale monitor, got {:?}",
            other.map(|_| "session")
        ),
    }

    note("p4t3: PASS");
    append_notes(&format!(
        "p4t3 PASS explicit_monitor_frames={} stale_monitor=MonitorNotFound",
        valid_snapshot.performance.frames_captured
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p4t4_resolution_change_recovery() {
    prepare();
    let monitors = enumerate_monitors().expect("enumerate monitors");
    let primary = monitors.iter().find(|m| m.is_primary).expect("primary");
    let device = wide(&primary.name);
    let original = match current_mode(&device) {
        Some(mode) => mode,
        None => {
            note("p4t4: NOT VERIFIED - EnumDisplaySettings returned no current mode");
            append_notes("p4t4 NOT VERIFIED current display mode unavailable");
            return;
        }
    };
    let modes = available_modes(&device);
    let target = modes
        .iter()
        .find(|mode| {
            mode.dmPelsWidth == 1920
                && mode.dmPelsHeight == 1080
                && (mode.dmDisplayFrequency == 60 || mode.dmDisplayFrequency == 0)
        })
        .or_else(|| {
            modes
                .iter()
                .find(|mode| mode.dmPelsWidth == 1920 && mode.dmPelsHeight == 1080)
        })
        .or_else(|| {
            modes
                .iter()
                .filter(|mode| {
                    mode.dmPelsWidth != original.dmPelsWidth
                        || mode.dmPelsHeight != original.dmPelsHeight
                })
                .max_by_key(|mode| u64::from(mode.dmPelsWidth) * u64::from(mode.dmPelsHeight))
        })
        .copied();
    let Some(target) = target else {
        note("p4t4: NOT VERIFIED - no alternate display mode is available");
        append_notes("p4t4 NOT VERIFIED no alternate display mode");
        return;
    };
    if target.dmPelsWidth == original.dmPelsWidth && target.dmPelsHeight == original.dmPelsHeight {
        note("p4t4: NOT VERIFIED - only one display resolution is available");
        append_notes("p4t4 NOT VERIFIED only one resolution");
        return;
    }

    note(&format!(
        "p4t4: {}x{} -> {}x{} ({} Hz)",
        original.dmPelsWidth,
        original.dmPelsHeight,
        target.dmPelsWidth,
        target.dmPelsHeight,
        target.dmDisplayFrequency
    ));

    let mut config = base_config(SessionTarget::PrimaryMonitor);
    config.max_consecutive_errors = 40;
    config.error_backoff = Duration::from_millis(50);
    let mut session =
        CaptureSession::start(config, || WindowsCapture::new_auto()).expect("session starts");
    assert!(
        wait_until(|| session.snapshot().performance.frames_captured >= 10, Duration::from_secs(10)),
        "initial capture failed"
    );
    let original_width = session
        .mailbox()
        .latest()
        .expect("initial frame")
        .frame
        .width();
    assert_eq!(original_width, primary.width);

    let mut restore = DisplayRestore::new(device, original);
    if !restore.apply(&target) {
        note("p4t4: NOT VERIFIED - ChangeDisplaySettingsEx failed");
        append_notes("p4t4 NOT VERIFIED ChangeDisplaySettingsEx failed");
        let _ = session.stop();
        return;
    }

    let saw_new_width = wait_for_frame_width(&session, target.dmPelsWidth, Duration::from_secs(25));
    let after_change = session.snapshot();
    let topology_stats = format!(
        "state={:?} topology_events={} recoveries={} sessions={} errors={}",
        after_change.state,
        after_change.performance.topology_events,
        after_change.performance.recoveries,
        after_change.performance.native_sessions_created,
        after_change.performance.capture_errors
    );
    note(&format!("p4t4: after resolution change: {topology_stats}"));

    if let SessionState::Failed { error } = &after_change.state {
        let clear = matches!(
            error,
            Error::MonitorNotFound { .. }
                | Error::DisplayTopologyChanged { .. }
                | Error::OperationFailed { .. }
                | Error::DeviceLost { .. }
                | Error::Timeout { .. }
        );
        let restored = restore.restore();
        let final_snapshot = session.stop();
        assert!(clear, "session failed without a clear topology error: {error}");
        assert!(restored, "display mode restore failed");
        note(&format!(
            "p4t4: PASS (clear error after topology change: {error})"
        ));
        append_notes(&format!(
            "p4t4 PASS clear_error topology_events={} error={error}",
            final_snapshot.performance.topology_events
        ));
        return;
    }

    assert!(
        saw_new_width,
        "session neither produced a {}-wide frame nor failed clearly after the resolution change \
         ({topology_stats})",
        target.dmPelsWidth
    );

    let restored = restore.restore();
    assert!(restored, "display mode restore failed");
    let saw_original_width =
        wait_for_frame_width(&session, original.dmPelsWidth, Duration::from_secs(25));
    let final_snapshot = session.stop();
    assert!(
        saw_original_width,
        "session did not return to the original {} px width after restore ({:?})",
        original.dmPelsWidth, final_snapshot.state
    );
    assert!(
        matches!(final_snapshot.state, SessionState::Stopped { .. }),
        "session did not stay healthy across the topology round-trip: {:?}",
        final_snapshot.state
    );

    note(&format!(
        "p4t4: PASS recovered {}px -> {}px -> {}px, topology_events={} recoveries={}",
        original_width,
        target.dmPelsWidth,
        original.dmPelsWidth,
        final_snapshot.performance.topology_events,
        final_snapshot.performance.recoveries
    ));
    append_notes(&format!(
        "p4t4 PASS widths={}->{}->{} topology_events={} recoveries={} native_sessions={}",
        original_width,
        target.dmPelsWidth,
        original.dmPelsWidth,
        final_snapshot.performance.topology_events,
        final_snapshot.performance.recoveries,
        final_snapshot.performance.native_sessions_created
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p4_dxgi_live_session() {
    prepare();
    note("p4t5: DXGI persistent-session check");
    // DXGI only delivers on desktop change. A blank initialization frame on a
    // static desktop cannot be replaced, so move a real window to generate
    // compositor updates while the duplication starts. Also request the
    // display stay awake: a powered-down output stops duplication frames.
    let _awake = ExecutionStateGuard::new();
    thread::sleep(Duration::from_millis(1500));
    let _activity = ActivityWindow::new("Phase4 DXGI Activity");
    thread::sleep(Duration::from_millis(500));
    let mut session = CaptureSession::start(base_config(SessionTarget::PrimaryMonitor), || {
        WindowsCapture::new(&[BackendKind::Dxgi])
    })
    .expect("DXGI session starts");

    let deadline = Instant::now() + Duration::from_secs(15);
    while Instant::now() < deadline && session.snapshot().performance.frames_captured < 30 {
        if matches!(session.snapshot().state, SessionState::Failed { .. }) {
            break;
        }
        thread::sleep(Duration::from_millis(60));
    }
    let after_motion = session.snapshot();
    assert!(
        after_motion.performance.frames_captured >= 30,
        "DXGI session captured too few frames: state={:?} backend={:?} frames={} errors={} \
         topology_events={} recoveries={} native_sessions={} last_error={:?}",
        after_motion.state,
        after_motion.backend,
        after_motion.performance.frames_captured,
        after_motion.performance.capture_errors,
        after_motion.performance.topology_events,
        after_motion.performance.recoveries,
        after_motion.performance.native_sessions_created,
        after_motion.last_error
    );

    // Stop moving the window. The duplication cache must keep serving the
    // newest delivered pixels at the requested rate.
    let frames_before_idle = session.snapshot().performance.frames_captured;
    thread::sleep(Duration::from_secs(2));
    let after_idle = session.snapshot();
    assert!(
        after_idle.performance.frames_captured > frames_before_idle + 10,
        "DXGI live session stalled without desktop changes: {} -> {} frames",
        frames_before_idle,
        after_idle.performance.frames_captured
    );
    let snapshot = session.snapshot();
    assert_eq!(snapshot.backend, Some("dxgi"));
    assert!(matches!(snapshot.state, SessionState::Running { .. }));
    assert_eq!(
        snapshot.performance.native_sessions_created, 1,
        "the DXGI duplication must be reused across frames"
    );
    assert!(snapshot.performance.frames_captured >= 30);
    assert!(snapshot.mailbox.len <= snapshot.mailbox.capacity);
    assert!(snapshot.performance.frame_wait_ns.count == snapshot.performance.frames_captured);

    let record = session.mailbox().latest().expect("DXGI frame");
    let monitor = enumerate_monitors()
        .expect("enumerate monitors")
        .into_iter()
        .find(|monitor| monitor.is_primary)
        .expect("primary monitor");
    assert_eq!(record.frame.width(), monitor.width);
    assert_eq!(record.frame.height(), monitor.height);

    let final_snapshot = session.stop();
    assert_eq!(
        final_snapshot.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        }
    );
    note(&format!(
        "p4t5: PASS backend=dxgi frames={} native_sessions={} fps={:.2}",
        final_snapshot.performance.frames_captured,
        final_snapshot.performance.native_sessions_created,
        final_snapshot.performance.fps
    ));
    append_notes(&format!(
        "p4t5 PASS backend=dxgi frames={} native_sessions={}",
        final_snapshot.performance.frames_captured,
        final_snapshot.performance.native_sessions_created
    ));
}

#[derive(Clone, Copy)]
struct LeakSample {
    elapsed_s: f64,
    private_bytes: u64,
    working_set_bytes: u64,
    mailbox_len: usize,
    mailbox_bytes: usize,
    published: u64,
    overwritten: u64,
    capture_errors: u64,
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1); runs for 30 minutes"]
fn p4_continuous_capture_30min() {
    prepare();
    let seconds: u64 = std::env::var("PHASE4_CONTINUOUS_SECONDS")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(1800);
    assert!(seconds >= 60, "continuous test duration must be at least 60 s");
    let results = results_dir();
    let progress_path = results.join("continuous_progress.log");
    let _ = fs::remove_file(&progress_path);
    let progress_file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&progress_path)
        .expect("create progress log");
    let mut progress = BufWriter::new(progress_file);

    let _awake = ExecutionStateGuard::new();
    note(&format!(
        "p4_continuous: starting {seconds} s run (target 30 fps, mailbox capacity 3)"
    ));

    let mut session = CaptureSession::start_with_sampler(
        base_config(SessionTarget::PrimaryMonitor),
        || WindowsCapture::new_auto(),
        Some(Box::new(WindowsProcessSampler::new())),
    )
    .expect("session starts");
    let mailbox = Arc::clone(session.mailbox());
    let start = Instant::now();
    let mut last_sample = Instant::now();
    let mut last_minute = Instant::now();
    let mut last_minute_published = 0u64;
    let mut minute_fps: Vec<(f64, f64)> = Vec::new();
    let mut samples: Vec<LeakSample> = Vec::new();
    let mut last_frame_id = 0u64;
    let mut max_frame_bytes = 0usize;
    let mut max_mailbox_len = 0usize;
    let mut max_mailbox_bytes = 0usize;
    let mut consume_count = 0u64;

    while start.elapsed() < Duration::from_secs(seconds) {
        thread::sleep(Duration::from_millis(500));

        // Deliberately slow consumer: one read per loop.
        if let Some(record) = mailbox.latest() {
            assert!(
                record.frame_id() >= last_frame_id,
                "frame ids went backwards: {} < {}",
                record.frame_id(),
                last_frame_id
            );
            last_frame_id = record.frame_id();
            max_frame_bytes = max_frame_bytes.max(record.frame.data().len());
            consume_count += 1;
        }

        if last_sample.elapsed() >= Duration::from_secs(30) {
            last_sample = Instant::now();
            let snapshot = session.snapshot();
            let (private_bytes, working_set_bytes) =
                process_memory().unwrap_or((0, 0));
            assert!(
                snapshot.mailbox.len <= snapshot.mailbox.capacity,
                "mailbox exceeded its capacity: {} > {}",
                snapshot.mailbox.len,
                snapshot.mailbox.capacity
            );
            assert!(
                max_frame_bytes == 0
                    || snapshot.mailbox.total_bytes <= snapshot.mailbox.capacity * max_frame_bytes,
                "mailbox bytes exceed capacity * frame size"
            );
            max_mailbox_len = max_mailbox_len.max(snapshot.mailbox.len);
            max_mailbox_bytes = max_mailbox_bytes.max(snapshot.mailbox.total_bytes);

            let sample = LeakSample {
                elapsed_s: start.elapsed().as_secs_f64(),
                private_bytes,
                working_set_bytes,
                mailbox_len: snapshot.mailbox.len,
                mailbox_bytes: snapshot.mailbox.total_bytes,
                published: snapshot.performance.frames_published,
                overwritten: snapshot.performance.frames_overwritten,
                capture_errors: snapshot.performance.capture_errors,
            };
            samples.push(sample);
            let line = format!(
                "elapsed_s={:.1} fps_total={:.2} published={} overwritten={} errors={} \
                 mailbox_len={} mailbox_bytes={} private_mib={:.2} working_set_mib={:.2} \
                 native_sessions={} backend={:?} state={:?}\n",
                sample.elapsed_s,
                snapshot.performance.fps,
                sample.published,
                sample.overwritten,
                sample.capture_errors,
                sample.mailbox_len,
                sample.mailbox_bytes,
                private_bytes as f64 / (1024.0 * 1024.0),
                working_set_bytes as f64 / (1024.0 * 1024.0),
                snapshot.performance.native_sessions_created,
                snapshot.backend,
                snapshot.state
            );
            progress.write_all(line.as_bytes()).expect("write progress");
            progress.flush().expect("flush progress");
            print!("[phase4] p4_continuous: {line}");

            if matches!(snapshot.state, SessionState::Failed { .. }) {
                note("p4_continuous: session failed during the run; stopping early");
                break;
            }
        }

        if last_minute.elapsed() >= Duration::from_secs(60) {
            let published = session.snapshot().performance.frames_published;
            let window_seconds = last_minute.elapsed().as_secs_f64();
            let fps = (published.saturating_sub(last_minute_published)) as f64 / window_seconds;
            minute_fps.push((start.elapsed().as_secs_f64(), fps));
            last_minute_published = published;
            last_minute = Instant::now();
            let line = format!(
                "minute_fps at {:.0}s: {:.2}\n",
                start.elapsed().as_secs_f64(),
                fps
            );
            progress.write_all(line.as_bytes()).expect("write fps");
            progress.flush().expect("flush fps");
            print!("[phase4] p4_continuous: {line}");
        }
    }

    let final_snapshot = session.stop();
    progress.flush().expect("flush progress");
    drop(progress);

    let perf = &final_snapshot.performance;
    note(&format!(
        "p4_continuous: finished state={:?} frames={} fps={:.2} fresh={} overwritten={} errors={} \
         topology_events={} recoveries={} native_sessions={}",
        final_snapshot.state,
        perf.frames_captured,
        perf.fps,
        perf.fresh_frames,
        perf.frames_overwritten,
        perf.capture_errors,
        perf.topology_events,
        perf.recoveries,
        perf.native_sessions_created
    ));

    // Summary written before assertions so even a failing run has evidence.
    let mut summary = File::create(results.join("continuous_summary.txt"))
        .expect("create continuous_summary.txt");
    writeln!(summary, "requested_seconds={seconds}").unwrap();
    writeln!(summary, "actual_elapsed_s={:.3}", perf.elapsed.as_secs_f64()).unwrap();
    writeln!(summary, "backend={:?}", final_snapshot.backend).unwrap();
    writeln!(summary, "state={:?}", final_snapshot.state).unwrap();
    writeln!(summary, "frames_captured={}", perf.frames_captured).unwrap();
    writeln!(summary, "fps_avg={:.3}", perf.fps).unwrap();
    writeln!(summary, "fresh_frames={}", perf.fresh_frames).unwrap();
    writeln!(summary, "frames_overwritten={}", perf.frames_overwritten).unwrap();
    writeln!(summary, "capture_errors={}", perf.capture_errors).unwrap();
    writeln!(summary, "topology_events={}", perf.topology_events).unwrap();
    writeln!(summary, "recoveries={}", perf.recoveries).unwrap();
    writeln!(summary, "native_sessions_created={}", perf.native_sessions_created).unwrap();
    writeln!(summary, "mailbox_capacity={}", final_snapshot.mailbox.capacity).unwrap();
    writeln!(summary, "mailbox_max_len={max_mailbox_len}").unwrap();
    writeln!(summary, "mailbox_max_bytes={max_mailbox_bytes}").unwrap();
    writeln!(summary, "max_frame_bytes={max_frame_bytes}").unwrap();
    writeln!(summary, "consumer_reads={consume_count}").unwrap();
    writeln!(summary, "frame_wait_ns={:?}", perf.frame_wait_ns).unwrap();
    writeln!(summary, "capture_latency_ns={:?}", perf.capture_latency_ns).unwrap();
    writeln!(summary, "buffer_copy_ns={:?}", perf.buffer_copy_ns).unwrap();
    writeln!(summary, "cpu_percent={:?}", perf.cpu_percent).unwrap();
    writeln!(summary, "memory_bytes={:?}", perf.memory_bytes).unwrap();
    for (minute, fps) in &minute_fps {
        writeln!(summary, "minute_window at {minute:.0}s fps={fps:.3}").unwrap();
    }
    drop(summary);

    let mut csv = File::create(results.join("continuous_samples.csv")).expect("create csv");
    writeln!(
        csv,
        "elapsed_s,private_bytes,working_set_bytes,mailbox_len,mailbox_bytes,published,overwritten,capture_errors"
    )
    .unwrap();
    for sample in &samples {
        writeln!(
            csv,
            "{:.1},{},{},{},{},{},{},{}",
            sample.elapsed_s,
            sample.private_bytes,
            sample.working_set_bytes,
            sample.mailbox_len,
            sample.mailbox_bytes,
            sample.published,
            sample.overwritten,
            sample.capture_errors
        )
        .unwrap();
    }
    drop(csv);

    assert_eq!(
        final_snapshot.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        },
        "continuous session did not stop cleanly"
    );
    assert!(
        perf.elapsed >= Duration::from_secs(seconds.saturating_sub(5)),
        "run finished too early: {:?} < {seconds}s",
        perf.elapsed
    );
    assert!(
        perf.frames_captured >= seconds * 10,
        "average frame rate was below 10 fps: {} frames in {seconds}s",
        perf.frames_captured
    );
    assert!(
        perf.native_sessions_created <= 1 + perf.topology_events,
        "native capture sessions were recreated without topology changes: {} (events {})",
        perf.native_sessions_created,
        perf.topology_events
    );
    assert!(final_snapshot.mailbox.len <= final_snapshot.mailbox.capacity);
    if max_frame_bytes > 0 {
        assert!(
            max_mailbox_bytes <= final_snapshot.mailbox.capacity * max_frame_bytes,
            "mailbox retained more bytes than the hard bound"
        );
    }
    assert!(
        perf.frames_overwritten > 0,
        "the slow consumer should have caused overwrites, not a backlog"
    );
    assert_eq!(
        final_snapshot.mailbox.overwritten,
        perf.frames_overwritten,
        "mailbox and tracker overwrite counts disagree"
    );

    // Steady-state FPS: ignore the first minute (warm-up).
    if minute_fps.len() >= 3 {
        let steady: Vec<f64> = minute_fps.iter().skip(1).map(|(_, fps)| *fps).collect();
        let min_fps = steady.iter().copied().fold(f64::INFINITY, f64::min);
        let max_fps = steady.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        note(&format!(
            "p4_continuous: steady per-minute fps min={min_fps:.2} max={max_fps:.2}"
        ));
        assert!(
            min_fps >= 15.0,
            "steady-state frame rate dropped below 15 fps: {min_fps:.2}"
        );
        assert!(
            max_fps <= 60.0,
            "steady-state frame rate exceeded 60 fps for a 30 fps target: {max_fps:.2}"
        );
    }

    // Memory: first 2 minutes are warm-up.
    if seconds >= 600 {
        let steady: Vec<&LeakSample> = samples
            .iter()
            .filter(|sample| sample.elapsed_s >= 120.0)
            .collect();
        assert!(
            steady.len() >= 3,
            "not enough memory samples after warm-up: {}",
            steady.len()
        );
        let baseline = steady[0].private_bytes;
        let end = steady[steady.len() - 1].private_bytes;
        let max = steady.iter().map(|sample| sample.private_bytes).max().unwrap_or(0);
        let growth_limit = 64 * 1024 * 1024u64;
        let peak_limit = 96 * 1024 * 1024u64;
        note(&format!(
            "p4_continuous: private bytes baseline={:.1}MiB end={:.1}MiB max={:.1}MiB growth={:.1}MiB peak={:.1}MiB",
            baseline as f64 / (1024.0 * 1024.0),
            end as f64 / (1024.0 * 1024.0),
            max as f64 / (1024.0 * 1024.0),
            end.saturating_sub(baseline) as f64 / (1024.0 * 1024.0),
            max.saturating_sub(baseline) as f64 / (1024.0 * 1024.0)
        ));
        assert!(
            end.saturating_sub(baseline) <= growth_limit,
            "private memory grew by more than 64 MiB after warm-up"
        );
        assert!(
            max.saturating_sub(baseline) <= peak_limit,
            "peak private memory exceeded the warm-up baseline by more than 96 MiB"
        );
    }

    note("p4_continuous: PASS");
    append_notes(&format!(
        "p4_continuous PASS seconds={seconds} frames={} fps={:.2} native_sessions={} mailbox_max_len={} mailbox_max_bytes={} overwritten={}",
        perf.frames_captured,
        perf.fps,
        perf.native_sessions_created,
        max_mailbox_len,
        max_mailbox_bytes,
        perf.frames_overwritten
    ));
}
