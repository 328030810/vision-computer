//! Phase 5 real-desktop tests: action-completion screenshot feedback.
//!
//! These tests create a real Win32 window, inject real mouse and keyboard
//! input with `SendInput`, capture the real desktop continuously with WGC, and
//! verify that each action returns a frame strictly newer than the frame
//! current at action completion. They require the console user's interactive
//! logon token and are `#[ignore]` so a normal test run never substitutes a
//! non-interactive environment.
//!
//! ```text
//! cargo test -p screenshot-windows --test phase5_desktop -- --ignored --nocapture --test-threads=1 p5t
//! ```
//!
//! Results are written to `results/phase5/`.

use screenshot_core::{CaptureSource, Frame, PixelFormat, Rect};
use screenshot_feedback::{
    compare_frames, ActionCompleted, ActionFailed, ActionFeedback, ActionFeedbackConfig,
    ActionFeedbackSession, ActionId, ActionKind, BaselineBasis, CaptureSession,
    CaptureSessionConfig, FeedbackError, FeedbackMode, FrameBaseline, FreshnessPolicy,
    MailboxConfig, SessionState, SessionTarget, StabilityConfig, StopReason,
};
use screenshot_windows::dpi::ensure_per_monitor_v2;
use screenshot_windows::WindowsCapture;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicI32, AtomicU32, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use windows::core::PCWSTR;
use windows::Win32::Foundation::{
    COLORREF, ERROR_CLASS_ALREADY_EXISTS, GetLastError, HINSTANCE, HWND, LPARAM, LRESULT, POINT,
    RECT, WPARAM,
};
use windows::Win32::Graphics::Gdi::{
    BeginPaint, ClientToScreen, CreateSolidBrush, DeleteObject, EndPaint, FillRect, HBRUSH, HDC,
    HGDIOBJ, InvalidateRect, PAINTSTRUCT,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    ReleaseCapture, SendInput, SetCapture, SetFocus, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE,
    KEYBDINPUT, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MOVE, MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_WHEEL, MOUSEINPUT,
    VIRTUAL_KEY,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, CS_HREDRAW, CS_VREDRAW, DefWindowProcW, DispatchMessageW, GetClientRect,
    GetForegroundWindow, GetMessageW, GetSystemMetrics, IDC_ARROW, KillTimer, LoadCursorW, MSG,
    PostMessageW, PostQuitMessage, RegisterClassW, SW_SHOW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SetTimer, SetWindowPos, ShowWindow, TranslateMessage,
    HWND_TOPMOST, SWP_SHOWWINDOW, WM_CHAR, WM_CLOSE, WM_DESTROY, WM_LBUTTONDOWN, WM_LBUTTONUP,
    WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_PAINT, WM_TIMER, WINDOW_EX_STYLE, WNDCLASSW,
    WS_OVERLAPPEDWINDOW, WS_VISIBLE,
};

// ------------------------------------------------------------------ reporting

fn results_dir() -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("results")
        .join("phase5");
    fs::create_dir_all(&dir).expect("create results/phase5");
    dir
}

fn note(message: &str) {
    println!("[phase5] {message}");
}

fn append_notes(line: &str) {
    let path = results_dir().join("real_test_notes.log");
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "{line}");
    }
}

