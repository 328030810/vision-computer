//! Top-level window enumeration, lookup, geometry, and window identity.
//!
//! All rectangles are physical pixels in virtual-desktop coordinates.
//!
//! # Window identity and native-handle reuse
//!
//! Windows recycles `HWND` values after a window is destroyed, so a numeric
//! handle is not a stable window identity. This module assigns opaque
//! [`WindowId`] values that are never reused and records, for every observed
//! window incarnation, the native handle, owning process, process creation
//! time, and window class. A capture or region request that refers to a stale
//! id is rejected with [`Error::WindowIdentityChanged`] when the handle now
//! belongs to a different window, instead of silently capturing the wrong
//! window. `IsWindow` alone is never treated as sufficient proof of identity.

use screenshot_core::{
    Error, MonitorId, Rect, WindowHandle, WindowId, WindowIdentity, WindowInfo,
};
use std::collections::HashMap;
use std::fmt;
use std::sync::{Mutex, MutexGuard, OnceLock};
use windows::core::BOOL;
use windows::Win32::Foundation::{CloseHandle, FILETIME, HWND, LPARAM, POINT, RECT, TRUE};
use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
use windows::Win32::Graphics::Gdi::{ClientToScreen, MonitorFromWindow, MONITOR_DEFAULTTONEAREST};
use windows::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetClassNameW, GetClientRect, GetWindowRect, GetWindowTextLengthW,
    GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindow, IsWindowVisible,
};

/// Converts a native window handle value to a core [`WindowHandle`].
pub fn handle_from_hwnd(hwnd: isize) -> WindowHandle {
    WindowHandle::new(hwnd as usize as u64)
}

/// Converts a core [`WindowHandle`] back to its native handle value.
pub fn hwnd_from_handle(handle: WindowHandle) -> isize {
    handle.raw() as usize as isize
}

/// Process-wide registry that maps native handles to opaque, never-reused
/// window ids and records the identity of every observed window incarnation.
struct WindowRegistry {
    by_handle: HashMap<isize, WindowIdentity>,
    by_id: HashMap<u64, WindowIdentity>,
    next_id: u64,
}

fn registry() -> MutexGuard<'static, WindowRegistry> {
    static REGISTRY: OnceLock<Mutex<WindowRegistry>> = OnceLock::new();
    REGISTRY
        .get_or_init(|| {
            Mutex::new(WindowRegistry {
                by_handle: HashMap::new(),
                by_id: HashMap::new(),
                next_id: 1,
            })
        })
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// Interns one window incarnation and returns its opaque id.
///
/// The same physical window (same handle, process, process creation time, and
/// class) keeps its id across enumerations. A different window that reuses a
/// handle receives a new id; the old id keeps resolving to the old identity so
/// it can never silently address the new window.
fn intern_window(
    hwnd_value: isize,
    process_id: u32,
    process_creation_time: u64,
    class_name_hash: u64,
) -> WindowId {
    let mut registry = registry();
    if let Some(existing) = registry.by_handle.get(&hwnd_value) {
        let same = existing.process_id == process_id
            && (existing.process_creation_time == 0
                || process_creation_time == 0
                || existing.process_creation_time == process_creation_time)
            && (existing.class_name_hash == 0
                || class_name_hash == 0
                || existing.class_name_hash == class_name_hash);
        if same {
            return existing.id;
        }
    }

    let id = WindowId::new(registry.next_id);
    registry.next_id = registry.next_id.wrapping_add(1);
    if registry.next_id == 0 {
        registry.next_id = 1;
    }
    let identity = WindowIdentity::new(
        id,
        handle_from_hwnd(hwnd_value),
        process_id,
        process_creation_time,
        class_name_hash,
    );
    registry.by_handle.insert(hwnd_value, identity);
    registry.by_id.insert(id.raw(), identity);
    id
}

/// Returns the identity snapshot recorded for an opaque window id.
///
/// Returns `None` for ids that were never produced by enumeration or
/// [`window_id_from_hwnd`]. A stale id keeps returning its original snapshot
/// even after the native handle has been recycled.
pub fn resolve_window_identity(id: WindowId) -> Option<WindowIdentity> {
    registry().by_id.get(&id.raw()).copied()
}

