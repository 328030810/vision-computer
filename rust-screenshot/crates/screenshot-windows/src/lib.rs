//! Windows capture backends for the screenshot engine.
//!
//! This crate implements the [`screenshot_core::CaptureBackend`] contract with
//! three real Windows capture paths:
//!
//! * [`WgcBackend`] — Windows Graphics Capture. Primary backend for monitor
//!   and window capture, including `FullWindow` and `ClientArea` modes.
//! * [`DxgiBackend`] — DXGI Desktop Duplication. Desktop/monitor capture
//!   fallback; it cannot capture individual windows.
//! * [`GdiBackend`] — GDI `BitBlt`. Last-resort compatibility backend; it
//!   cannot capture occluded or minimized content and has no window semantics.
//!
//! [`WindowsCapture`] selects the first backend that initializes successfully
//! in the requested preference order (WGC, then DXGI, then GDI by default).
//!
//! # Runtime requirement
//!
//! Windows screen-capture APIs require an **interactive logon token** (the
//! console user's token, or SYSTEM). A process that merely has a session-1 ID
//! but holds a network/NTLM logon token receives `E_ACCESSDENIED` from WGC,
//! DXGI, and `BitBlt`. See `docs/api.md` and `PHASE_0_REPORT.md`.
//!
//! # Freshness
//!
//! WGC and DXGI deliver frames when the captured content changes. A static
//! screen or window therefore does not produce a new compositor frame on every
//! call. Each backend keeps the most recently delivered pixels for its active
//! target and returns them, with a new frame id and capture timestamp, when no
//! new frame arrives within its short delivery window. The pixels are the
//! newest available content; they are never synthesized. A target whose size
//! changed is never served from the old buffer — the capture session is
//! recreated and a fresh frame is required.
//!
//! # Persistent capture
//!
//! Phase 4 adds [`screenshot_core::LiveCaptureBackend`]: `capture_live`
//! reports frame-wait time, buffer-copy time, fresh/repeated provenance, and
//! whether a native session had to be created. Each backend keeps its native
//! WGC session or DXGI duplication alive across calls, and `set_frame_wait`
//! controls how long an established session waits for a new compositor frame.
//! `screenshot-feedback` builds a resident session and bounded mailbox on top
//! of this contract.
//!
//! # DPI
//!
//! [`dpi::ensure_per_monitor_v2`] is called by every backend during
//! initialization. All coordinates in this crate are physical pixels.
//!
//! # Example
//!
//! ```no_run
//! use screenshot_core::{CaptureBackend, WindowCaptureMode, WindowCaptureOptions};
//! use screenshot_windows::{WindowsCapture, enumerate_windows};
//!
//! let mut capture = WindowsCapture::new_auto()?;
//! let monitors = capture.enumerate_monitors()?;
//! let frame = capture.capture_screen(monitors[0].id)?;
//! println!("{}x{} {}", frame.width(), frame.height(), frame.pixel_format());
//!
//! let windows = enumerate_windows()?;
//! if let Some(info) = windows.iter().find(|w| w.title.contains("Notepad")) {
//!     let frame = capture.capture_window(
//!         info.id,
//!         WindowCaptureOptions {
//!             mode: WindowCaptureMode::ClientArea,
//!             ..Default::default()
//!         },
//!     )?;
//!     println!("client area: {}x{}", frame.width(), frame.height());
//! }
//! # Ok::<(), screenshot_core::Error>(())
//! ```
#![deny(missing_docs)]

pub mod device;
pub mod display;
pub mod dpi;
pub mod dxgi;
pub mod gdi;
pub mod image;
pub mod manager;
pub mod wgc;
pub mod window;
pub mod winerror;

pub use display::enumerate_monitors;
pub use dxgi::DxgiBackend;
pub use gdi::GdiBackend;
pub use manager::{BackendKind, WindowsCapture};
pub use wgc::WgcBackend;
pub use window::{
    current_window_identity, enumerate_windows, find_windows_by_pid,
    find_windows_by_title_exact, find_windows_by_title_fuzzy, handle_from_hwnd,
    hwnd_from_handle, hwnd_from_window_id, resolve_window_identity, select_unique_window,
    validate_window_identity, window_id_from_hwnd, WindowLookupError,
};

use std::sync::OnceLock;
use std::time::Instant;

/// Returns a monotonic timestamp in nanoseconds.
///
/// The clock starts at the first call in this process and is shared by every
/// backend, so timestamps from different backends in the same process are
/// directly comparable. Only differences are meaningful.
pub fn monotonic_now_ns() -> u64 {
    static START: OnceLock<Instant> = OnceLock::new();
    let start = START.get_or_init(Instant::now);
    u64::try_from(start.elapsed().as_nanos()).unwrap_or(u64::MAX)
}