fn prepare() {
    ensure_per_monitor_v2().expect("Per-Monitor-V2 DPI awareness");
    assert!(
        screenshot_windows::winerror::has_interactive_token(),
        "the test must run with an interactive logon token (scheduled task, \
         LogonType Interactive)"
    );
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

// --------------------------------------------------------------- test window

const CLICK_ZONE: (i32, i32, i32, i32) = (20, 20, 130, 90);
const TYPED_BAR: (i32, i32, i32, i32) = (180, 20, 440, 90);
const ANIM_ZONE: (i32, i32, i32, i32) = (20, 130, 130, 110);
const DRAG_AREA: (i32, i32, i32, i32) = (180, 130, 440, 170);
const SCROLL_AREA: (i32, i32, i32, i32) = (20, 320, 600, 140);

const BG: (u8, u8, u8) = (20, 20, 80);
const CLICK_ZONE_BG: (u8, u8, u8) = (55, 55, 55);
const TYPED_BAR_BG: (u8, u8, u8) = (35, 35, 35);
const DRAG_BG: (u8, u8, u8) = (30, 70, 90);
const SCROLL_BG: (u8, u8, u8) = (50, 50, 100);
const ANIMATION_PALETTE: [(u8, u8, u8); 12] = [
    (255, 0, 0),
    (0, 255, 0),
    (0, 0, 255),
    (255, 255, 0),
    (255, 0, 255),
    (0, 255, 255),
    (128, 0, 0),
    (0, 128, 0),
    (0, 0, 128),
    (128, 128, 0),
    (0, 128, 128),
    (128, 0, 128),
];

struct UiState {
    clicks: AtomicU32,
    typed: AtomicU32,
    drag_x: AtomicI32,
    drag_release: AtomicU32,
    scroll: AtomicI32,
    animation_frame: AtomicI32,
    drag_active: AtomicU32,
}

static UI: UiState = UiState {
    clicks: AtomicU32::new(0),
    typed: AtomicU32::new(0),
    drag_x: AtomicI32::new(200),
    drag_release: AtomicU32::new(0),
    scroll: AtomicI32::new(50),
    animation_frame: AtomicI32::new(0),
    drag_active: AtomicU32::new(0),
};

fn inside(zone: (i32, i32, i32, i32), x: i32, y: i32) -> bool {
    x >= zone.0 && x < zone.0 + zone.2 && y >= zone.1 && y < zone.1 + zone.3
}

unsafe fn fill(hdc: HDC, rect: RECT, rgb: (u8, u8, u8)) {
    let color = COLORREF(
        u32::from(rgb.0) | (u32::from(rgb.1) << 8) | (u32::from(rgb.2) << 16),
    );
    let brush = CreateSolidBrush(color);
    FillRect(hdc, &rect, brush);
    let _ = DeleteObject(HGDIOBJ(brush.0));
}

fn rect_of(zone: (i32, i32, i32, i32)) -> RECT {
    RECT {
        left: zone.0,
        top: zone.1,
        right: zone.0 + zone.2,
        bottom: zone.1 + zone.3,
    }
}

unsafe fn paint_client(hwnd: HWND, hdc: HDC) {
    let full = RECT {
        left: 0,
        top: 0,
        right: 16_384,
        bottom: 16_384,
    };
    fill(hdc, full, BG);

    // Click zone: color changes on every button release.
    let clicks = UI.clicks.load(Ordering::SeqCst);
    let click_color = if clicks == 0 {
        CLICK_ZONE_BG
    } else {
        (40, (120 + (clicks * 37) % 120) as u8, 40)
    };
    fill(hdc, rect_of(CLICK_ZONE), click_color);

    // Typed-content bar: grows by 40 physical pixels per WM_CHAR.
    fill(hdc, rect_of(TYPED_BAR), TYPED_BAR_BG);
    let typed = UI.typed.load(Ordering::SeqCst);
    let bar_width = (typed * 40).min(TYPED_BAR.2 as u32);
    if bar_width > 0 {
        fill(
            hdc,
            RECT {
                left: TYPED_BAR.0 + 4,
                top: TYPED_BAR.1 + 4,
                right: TYPED_BAR.0 + 4 + bar_width as i32,
                bottom: TYPED_BAR.1 + TYPED_BAR.3 - 4,
            },
            (230, 50, 50),
        );
    }

    // Drag area: square whose x follows the drag and whose shade changes on
    // button release.
    fill(hdc, rect_of(DRAG_AREA), DRAG_BG);
    let drag_x = UI.drag_x.load(Ordering::SeqCst).clamp(180, 560);
    let release = UI.drag_release.load(Ordering::SeqCst);
    let square = if release % 2 == 0 {
        (250, 180, 30)
    } else {
        (30, 200, 250)
    };
    fill(
        hdc,
        RECT {
            left: drag_x,
            top: 160,
            right: drag_x + 60,
            bottom: 220,
        },
        square,
    );

    // Scroll area: horizontal bar whose y follows the wheel.
    fill(hdc, rect_of(SCROLL_AREA), SCROLL_BG);
    let scroll = UI.scroll.load(Ordering::SeqCst).clamp(0, 100);
    fill(
        hdc,
        RECT {
            left: SCROLL_AREA.0 + 10,
            top: 340 + scroll,
            right: SCROLL_AREA.0 + SCROLL_AREA.2 - 10,
            bottom: 370 + scroll,
        },
        (40, 210, 210),
    );

    // Animation overlay: distinct color every 30 ms tick, covers the upper
    // half of the client area. When it stops, the base UI is repainted.
    let animation = UI.animation_frame.load(Ordering::SeqCst);
    if animation > 0 {
        let index = (animation - 1).rem_euclid(ANIMATION_PALETTE.len() as i32) as usize;
        fill(
            hdc,
            RECT {
                left: 20,
                top: 20,
                right: 620,
                bottom: 300,
            },
            ANIMATION_PALETTE[index],
        );
    }

    let _ = hwnd;
}

unsafe extern "system" fn test_wndproc(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let x = (lparam.0 & 0xFFFF) as u16 as i16 as i32;
    let y = ((lparam.0 >> 16) & 0xFFFF) as u16 as i16 as i32;

    match message {
        WM_PAINT => {
            let mut paint = PAINTSTRUCT::default();
            let hdc = unsafe { BeginPaint(hwnd, &mut paint) };
            unsafe { paint_client(hwnd, hdc) };
            let _ = unsafe { EndPaint(hwnd, &paint) };
            LRESULT(0)
        }
        WM_LBUTTONDOWN => {
            let _ = unsafe { SetFocus(Some(hwnd)) };
            unsafe {
                SetCapture(hwnd);
            }
            if inside(ANIM_ZONE, x, y) {
                if UI.animation_frame.swap(1, Ordering::SeqCst) == 0 {
                    unsafe {
                        SetTimer(Some(hwnd), 1, 30, None);
                    }
                }
            } else if inside(DRAG_AREA, x, y) {
                UI.drag_active.store(1, Ordering::SeqCst);
                UI.drag_x.store(x.clamp(180, 560), Ordering::SeqCst);
            }
            let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            LRESULT(0)
        }
        WM_MOUSEMOVE => {
            if wparam.0 & 0x0001 != 0
                && UI.drag_active.load(Ordering::SeqCst) == 1
                && inside(DRAG_AREA, x, y.max(DRAG_AREA.1))
            {
                UI.drag_x.store(x.clamp(180, 560), Ordering::SeqCst);
                let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            }
            LRESULT(0)
        }
        WM_LBUTTONUP => {
            let _ = unsafe { ReleaseCapture() };
            if inside(CLICK_ZONE, x, y) {
                UI.clicks.fetch_add(1, Ordering::SeqCst);
            }
            if UI.drag_active.swap(0, Ordering::SeqCst) == 1 {
                UI.drag_release.fetch_add(1, Ordering::SeqCst);
            }
            let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            LRESULT(0)
        }
        WM_CHAR => {
            UI.typed.fetch_add(1, Ordering::SeqCst);
            let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            LRESULT(0)
        }
        WM_MOUSEWHEEL => {
            let delta = ((wparam.0 >> 16) & 0xFFFF) as u16 as i16 as i32;
            let next = (UI.scroll.load(Ordering::SeqCst) + delta / 120 * 20).clamp(0, 100);
            UI.scroll.store(next, Ordering::SeqCst);
            let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            LRESULT(0)
        }
        WM_TIMER => {
            let frame = UI.animation_frame.load(Ordering::SeqCst);
            if frame > 0 {
                if frame >= ANIMATION_PALETTE.len() as i32 {
                    UI.animation_frame.store(0, Ordering::SeqCst);
                    let _ = unsafe { KillTimer(Some(hwnd), 1) };
                } else {
                    UI.animation_frame.store(frame + 1, Ordering::SeqCst);
                }
                let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            unsafe { PostQuitMessage(0) };
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, message, wparam, lparam) },
    }
}

struct TestWindow {
    hwnd: isize,
    join: Option<thread::JoinHandle<()>>,
}

impl TestWindow {
    fn new(title: &str, x: i32, y: i32, width: i32, height: i32) -> Self {
        let thread_title = title.to_string();
        let (sender, receiver) = std::sync::mpsc::channel::<Result<isize, String>>();
        let join = thread::spawn(move || unsafe {
            let class_name: Vec<u16> =
                "ScreenshotPhase5FeedbackWindow\0".encode_utf16().collect();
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
            // Keep the test window above other windows so injected clicks
            // reach it, and repaint it immediately.
            let _ = SetWindowPos(
                hwnd,
                Some(HWND_TOPMOST),
                x,
                y,
                width,
                height,
                SWP_SHOWWINDOW,
            );
            let _ = windows::Win32::Graphics::Gdi::UpdateWindow(hwnd);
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

    fn client_rect_vd(&self) -> Rect {
        unsafe {
            let mut rect = RECT::default();
            GetClientRect(self.native(), &mut rect).expect("GetClientRect");
            let mut origin = POINT { x: 0, y: 0 };
            assert!(ClientToScreen(self.native(), &mut origin).as_bool());
            Rect::virtual_desktop(
                origin.x,
                origin.y,
                (rect.right - rect.left).max(0) as u32,
                (rect.bottom - rect.top).max(0) as u32,
            )
        }
    }

    fn client_to_screen(&self, x: i32, y: i32) -> (i32, i32) {
        unsafe {
            let mut point = POINT { x, y };
            assert!(ClientToScreen(self.native(), &mut point).as_bool());
            (point.x, point.y)
        }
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

// ------------------------------------------------------------- input injection

fn send_inputs(inputs: &[INPUT]) -> Result<(), String> {
    let sent = unsafe { SendInput(inputs, std::mem::size_of::<INPUT>() as i32) };
    if sent as usize == inputs.len() {
        Ok(())
    } else {
        Err(format!(
            "SendInput inserted {sent}/{} events (GetLastError={})",
            inputs.len(),
            unsafe { GetLastError().0 }
        ))
    }
}

fn mouse_input(dx: i32, dy: i32, data: u32, flags: windows::Win32::UI::Input::KeyboardAndMouse::MOUSE_EVENT_FLAGS) -> INPUT {
    INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 {
            mi: MOUSEINPUT {
                dx,
                dy,
                mouseData: data,
                dwFlags: flags,
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

fn normalized_virtual(x: i32, y: i32) -> (i32, i32) {
    unsafe {
        let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
        let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
        let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN).max(2);
        let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN).max(2);
        let nx = ((x - vx) as i64 * 65_535 / (vw - 1) as i64) as i32;
        let ny = ((y - vy) as i64 * 65_535 / (vh - 1) as i64) as i32;
        (nx, ny)
    }
}

fn mouse_click_at(x: i32, y: i32) -> Result<(), String> {
    let (nx, ny) = normalized_virtual(x, y);
    send_inputs(&[mouse_input(
        nx,
        ny,
        0,
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
    )])?;
    thread::sleep(Duration::from_millis(25));
    send_inputs(&[mouse_input(nx, ny, 0, MOUSEEVENTF_LEFTDOWN)])?;
    thread::sleep(Duration::from_millis(25));
    send_inputs(&[mouse_input(nx, ny, 0, MOUSEEVENTF_LEFTUP)])?;
    thread::sleep(Duration::from_millis(25));
    Ok(())
}

fn mouse_drag(from: (i32, i32), to: (i32, i32)) -> Result<(), String> {
    let (nx, ny) = normalized_virtual(from.0, from.1);
    send_inputs(&[mouse_input(
        nx,
        ny,
        0,
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
    )])?;
    thread::sleep(Duration::from_millis(25));
    send_inputs(&[mouse_input(nx, ny, 0, MOUSEEVENTF_LEFTDOWN)])?;
    thread::sleep(Duration::from_millis(25));
    for step in 1..=8 {
        let x = from.0 + (to.0 - from.0) * step / 8;
        let y = from.1 + (to.1 - from.1) * step / 8;
        let (nx, ny) = normalized_virtual(x, y);
        send_inputs(&[mouse_input(
            nx,
            ny,
            0,
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        )])?;
        thread::sleep(Duration::from_millis(15));
    }
    send_inputs(&[mouse_input(nx, ny, 0, MOUSEEVENTF_LEFTUP)])?;
    thread::sleep(Duration::from_millis(25));
    Ok(())
}

fn type_unicode(text: &str) -> Result<(), String> {
    for unit in text.encode_utf16() {
        let down = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(0),
                    wScan: unit,
                    dwFlags: KEYEVENTF_UNICODE,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        let up = INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(0),
                    wScan: unit,
                    dwFlags: KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        send_inputs(&[down, up])?;
        thread::sleep(Duration::from_millis(15));
    }
    Ok(())
}

fn mouse_wheel(delta: i32) -> Result<(), String> {
    send_inputs(&[mouse_input(0, 0, delta as u32, MOUSEEVENTF_WHEEL)])
}

// --------------------------------------------------------------- capture setup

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

fn full_feedback_config(timeout: Duration) -> ActionFeedbackConfig {
    ActionFeedbackConfig {
        new_frame_timeout: timeout,
        poll_interval: Duration::from_millis(2),
        mode: FeedbackMode::Full,
        freshness: FreshnessPolicy::NewContent,
        stability: StabilityConfig::default(),
    }
}

fn feedback_session(
    session: &CaptureSession,
    config: ActionFeedbackConfig,
) -> ActionFeedbackSession {
    ActionFeedbackSession::new(Arc::clone(session.mailbox()), config)
        .expect("feedback session")
}

fn start_capture() -> CaptureSession {
    let session = CaptureSession::start(base_config(SessionTarget::PrimaryMonitor), || {
        WindowsCapture::new_auto()
    })
    .expect("capture session starts");
    assert!(
        wait_until(
            || session.snapshot().performance.frames_captured >= 20,
            Duration::from_secs(10)
        ),
        "capture session produced too few frames"
    );
    thread::sleep(Duration::from_millis(250));
    session
}

/// Waits until no newly delivered compositor frame has been observed for
/// `calm`, so a negative (timeout) test is not defeated by unrelated screen
/// changes.
fn wait_until_static(mailbox: &Arc<screenshot_feedback::LatestFrameMailbox>, calm: Duration) -> bool {
    let deadline = Instant::now() + Duration::from_secs(5);
    let mut last_sequence = 0u64;
    let mut last_fresh = Instant::now();
    while Instant::now() < deadline {
        if let Some(record) = mailbox.latest() {
            if record.sequence != last_sequence {
                last_sequence = record.sequence;
                if record.fresh {
                    last_fresh = Instant::now();
                }
            }
        }
        if last_sequence != 0 && last_fresh.elapsed() >= calm {
            return true;
        }
        thread::sleep(Duration::from_millis(10));
    }
    false
}

struct ActionObservation {
    feedback: ActionFeedback,
    before: Arc<Frame>,
    before_frame_id: u64,
}

fn run_action(
    feedback: &ActionFeedbackSession,
    mailbox: &Arc<screenshot_feedback::LatestFrameMailbox>,
    action_id: u64,
    kind: ActionKind,
    region: Rect,
    perform: impl FnOnce(),
) -> ActionObservation {
    thread::sleep(Duration::from_millis(200));
    let before = mailbox.latest().expect("frame before action");
    let before_frame = Arc::clone(&before.frame);
    let before_frame_id = before.frame_id();
    perform();
    let event = ActionCompleted::new(ActionId::new(action_id), kind)
        .with_target_region(region)
        .with_summary(format!("phase5 real {kind}"));
    let feedback = feedback
        .submit_completed(event)
        .unwrap_or_else(|error| panic!("{kind} feedback for action {action_id} failed: {error}"));
    ActionObservation {
        feedback,
        before: before_frame,
        before_frame_id,
    }
}

fn assert_full_post_action_frame(
    observation: &ActionObservation,
    action_id: u64,
    kind: ActionKind,
    region: Rect,
) {
    let feedback = &observation.feedback;
    assert!(feedback.success, "{kind}: feedback was not successful");
    assert_eq!(feedback.action_id, ActionId::new(action_id));
    assert_eq!(feedback.action_type, kind);
    assert!(feedback.deferred == false);
    assert_eq!(
        feedback.baseline_basis,
        BaselineBasis::CompletionTimestamp,
        "{kind}: the completion timestamp must be usable in-process"
    );
    let baseline = feedback
        .baseline_frame_id
        .unwrap_or_else(|| panic!("{kind}: no baseline frame"));
    let frame_id = feedback.frame_id.expect("frame id");
    assert!(
        baseline >= observation.before_frame_id,
        "{kind}: baseline {baseline} is older than the frame before the action {}",
        observation.before_frame_id
    );
    assert!(
        frame_id > baseline,
        "{kind}: returned frame {frame_id} must be strictly newer than baseline {baseline}"
    );
    assert!(
        frame_id > observation.before_frame_id,
        "{kind}: returned frame {frame_id} must be newer than the pre-action frame"
    );
    assert!(feedback.frame_timestamp_ns.is_some());
    assert!(feedback.frame_received_at_ns.is_some());
    assert_eq!(
        feedback.capture_source,
        Some(CaptureSource::MonitorOutput),
        "{kind}: feedback source"
    );
    assert!(feedback.event_to_frame_ms.is_some());
    assert!(feedback.latency_ms >= 0.0);
    assert!(feedback.wait_duration_ms >= 0.0);
    assert!(feedback.stability.is_none());
    assert!(feedback.error.is_none());

    let after = feedback.frame.as_ref().expect("frame");
    assert_eq!(after.pixel_format(), PixelFormat::Bgra8);
    let diff = compare_frames(&observation.before, after, Some(region), 2)
        .expect("compare before and after frames");
    assert!(
        diff.changed_pixels > 0,
        "{kind}: the post-action frame is pixel-identical to the pre-action frame in the \
         action region"
    );
}

fn count_changed_full_vs_crop(before: &Frame, after: &Frame, region: Rect, step: u32) -> u64 {
    let mut changed = 0u64;
    let mut y = 0u32;
    while y < after.height() {
        let after_row = after.row(y).expect("after row");
        let before_row = before
            .row((region.y - before.origin_y()) as u32 + y)
            .expect("before row");
        let mut x = 0u32;
        while x < after.width() {
            let before_offset = ((region.x - before.origin_x()) as u32 + x) as usize * 4;
            let after_offset = x as usize * 4;
            if before_row[before_offset..before_offset + 4]
                != after_row[after_offset..after_offset + 4]
            {
                changed += 1;
            }
            x += step;
        }
        y += step;
    }
    changed
}

fn pixel_rgb(frame: &Frame, x: u32, y: u32) -> (u8, u8, u8) {
    let row = frame.row(y).expect("row");
    let offset = x as usize * 4;
    (row[offset + 2], row[offset + 1], row[offset])
}

fn color_close(actual: (u8, u8, u8), expected: (u8, u8, u8), tolerance: u8) -> bool {
    actual.0.abs_diff(expected.0) <= tolerance
        && actual.1.abs_diff(expected.1) <= tolerance
        && actual.2.abs_diff(expected.2) <= tolerance
}

fn stop_capture(session: &mut CaptureSession) {
    let snapshot = session.stop();
    assert_eq!(
        snapshot.state,
        SessionState::Stopped {
            reason: StopReason::Requested
        }
    );
}

// ---------------------------------------------------------------------- tests

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p5t1_click_type_drag_scroll_return_new_frames() {
    prepare();
    let window = TestWindow::new("Phase5 Action Feedback", 400, 300, 760, 600);
    let region = window.client_rect_vd();
    note(&format!(
        "p5t1: window client region {:?} ({}x{})",
        region, region.width, region.height
    ));
    let mut session = start_capture();
    let feedback = feedback_session(&session, full_feedback_config(Duration::from_secs(3)));

    // Click: the click zone color changes on button release.
    let clicks_before = UI.clicks.load(Ordering::SeqCst);
    let (x, y) = window.client_to_screen(85, 65);
    let click = run_action(
        &feedback,
        session.mailbox(),
        1001,
        ActionKind::Click,
        region,
        || mouse_click_at(x, y).expect("inject click"),
    );
    assert!(
        wait_until(
            || UI.clicks.load(Ordering::SeqCst) > clicks_before,
            Duration::from_secs(1)
        ),
        "the injected click did not reach the test window"
    );
    assert_full_post_action_frame(&click, 1001, ActionKind::Click, region);
    note(&format!(
        "p5t1: click feedback action_id={} baseline={:?} frame={:?} latency={:.2}ms wait={:.2}ms",
        click.feedback.action_id,
        click.feedback.baseline_frame_id,
        click.feedback.frame_id,
        click.feedback.latency_ms,
        click.feedback.wait_duration_ms
    ));

    // Type: focus by clicking inside the click zone, then send unicode input
    // so the typed-content bar grows.
    let typed_before = UI.typed.load(Ordering::SeqCst);
    let (fx, fy) = window.client_to_screen(85, 65);
    let typing = run_action(
        &feedback,
        session.mailbox(),
        1002,
        ActionKind::Type,
        region,
        || {
            mouse_click_at(fx, fy).expect("focus click");
            thread::sleep(Duration::from_millis(80));
            assert_eq!(
                unsafe { GetForegroundWindow() },
                window.native(),
                "the test window must be foreground before typing"
            );
            type_unicode("Ph5!").expect("inject type");
        },
    );
    assert!(
        wait_until(
            || UI.typed.load(Ordering::SeqCst) > typed_before,
            Duration::from_secs(1)
        ),
        "the injected characters did not reach the test window"
    );
    assert_full_post_action_frame(&typing, 1002, ActionKind::Type, region);
    note(&format!(
        "p5t1: type feedback action_id={} baseline={:?} frame={:?} latency={:.2}ms typed={}",
        typing.feedback.action_id,
        typing.feedback.baseline_frame_id,
        typing.feedback.frame_id,
        typing.feedback.latency_ms,
        UI.typed.load(Ordering::SeqCst)
    ));

    // Drag: the square follows the drag and changes color on release.
    let drag_before = UI.drag_x.load(Ordering::SeqCst);
    let (sx, sy) = window.client_to_screen(250, 250);
    let (ex, ey) = window.client_to_screen(520, 250);
    let drag = run_action(
        &feedback,
        session.mailbox(),
        1003,
        ActionKind::Drag,
        region,
        || mouse_drag((sx, sy), (ex, ey)).expect("inject drag"),
    );
    assert!(
        wait_until(
            || UI.drag_x.load(Ordering::SeqCst) != drag_before,
            Duration::from_secs(1)
        ),
        "the injected drag did not reach the test window"
    );
    assert_full_post_action_frame(&drag, 1003, ActionKind::Drag, region);
    note(&format!(
        "p5t1: drag feedback action_id={} baseline={:?} frame={:?} latency={:.2}ms drag_x={}",
        drag.feedback.action_id,
        drag.feedback.baseline_frame_id,
        drag.feedback.frame_id,
        drag.feedback.latency_ms,
        UI.drag_x.load(Ordering::SeqCst)
    ));

    // Scroll: the wheel moves the scroll bar.
    let scroll_before = UI.scroll.load(Ordering::SeqCst);
    let scroll = run_action(
        &feedback,
        session.mailbox(),
        1004,
        ActionKind::Scroll,
        region,
        || mouse_wheel(-120).expect("inject wheel"),
    );
    assert!(
        wait_until(
            || UI.scroll.load(Ordering::SeqCst) != scroll_before,
            Duration::from_secs(1)
        ),
        "the injected wheel event did not reach the test window"
    );
    assert_full_post_action_frame(&scroll, 1004, ActionKind::Scroll, region);
    note(&format!(
        "p5t1: scroll feedback action_id={} baseline={:?} frame={:?} latency={:.2}ms scroll={}",
        scroll.feedback.action_id,
        scroll.feedback.baseline_frame_id,
        scroll.feedback.frame_id,
        scroll.feedback.latency_ms,
        UI.scroll.load(Ordering::SeqCst)
    ));

    // Every feedback keeps its own action id and frame ids advance.
    let frame_ids = [
        click.feedback.frame_id.unwrap(),
        typing.feedback.frame_id.unwrap(),
        drag.feedback.frame_id.unwrap(),
        scroll.feedback.frame_id.unwrap(),
    ];
    assert!(
        frame_ids.windows(2).all(|pair| pair[0] < pair[1]),
        "feedback frame ids must advance across sequential actions: {frame_ids:?}"
    );

    stop_capture(&mut session);
    note("p5t1: PASS click/type/drag/scroll each returned a newer post-action frame");
    append_notes(&format!(
        "p5t1 PASS click/type/drag/scroll frame_ids={frame_ids:?} latencies_ms=[{:.2},{:.2},{:.2},{:.2}]",
        click.feedback.latency_ms,
        typing.feedback.latency_ms,
        drag.feedback.latency_ms,
        scroll.feedback.latency_ms
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p5t2_old_frame_rejected_and_timeout_explicit() {
    prepare();
    let _window = TestWindow::new("Phase5 Timeout Window", 400, 300, 760, 600);
    let mut session = start_capture();
    let mut config = full_feedback_config(Duration::from_millis(300));
    config.poll_interval = Duration::from_millis(2);
    let feedback = feedback_session(&session, config);

    // The baseline frame itself must never pass the newness rule.
    let record = session.mailbox().latest().expect("current frame");
    let baseline = FrameBaseline::from_record(Some(&record));
    let reason = baseline
        .validate(&record)
        .expect_err("an old frame must fail validation");
    note(&format!(
        "p5t2: old-frame validation rejected frame_id={} ({reason})",
        record.frame_id()
    ));

    // Static desktop: repeated pre-action pixels arrive with new frame ids
    // but no new compositor content. Resolve must time out, not return them.
    assert!(
        wait_until_static(session.mailbox(), Duration::from_millis(350)),
        "the desktop did not become static before the timeout check"
    );
    let mut timeout_observed = false;
    let mut last_error = String::new();
    for attempt in 0..3u64 {
        let baseline_record = session.mailbox().latest().expect("baseline frame");
        let baseline_frame = Arc::clone(&baseline_record.frame);
        let event = ActionCompleted::new(
            ActionId::new(2000 + attempt),
            ActionKind::Other,
        )
        .with_summary("timeout probe");
        let ticket = feedback.begin_deferred(event).expect("deferred ticket");
        match feedback.resolve(&ticket) {
            Err(FeedbackError::Timeout {
                action_id,
                baseline_frame_id,
                baseline_basis,
                last_candidate_frame_id,
                last_rejected,
                ..
            }) => {
                assert_eq!(action_id, ActionId::new(2000 + attempt));
                assert_eq!(baseline_frame_id, ticket.baseline().frame_id);
                assert_eq!(baseline_basis, BaselineBasis::CompletionTimestamp);
                assert!(
                    last_candidate_frame_id.is_some(),
                    "the capture loop should have published repeated frames while waiting"
                );
                note(&format!(
                    "p5t2: timeout after syncing: candidate={last_candidate_frame_id:?} \
                     rejected={last_rejected:?}"
                ));
                timeout_observed = true;
                break;
            }
            Ok(result) => {
                // A genuine compositor delivery happened (external activity).
                // It may legitimately be a new frame, but it must not be the
                // old frame merely republished.
                let after = result.frame.as_ref().expect("frame");
                let diff = compare_frames(
                    &baseline_frame,
                    after,
                    Some(baseline_frame.origin_rect()),
                    16,
                )
                .expect("compare");
                assert!(
                    diff.changed_pixels > 0,
                    "an old, pixel-identical frame was returned as a successful post-action frame"
                );
                last_error = format!(
                    "external screen change produced a legitimate frame {} on attempt {attempt}",
                    result.frame_id.unwrap()
                );
                note(&format!("p5t2: {last_error}; retrying the static timeout check"));
            }
            Err(other) => panic!("unexpected feedback error: {other}"),
        }
    }
    assert!(
        timeout_observed,
        "no timeout was observed on a static desktop: {last_error}"
    );

    // Failed actions are explicit and never capture a frame.
    let failed = feedback.submit_failed(ActionFailed::new(
        ActionId::new(2999),
        ActionKind::Click,
        "input_rejected",
        "the test executor reported an action failure",
    ));
    assert!(!failed.success);
    assert_eq!(failed.action_id, ActionId::new(2999));
    assert!(failed.frame.is_none());
    assert!(matches!(
        failed.error,
        Some(FeedbackError::ActionFailed { .. })
    ));

    stop_capture(&mut session);
    note("p5t2: PASS old frame rejected, stale republication timed out, action failure explicit");
    append_notes(
        "p5t2 PASS old_frame=rejected static_republication=Timeout failed_action=explicit",
    );
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p5t3_stability_and_region_feedback() {
    prepare();
    let window = TestWindow::new("Phase5 Stability Window", 400, 300, 760, 600);
    let region = window.client_rect_vd();
    let mut session = start_capture();

    let feedback = feedback_session(
        &session,
        ActionFeedbackConfig {
            new_frame_timeout: Duration::from_secs(3),
            poll_interval: Duration::from_millis(2),
            mode: FeedbackMode::Region,
            freshness: FreshnessPolicy::NewContent,
            stability: StabilityConfig {
                enabled: true,
                stable_duration: Duration::from_millis(100),
                max_wait: Duration::from_millis(1500),
                poll_interval: Duration::from_millis(5),
                region: Some(region),
                changed_fraction_tolerance: 0.0,
                sample_step: 2,
            },
        },
    );

    thread::sleep(Duration::from_millis(200));
    let before = session.mailbox().latest().expect("frame before action");
    let before_frame = Arc::clone(&before.frame);

    // Clicking the animation zone starts a 12-tick (about 360 ms) color
    // animation, then the window repaints its static UI.
    let (x, y) = window.client_to_screen(85, 185);
    let started = Instant::now();
    mouse_click_at(x, y).expect("start animation");
    let event = ActionCompleted::new(ActionId::new(3001), ActionKind::Click)
        .with_target_region(region)
        .with_summary("clicked animated button");
    let result = feedback
        .submit_completed(event)
        .unwrap_or_else(|error| panic!("stability feedback failed: {error}"));
    let elapsed = started.elapsed();

    assert!(result.success);
    assert_eq!(result.action_id, ActionId::new(3001));
    assert_eq!(result.feedback_mode, FeedbackMode::Region);
    assert_eq!(result.frame_region, Some(region));
    assert!(result.frame_id.unwrap() > result.baseline_frame_id.unwrap());
    assert_eq!(result.capture_source, Some(CaptureSource::MonitorOutput));

    let cropped = result.frame.as_ref().expect("region frame");
    assert_eq!(cropped.width(), region.width);
    assert_eq!(cropped.height(), region.height);
    assert_eq!(cropped.origin_x(), region.x);
    assert_eq!(cropped.origin_y(), region.y);
    assert!(
        count_changed_full_vs_crop(&before_frame, cropped, region, 4) > 0,
        "the region feedback must contain post-action pixels"
    );

    let report = result.stability.expect("stability report");
    assert!(report.stable, "the animation should settle: {report:?}");
    assert!(!report.timed_out);
    assert!(report.stable_for >= Duration::from_millis(100));
    assert!(report.last_changed_fraction == 0.0);
    assert!(
        elapsed >= Duration::from_millis(350),
        "stability returned before the animation finished: {elapsed:?}"
    );
    assert_eq!(
        UI.animation_frame.load(Ordering::SeqCst),
        0,
        "the returned frame must be after the animation stopped"
    );
    // A point inside the former animation overlay, now the drag-area
    // background, proves the final static UI was captured.
    let color = pixel_rgb(cropped, 300, 250);
    assert!(
        color_close(color, DRAG_BG, 12),
        "returned region pixel {color:?} is not the settled background {DRAG_BG:?}"
    );

    note(&format!(
        "p5t3: region stability feedback action_id={} baseline={:?} frame={:?} \
         elapsed={:.0}ms stable_for={:?} comparisons={} pixel={:?}",
        result.action_id,
        result.baseline_frame_id,
        result.frame_id,
        result.latency_ms,
        report.stable_for,
        report.comparisons,
        color
    ));

    stop_capture(&mut session);
    note("p5t3: PASS region feedback waited for the animation to stabilize");
    append_notes(&format!(
        "p5t3 PASS region={}x{}@({}, {}) elapsed_ms={:.1} stable_for_ms={} comparisons={}",
        region.width,
        region.height,
        region.x,
        region.y,
        elapsed.as_secs_f64() * 1000.0,
        report.stable_for.as_millis(),
        report.comparisons
    ));
}

#[test]
#[ignore = "requires an interactive desktop session (Session 1)"]
fn p5t4_deferred_feedback_and_sequential_correlation() {
    prepare();
    let window = TestWindow::new("Phase5 Deferred Window", 400, 300, 760, 600);
    let region = window.client_rect_vd();
    let mut session = start_capture();
    let feedback = feedback_session(&session, full_feedback_config(Duration::from_secs(3)));

    let (x, y) = window.client_to_screen(85, 65);
    let mut last_frame_id = 0u64;
    for action in 0..2u64 {
        thread::sleep(Duration::from_millis(200));
        let before = session.mailbox().latest().expect("frame before action");
        let before_frame = Arc::clone(&before.frame);
        let clicks_before = UI.clicks.load(Ordering::SeqCst);
        let action_id = 4001 + action;

        mouse_click_at(x, y).expect("inject click");

        // The executor reports completion immediately after injection,
        // without waiting for a frame; the feedback layer records the baseline
        // and defers the wait while the agent does other work.
        let completed = ActionCompleted::new(ActionId::new(action_id), ActionKind::Click)
            .with_target_region(region)
            .with_summary("deferred click");
        let ticket = feedback.begin_deferred(completed).expect("deferred ticket");

        assert!(
            wait_until(
                || UI.clicks.load(Ordering::SeqCst) > clicks_before,
                Duration::from_secs(1)
            ),
            "the injected click did not reach the window"
        );
        thread::sleep(Duration::from_millis(500));

        let result = feedback
            .resolve(&ticket)
            .unwrap_or_else(|error| panic!("deferred resolve failed: {error}"));
        assert!(result.success);
        assert!(result.deferred);
        assert_eq!(result.action_id, ActionId::new(action_id));
        assert_eq!(result.action_type, ActionKind::Click);
        assert!(result.frame_id.unwrap() > result.baseline_frame_id.unwrap());
        assert!(result.frame_id.unwrap() > before.frame_id());
        assert!(
            result.wait_duration_ms < 250.0,
            "the deferred frame should already be available: {} ms",
            result.wait_duration_ms
        );
        assert!(result.frame_id.unwrap() > last_frame_id);
        last_frame_id = result.frame_id.unwrap();

        let after = result.frame.as_ref().expect("frame");
        let diff = compare_frames(&before_frame, after, Some(region), 2).expect("compare");
        assert!(
            diff.changed_pixels > 0,
            "deferred feedback returned pre-action pixels"
        );
        note(&format!(
            "p5t4: deferred action_id={} baseline={:?} frame={} latency={:.2}ms wait={:.2}ms",
            result.action_id,
            result.baseline_frame_id,
            result.frame_id.unwrap(),
            result.latency_ms,
            result.wait_duration_ms
        ));
    }

    stop_capture(&mut session);
    note("p5t4: PASS deferred mailbox-mode feedback returned new post-action frames");
    append_notes(&format!(
        "p5t4 PASS deferred_actions=2 final_frame_id={last_frame_id}"
    ));
}