/// Converts a native window handle to a stable, opaque [`WindowId`].
///
/// The value is allocated by this process and is **not** the `HWND` bit
/// pattern. If the handle is not a valid window, the raw handle value is
/// returned as an unregistered id; capture APIs reject unregistered ids
/// instead of guessing.
pub fn window_id_from_hwnd(hwnd: isize) -> WindowId {
    match identity_facts(hwnd) {
        Some((process_id, process_creation_time, class_name)) => intern_window(
            hwnd,
            process_id,
            process_creation_time,
            WindowIdentity::class_name_hash(&class_name),
        ),
        None => WindowId::new(hwnd as usize as u64),
    }
}

/// Resolves a core [`WindowId`] to its native handle.
///
/// Ids that were never registered fall back to their raw value, preserving
/// the historical handle-based interpretation for values constructed directly
/// with [`WindowId::new`]. Capture APIs that require proven identity reject
/// such ids instead of capturing.
pub fn hwnd_from_window_id(id: WindowId) -> isize {
    resolve_window_identity(id)
        .map(|identity| hwnd_from_handle(identity.handle))
        .unwrap_or(id.raw() as usize as isize)
}

/// Reads fresh identity facts for a native handle.
///
/// Returns `None` when the handle is not a live window or its owning process
/// cannot be determined.
fn identity_facts(hwnd_value: isize) -> Option<(u32, u64, String)> {
    let native = hwnd(hwnd_value);
    unsafe {
        if !IsWindow(Some(native)).as_bool() {
            return None;
        }
        let mut process_id = 0u32;
        GetWindowThreadProcessId(native, Some(&mut process_id));
        if process_id == 0 {
            return None;
        }
        Some((
            process_id,
            process_creation_time(process_id),
            window_class_name(native),
        ))
    }
}

/// Returns the creation time of `process_id` in 100-ns FILETIME units.
///
/// Returns 0 when the process cannot be opened (for example a protected
/// process); identity comparison then skips this field rather than failing.
fn process_creation_time(process_id: u32) -> u64 {
    unsafe {
        let Ok(process) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id)
        else {
            return 0;
        };
        let mut creation = FILETIME::default();
        let mut exit = FILETIME::default();
        let mut kernel = FILETIME::default();
        let mut user = FILETIME::default();
        let result = GetProcessTimes(process, &mut creation, &mut exit, &mut kernel, &mut user);
        let _ = CloseHandle(process);
        if result.is_err() {
            return 0;
        }
        (u64::from(creation.dwHighDateTime) << 32) | u64::from(creation.dwLowDateTime)
    }
}

fn window_class_name(native: HWND) -> String {
    unsafe {
        let mut buffer = [0u16; 256];
        let copied = GetClassNameW(native, &mut buffer);
        if copied <= 0 {
            return String::new();
        }
        String::from_utf16_lossy(&buffer[..copied as usize])
    }
}

/// Re-reads the current identity of `handle`.
///
/// # Errors
///
/// Returns [`Error::WindowNotFound`] when the handle is no longer a live
/// window.
pub fn current_window_identity(handle: WindowHandle) -> Result<WindowIdentity, Error> {
    let value = hwnd_from_handle(handle);
    let info = info_for(hwnd(value)).ok_or_else(|| {
        Error::window_not_found(format!("window {handle} no longer exists"))
    })?;
    Ok(info.identity())
}

/// Validates that `expected` still describes the live window at its handle.
///
/// This is the check that prevents a recycled `HWND` from being captured as
/// the original window. It compares the owning process, process creation time,
/// and window class, not just `IsWindow`.
///
/// # Errors
///
/// Returns [`Error::WindowNotFound`] when the handle is no longer a live
/// window, and [`Error::WindowIdentityChanged`] when it belongs to a
/// different window.
pub fn validate_window_identity(expected: &WindowIdentity) -> Result<WindowIdentity, Error> {
    let current = current_window_identity(expected.handle)?;
    if current.same_window(expected) {
        Ok(current)
    } else {
        Err(identity_changed_error(expected, &current))
    }
}

pub(crate) fn identity_changed_error(
    expected: &WindowIdentity,
    current: &WindowIdentity,
) -> Error {
    Error::window_identity_changed(format!(
        "window {} handle {} now belongs to a different window: expected pid {} \
         (process creation {}) class hash 0x{:X}, found pid {} (process creation {}) \
         class hash 0x{:X}",
        expected.id,
        expected.handle,
        expected.process_id,
        expected.process_creation_time,
        expected.class_name_hash,
        current.process_id,
        current.process_creation_time,
        current.class_name_hash
    ))
}

pub(crate) fn hwnd(value: isize) -> HWND {
    HWND(value as *mut core::ffi::c_void)
}

/// The result of a window lookup that must resolve to exactly one window.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WindowLookupError {
    /// No window matched the query.
    NotFound {
        /// Description of the query that produced no candidates.
        query: String,
    },
    /// More than one window matched. The caller must choose; the engine never
    /// picks an arbitrary candidate.
    Ambiguous {
        /// Description of the query.
        query: String,
        /// All matching windows.
        candidates: Vec<WindowInfo>,
    },
}

impl fmt::Display for WindowLookupError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NotFound { query } => write!(f, "no window matches {query}"),
            Self::Ambiguous { query, candidates } => write!(
                f,
                "{query} matched {} windows; the caller must choose one",
                candidates.len()
            ),
        }
    }
}

impl std::error::Error for WindowLookupError {}

/// Enumerates all top-level windows on the current desktop.
///
/// Hidden windows and windows with empty titles are included; callers can
/// filter with [`WindowInfo::is_visible`] or the title fields. Enumeration does
/// not require a capture backend.
///
/// # Errors
///
/// Returns [`Error::OperationFailed`] when `EnumWindows` fails.
pub fn enumerate_windows() -> Result<Vec<WindowInfo>, Error> {
    unsafe extern "system" fn enum_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
        // SAFETY: `lparam` points to the `Vec<WindowInfo>` owned by
        // `enumerate_windows` for the duration of the synchronous call.
        let windows = unsafe { &mut *(lparam.0 as *mut Vec<WindowInfo>) };
        if let Some(info) = info_for(hwnd) {
            windows.push(info);
        }
        TRUE
    }

    let mut windows: Vec<WindowInfo> = Vec::new();
    let result = unsafe {
        EnumWindows(
            Some(enum_proc),
            LPARAM(&mut windows as *mut _ as isize),
        )
    };
    result.map_err(|error| {
        crate::winerror::map_error("windows", "enumerate_windows", &error)
    })?;
    Ok(windows)
}

/// Returns every top-level window owned by `process_id`.
pub fn find_windows_by_pid(process_id: u32) -> Result<Vec<WindowInfo>, Error> {
    Ok(enumerate_windows()?
        .into_iter()
        .filter(|info| info.process_id == process_id)
        .collect())
}

/// Returns every window whose title equals `title` (case-sensitive).
pub fn find_windows_by_title_exact(title: &str) -> Result<Vec<WindowInfo>, Error> {
    Ok(enumerate_windows()?
        .into_iter()
        .filter(|info| info.title == title)
        .collect())
}

/// Returns every window whose title contains `needle`, ignoring ASCII case.
///
/// An empty needle matches every window.
pub fn find_windows_by_title_fuzzy(needle: &str) -> Result<Vec<WindowInfo>, Error> {
    let needle = needle.to_lowercase();
    Ok(enumerate_windows()?
        .into_iter()
        .filter(|info| info.title.to_lowercase().contains(&needle))
        .collect())
}

/// Resolves a candidate list to exactly one window.
///
/// Returns [`WindowLookupError::NotFound`] for an empty list and
/// [`WindowLookupError::Ambiguous`] when several windows matched. The engine
/// never chooses a window arbitrarily.
pub fn select_unique_window(
    query: &str,
    candidates: Vec<WindowInfo>,
) -> Result<WindowInfo, WindowLookupError> {
    match candidates.len() {
        0 => Err(WindowLookupError::NotFound {
            query: query.to_string(),
        }),
        1 => Ok(candidates.into_iter().next().expect("length is one")),
        _ => Err(WindowLookupError::Ambiguous {
            query: query.to_string(),
            candidates,
        }),
    }
}

/// Returns fresh metadata for one window handle.
pub fn window_info_by_handle(handle: WindowHandle) -> Result<WindowInfo, Error> {
    info_for(hwnd(hwnd_from_handle(handle))).ok_or_else(|| {
        Error::window_not_found(format!("window {handle} no longer exists"))
    })
}

fn info_for(hwnd: HWND) -> Option<WindowInfo> {
    if !unsafe { IsWindow(Some(hwnd)) }.as_bool() {
        return None;
    }
    unsafe {
        let mut process_id = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut process_id));
        if process_id == 0 {
            return None;
        }

        let mut window_rect = RECT::default();
        if GetWindowRect(hwnd, &mut window_rect).is_err() {
            return None;
        }
        let mut client_rect = RECT::default();
        if GetClientRect(hwnd, &mut client_rect).is_err() {
            return None;
        }
        let mut client_origin = POINT { x: 0, y: 0 };
        if !ClientToScreen(hwnd, &mut client_origin).as_bool() {
            return None;
        }

        let hwnd_value = hwnd.0 as usize as isize;
        let class_name = window_class_name(hwnd);
        let process_creation_time = process_creation_time(process_id);
        let id = intern_window(
            hwnd_value,
            process_id,
            process_creation_time,
            WindowIdentity::class_name_hash(&class_name),
        );
        Some(WindowInfo {
            id,
            handle: handle_from_hwnd(hwnd_value),
            process_id,
            process_creation_time,
            class_name,
            title: window_title(hwnd),
            bounds: rect_from_native(window_rect),
            client_bounds: Rect::virtual_desktop(
                client_origin.x,
                client_origin.y,
                (client_rect.right - client_rect.left).max(0) as u32,
                (client_rect.bottom - client_rect.top).max(0) as u32,
            ),
            is_visible: IsWindowVisible(hwnd).as_bool(),
            is_minimized: IsIconic(hwnd).as_bool(),
            monitor_id: monitor_id_for(hwnd),
        })
    }
}

fn rect_from_native(rect: RECT) -> Rect {
    Rect::virtual_desktop(
        rect.left,
        rect.top,
        (rect.right - rect.left).max(0) as u32,
        (rect.bottom - rect.top).max(0) as u32,
    )
}

fn window_title(hwnd: HWND) -> String {
    unsafe {
        let length = GetWindowTextLengthW(hwnd);
        if length <= 0 {
            return String::new();
        }
        let mut buffer = vec![0u16; length as usize + 1];
        let copied = GetWindowTextW(hwnd, &mut buffer);
        if copied <= 0 {
            return String::new();
        }
        String::from_utf16_lossy(&buffer[..copied as usize])
    }
}

fn monitor_id_for(hwnd: HWND) -> Option<MonitorId> {
    let hmonitor = unsafe { MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST) };
    if hmonitor.0.is_null() {
        None
    } else {
        Some(crate::display::monitor_id_from_hmonitor(
            hmonitor.0 as usize as isize,
        ))
    }
}

/// Geometric facts used to interpret a WGC window frame.
#[derive(Debug, Clone)]
pub(crate) struct WindowGeometry {
    /// Identity snapshot of the window at the time the geometry was read.
    pub identity: WindowIdentity,
    /// `GetWindowRect`: the full Win32 window rectangle, including invisible
    /// resize borders.
    pub window_bounds: Rect,
    /// `DWMWA_EXTENDED_FRAME_BOUNDS`: the visible window frame as composited
    /// by DWM. Falls back to `window_bounds` when DWM is unavailable.
    pub frame_bounds: Rect,
    /// Global physical origin of the client area.
    pub client_origin_x: i32,
    pub client_origin_y: i32,
    pub client_width: u32,
    pub client_height: u32,
    pub is_visible: bool,
    pub monitor_id: MonitorId,
}

impl WindowGeometry {
    /// Returns the client area as a virtual-desktop rectangle.
    pub(crate) fn client_bounds(&self) -> Rect {
        Rect::virtual_desktop(
            self.client_origin_x,
            self.client_origin_y,
            self.client_width,
            self.client_height,
        )
    }
}

/// Returns validated geometry for a window that the caller intends to capture.
///
/// Fails with [`Error::WindowNotFound`] when the handle is invalid or the
/// window has no usable rectangle, and with [`Error::WindowMinimized`] when
/// the window has no composited surface.
pub(crate) fn geometry(hwnd: HWND) -> Result<WindowGeometry, Error> {
    geometry_inner(hwnd, None)
}

/// Like [`geometry`], but first proves that the live window still matches
/// `expected`. Identity is checked before the minimized check: a recycled
/// handle is an identity failure, even if the new window is also minimized.
pub(crate) fn geometry_checked(
    hwnd: HWND,
    expected: &WindowIdentity,
) -> Result<WindowGeometry, Error> {
    geometry_inner(hwnd, Some(expected))
}

fn geometry_inner(
    hwnd: HWND,
    expected: Option<&WindowIdentity>,
) -> Result<WindowGeometry, Error> {
    let value = hwnd.0 as usize as isize;
    unsafe {
        if !IsWindow(Some(hwnd)).as_bool() {
            return Err(Error::window_not_found(format!(
                "window 0x{value:X} is not a valid window"
            )));
        }
        let info = info_for(hwnd).ok_or_else(|| {
            Error::window_not_found(format!(
                "window 0x{value:X} no longer exists or has no readable geometry"
            ))
        })?;
        let identity = info.identity();
        if let Some(expected) = expected {
            if !identity.same_window(expected) {
                return Err(identity_changed_error(expected, &identity));
            }
        }
        if IsIconic(hwnd).as_bool() {
            // A minimized window has no composited surface and screen-capture
            // APIs cannot produce its content. Reject it before any geometry
            // work so the caller gets an unambiguous error.
            return Err(Error::window_minimized(format!(
                "window 0x{value:X} is minimized and cannot be captured; restore it first"
            )));
        }
        let mut window_rect = RECT::default();
        GetWindowRect(hwnd, &mut window_rect).map_err(|error| {
            crate::winerror::map_error("windows", "get_window_rect", &error)
        })?;
        let window_bounds = rect_from_native(window_rect);
        if window_bounds.width == 0 || window_bounds.height == 0 {
            return Err(Error::operation_failed(
                "windows",
                "capture_window",
                format!(
                    "window 0x{value:X} has a zero-sized window rectangle ({}x{})",
                    window_bounds.width, window_bounds.height
                ),
            ));
        }

        let mut frame_rect = RECT::default();
        let frame_bounds = if DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            &mut frame_rect as *mut _ as *mut core::ffi::c_void,
            std::mem::size_of::<RECT>() as u32,
        )
        .is_ok()
        {
            let rect = rect_from_native(frame_rect);
            if rect.width > 0 && rect.height > 0 {
                rect
            } else {
                window_bounds
            }
        } else {
            window_bounds
        };

        let mut client_rect = RECT::default();
        GetClientRect(hwnd, &mut client_rect).map_err(|error| {
            crate::winerror::map_error("windows", "get_client_rect", &error)
        })?;
        let client_width = (client_rect.right - client_rect.left).max(0) as u32;
        let client_height = (client_rect.bottom - client_rect.top).max(0) as u32;
        let mut client_origin = POINT { x: 0, y: 0 };
        if !ClientToScreen(hwnd, &mut client_origin).as_bool() {
            return Err(Error::operation_failed(
                "windows",
                "capture_window",
                format!("ClientToScreen failed for window 0x{value:X}"),
            ));
        }
        let monitor_id = monitor_id_for(hwnd).ok_or_else(|| {
            Error::operation_failed(
                "windows",
                "capture_window",
                format!("window 0x{value:X} is not associated with a monitor"),
            )
        })?;

        Ok(WindowGeometry {
            identity,
            window_bounds,
            frame_bounds,
            client_origin_x: client_origin.x,
            client_origin_y: client_origin.y,
            client_width,
            client_height,
            is_visible: IsWindowVisible(hwnd).as_bool(),
            monitor_id,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn candidate(title: &str, handle: u64) -> WindowInfo {
        WindowInfo {
            id: WindowId::new(handle),
            handle: WindowHandle::new(handle),
            process_id: 42,
            process_creation_time: 1_000,
            class_name: "TestWindow".to_string(),
            title: title.to_string(),
            bounds: Rect::virtual_desktop(0, 0, 100, 100),
            client_bounds: Rect::virtual_desktop(8, 31, 84, 61),
            is_visible: true,
            is_minimized: false,
            monitor_id: None,
        }
    }

    #[test]
    fn registry_allocates_opaque_ids_and_keeps_stale_ids_bound_to_old_windows() {
        let raw = 0x1234_5678isize;
        let notepad = WindowIdentity::class_name_hash("Notepad");
        let chrome = WindowIdentity::class_name_hash("Chrome_WidgetWin_1");

        let first = intern_window(raw, 42, 1_000, notepad);
        // The id is opaque, not the native handle.
        assert_ne!(first.raw(), raw as usize as u64);
        assert_eq!(resolve_window_identity(first).unwrap().handle, handle_from_hwnd(raw));

        // Re-observing the same window keeps the same id.
        assert_eq!(intern_window(raw, 42, 1_000, notepad), first);

        // The handle is recycled for a different window: a new id is issued.
        let second = intern_window(raw, 42, 1_000, chrome);
        assert_ne!(second, first);

        // The stale id still resolves to the old identity, so a capture can
        // prove that the handle no longer belongs to it.
        let stale = resolve_window_identity(first).expect("stale identity");
        let current = resolve_window_identity(second).expect("current identity");
        assert_eq!(stale.handle, current.handle);
        assert!(!stale.same_window(&current));
        assert_eq!(hwnd_from_window_id(first), raw);
        assert_eq!(hwnd_from_window_id(second), raw);
    }

    #[test]
    fn unregistered_ids_fall_back_to_their_raw_handle() {
        let raw = 0x2222isize;
        let id = WindowId::new(raw as usize as u64);
        assert!(resolve_window_identity(id).is_none());
        assert_eq!(hwnd_from_window_id(id), raw);
    }

    #[test]
    fn select_unique_rejects_ambiguous_matches() {
        let result = select_unique_window(
            "title=Test",
            vec![candidate("Test", 1), candidate("Test", 2)],
        );
        match result {
            Err(WindowLookupError::Ambiguous { query, candidates }) => {
                assert_eq!(query, "title=Test");
                assert_eq!(candidates.len(), 2);
            }
            other => panic!("expected Ambiguous, got {other:?}"),
        }
    }

    #[test]
    fn select_unique_returns_a_single_match() {
        let selected = select_unique_window("title=Test", vec![candidate("Test", 7)])
            .expect("one candidate");
        assert_eq!(selected.id, WindowId::new(7));
    }

    #[test]
    fn select_unique_reports_no_match() {
        match select_unique_window("title=Test", Vec::new()) {
            Err(WindowLookupError::NotFound { query }) => assert_eq!(query, "title=Test"),
            other => panic!("expected NotFound, got {other:?}"),
        }
    }

    #[test]
    fn lookup_errors_display_clearly() {
        let not_found = WindowLookupError::NotFound {
            query: "pid=1".to_string(),
        };
        assert!(not_found.to_string().contains("no window matches pid=1"));

        let ambiguous = WindowLookupError::Ambiguous {
            query: "title=X".to_string(),
            candidates: vec![candidate("X", 1), candidate("X", 2)],
        };
        assert!(ambiguous.to_string().contains("matched 2 windows"));
    }
}
