//! Window identities, enumeration metadata, and window capture options.

use crate::geometry::Rect;
use crate::monitor::MonitorId;
use std::fmt;

/// Opaque backend-assigned identifier for a top-level window.
///
/// The same window keeps the same identifier for as long as it exists, within
/// one process. Identifiers are **never reused**: when a window is destroyed
/// and the operating system recycles its native handle for a new window, the
/// new window receives a new identifier. Identifiers are not guaranteed to be
/// stable across process restarts.
///
/// The raw value is an opaque backend allocation; it is not the native
/// `HWND`. Use [`WindowInfo::handle`] (or [`WindowIdentity::handle`]) when the
/// native handle is required.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct WindowId(u64);

impl WindowId {
    /// Creates an identifier from a backend-assigned raw value.
    pub const fn new(raw: u64) -> Self {
        Self(raw)
    }

    /// Returns the raw backend-assigned value.
    pub const fn raw(self) -> u64 {
        self.0
    }
}

impl fmt::Display for WindowId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

impl From<u64> for WindowId {
    fn from(raw: u64) -> Self {
        Self::new(raw)
    }
}

impl From<WindowId> for u64 {
    fn from(id: WindowId) -> Self {
        id.raw()
    }
}

/// Opaque native window handle.
///
/// The core never interprets the value. On Windows the raw value is the
/// `HWND` bit pattern widened to `u64`; other platforms define their own
/// mapping. A handle can become invalid as soon as its window is destroyed, so
/// prefer [`WindowId`] for references held across backend calls.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct WindowHandle(u64);

impl WindowHandle {
    /// Creates a handle from a backend-assigned raw value.
    pub const fn new(raw: u64) -> Self {
        Self(raw)
    }

    /// Returns the raw backend-assigned value.
    pub const fn raw(self) -> u64 {
        self.0
    }
}

impl fmt::Display for WindowHandle {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "0x{:X}", self.0)
    }
}

impl From<u64> for WindowHandle {
    fn from(raw: u64) -> Self {
        Self::new(raw)
    }
}

impl From<WindowHandle> for u64 {
    fn from(handle: WindowHandle) -> Self {
        handle.raw()
    }
}

/// Metadata for a top-level window.
///
/// `bounds` and `client_bounds` are both expressed in **virtual-desktop
/// physical pixels** (global coordinates), not window-relative coordinates.
/// To capture a region relative to the client area, subtract the client
/// origin and build a [`Rect`] in
/// [`CoordinateSpace::WindowClient`](crate::CoordinateSpace::WindowClient).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WindowInfo {
    /// Backend-assigned identifier. Never reused for a different window.
    pub id: WindowId,
    /// Native handle for direct handle-based capture.
    pub handle: WindowHandle,
    /// Process that owns the window.
    pub process_id: u32,
    /// Process creation time in 100-ns FILETIME units, or 0 when unavailable.
    ///
    /// Combined with the process id, this distinguishes a recycled process id
    /// from the process that originally owned the window.
    pub process_creation_time: u64,
    /// Window class name, for diagnostics and identity checks.
    pub class_name: String,
    /// Current window title.
    pub title: String,
    /// Full window bounds including title bar and borders, in virtual-desktop
    /// physical pixels.
    pub bounds: Rect,
    /// Client-area bounds in virtual-desktop physical pixels.
    pub client_bounds: Rect,
    /// Whether the window is currently visible.
    pub is_visible: bool,
    /// Whether the window is minimized.
    pub is_minimized: bool,
    /// Monitor containing the majority of the window, when one can be determined.
    pub monitor_id: Option<MonitorId>,
}

impl WindowInfo {
    /// Returns the identity snapshot used to detect a recycled native handle.
    pub fn identity(&self) -> WindowIdentity {
        WindowIdentity::from_class_name(
            self.id,
            self.handle,
            self.process_id,
            self.process_creation_time,
            &self.class_name,
        )
    }
}

/// Identity snapshot for one top-level window incarnation.
///
/// A [`WindowId`] alone cannot prove that the native handle still belongs to
/// the same window: Windows recycles `HWND` values after a window is
/// destroyed. This snapshot records the handle together with the owning
/// process, the process creation time, and a hash of the window class name.
/// Backends must re-read these facts before capture and reject a target whose
/// identity changed with
/// [`Error::WindowIdentityChanged`](crate::Error::WindowIdentityChanged).
///
/// The comparison deliberately ignores [`WindowId`] because the identifier is
/// an allocation detail; the physical window facts decide identity.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct WindowIdentity {
    /// Backend-assigned identifier that observed this incarnation.
    pub id: WindowId,
    /// Native handle of the window.
    pub handle: WindowHandle,
    /// Process that owns the window.
    pub process_id: u32,
    /// Process creation time in 100-ns FILETIME units, or 0 when unavailable.
    pub process_creation_time: u64,
    /// FNV-1a hash of the window class name, or 0 when unavailable.
    pub class_name_hash: u64,
}

impl WindowIdentity {
    /// Creates an identity from already-computed fields.
    pub const fn new(
        id: WindowId,
        handle: WindowHandle,
        process_id: u32,
        process_creation_time: u64,
        class_name_hash: u64,
    ) -> Self {
        Self {
            id,
            handle,
            process_id,
            process_creation_time,
            class_name_hash,
        }
    }

    /// Creates an identity and hashes the window class name.
    pub fn from_class_name(
        id: WindowId,
        handle: WindowHandle,
        process_id: u32,
        process_creation_time: u64,
        class_name: &str,
    ) -> Self {
        Self::new(
            id,
            handle,
            process_id,
            process_creation_time,
            Self::class_name_hash(class_name),
        )
    }

    /// Returns the FNV-1a hash of a window class name.
    ///
    /// The hash is a fast identity discriminator, not a security primitive.
    /// An empty name hashes to 0 so callers can treat it as "unavailable".
    pub fn class_name_hash(class_name: &str) -> u64 {
        if class_name.is_empty() {
            return 0;
        }
        let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
        for byte in class_name.as_bytes() {
            hash ^= u64::from(*byte);
            hash = hash.wrapping_mul(0x0000_0100_0000_01B3);
        }
        hash
    }

    /// Returns whether both snapshots describe the same physical window.
    ///
    /// The handle and owning process must match. Process creation time and
    /// class name hash are compared only when both snapshots provide them
    /// (value 0 means "unavailable").
    pub fn same_window(&self, other: &Self) -> bool {
        if self.handle != other.handle || self.process_id != other.process_id {
            return false;
        }
        if self.process_creation_time != 0
            && other.process_creation_time != 0
            && self.process_creation_time != other.process_creation_time
        {
            return false;
        }
        if self.class_name_hash != 0
            && other.class_name_hash != 0
            && self.class_name_hash != other.class_name_hash
        {
            return false;
        }
        true
    }
}

/// Which part of a window a capture request targets.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum WindowCaptureMode {
    /// The complete window frame, including non-client areas (title bar and
    /// borders) when the backend supports them.
    #[default]
    FullWindow,
    /// Only the window's client area, excluding title bar and borders.
    ClientArea,
}

/// Options controlling a window capture request.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct WindowCaptureOptions {
    /// Which part of the window to capture.
    pub mode: WindowCaptureMode,
    /// Whether the backend may fall back to cropping a desktop capture when
    /// native window capture is unavailable.
    ///
    /// Defaults to `false`. When `true` and a fallback occurs, the returned
    /// frame **must** report
    /// [`CaptureSource::DesktopRegion`](crate::CaptureSource::DesktopRegion).
    /// A desktop crop must never be presented as an independent window capture.
    pub allow_desktop_fallback: bool,
}

impl Default for WindowCaptureOptions {
    fn default() -> Self {
        Self {
            mode: WindowCaptureMode::FullWindow,
            allow_desktop_fallback: false,
        }
    }
}

/// A window target carried by a persistent capture session.
///
/// The identity snapshot is taken when the session is started. Every capture
/// revalidates the current window against it, so a destroyed-and-recreated
/// window that happens to reuse the same native handle is rejected instead of
/// silently captured.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct WindowCaptureTarget {
    /// Identity of the window when the session started.
    pub identity: WindowIdentity,
    /// Full-window or client-area capture, plus the explicit fallback option.
    pub options: WindowCaptureOptions,
}

impl WindowCaptureTarget {
    /// Creates a window capture target from an identity and options.
    pub const fn new(identity: WindowIdentity, options: WindowCaptureOptions) -> Self {
        Self { identity, options }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::CoordinateSpace;
    use crate::monitor::MonitorInfo;

    #[test]
    fn identifiers_expose_their_raw_values() {
        assert_eq!(WindowId::new(11).raw(), 11);
        assert_eq!(WindowId::new(11).to_string(), "11");
        assert_eq!(WindowId::from(12), WindowId::new(12));
        assert_eq!(u64::from(WindowId::new(13)), 13);

        assert_eq!(WindowHandle::new(0x1A2B).raw(), 0x1A2B);
        assert_eq!(WindowHandle::new(0x1A2B).to_string(), "0x1A2B");
        assert_eq!(WindowHandle::from(5), WindowHandle::new(5));
        assert_eq!(u64::from(WindowHandle::new(6)), 6);
    }

    #[test]
    fn window_info_uses_virtual_desktop_physical_rectangles() {
        let info = WindowInfo {
            id: WindowId::new(5),
            handle: WindowHandle::new(0x1234),
            process_id: 4242,
            process_creation_time: 133_000_000_000_000_000,
            class_name: "Notepad".to_string(),
            title: "Untitled - Notepad".to_string(),
            bounds: Rect::virtual_desktop(100, 50, 800, 600),
            client_bounds: Rect::virtual_desktop(108, 81, 784, 561),
            is_visible: true,
            is_minimized: false,
            monitor_id: Some(MonitorId::new(2)),
        };

        assert_eq!(info.bounds.space, CoordinateSpace::VirtualDesktop);
        assert_eq!(info.client_bounds.space, CoordinateSpace::VirtualDesktop);
        assert_eq!(info.client_bounds.width, 784);
        assert_eq!(info.client_bounds.height, 561);
        assert!(info.is_visible);
        assert!(!info.is_minimized);
        assert_eq!(info.monitor_id, Some(MonitorId::new(2)));
        assert_eq!(info.identity().id, WindowId::new(5));
        assert_eq!(info.identity().handle, WindowHandle::new(0x1234));
    }

    #[test]
    fn options_default_to_full_window_without_fallback() {
        let options = WindowCaptureOptions::default();

        assert_eq!(options.mode, WindowCaptureMode::FullWindow);
        assert!(!options.allow_desktop_fallback);
    }

    #[test]
    fn mode_default_is_full_window() {
        assert_eq!(WindowCaptureMode::default(), WindowCaptureMode::FullWindow);
    }

    fn identity(handle: u64, pid: u32, creation: u64, class_name: &str) -> WindowIdentity {
        WindowIdentity::from_class_name(
            WindowId::new(handle),
            WindowHandle::new(handle),
            pid,
            creation,
            class_name,
        )
    }

    #[test]
    fn identity_compares_handle_process_creation_and_class() {
        let original = identity(0x100, 42, 1000, "Notepad");

        assert!(original.same_window(&identity(0x100, 42, 1000, "Notepad")));
        // Same handle, different process: the HWND was recycled.
        assert!(!original.same_window(&identity(0x100, 43, 1000, "Notepad")));
        // Same handle and pid, different process incarnation (pid reuse).
        assert!(!original.same_window(&identity(0x100, 42, 2000, "Notepad")));
        // Same handle and process, different window class.
        assert!(!original.same_window(&identity(0x100, 42, 1000, "Chrome_WidgetWin_1")));
        // Different handle.
        assert!(!original.same_window(&identity(0x101, 42, 1000, "Notepad")));
    }

    #[test]
    fn identity_treats_unavailable_facts_as_non_matching_evidence() {
        let sparse = identity(0x100, 42, 0, "");
        let detailed = identity(0x100, 42, 1000, "Notepad");

        assert_eq!(WindowIdentity::class_name_hash(""), 0);
        assert!(sparse.same_window(&detailed));
        assert!(detailed.same_window(&sparse));
    }

    #[test]
    fn identity_class_name_hash_is_stable_and_nonzero() {
        let first = WindowIdentity::class_name_hash("Chrome_WidgetWin_1");
        let second = WindowIdentity::class_name_hash("Chrome_WidgetWin_1");
        let other = WindowIdentity::class_name_hash("Notepad");

        assert_eq!(first, second);
        assert_ne!(first, 0);
        assert_ne!(first, other);
    }

    #[test]
    fn window_capture_target_keeps_identity_and_options() {
        let identity = identity(0x200, 7, 500, "Notepad");
        let options = WindowCaptureOptions {
            mode: WindowCaptureMode::ClientArea,
            allow_desktop_fallback: true,
        };
        let target = WindowCaptureTarget::new(identity, options);

        assert_eq!(target.identity, identity);
        assert_eq!(target.options, options);
    }

    #[test]
    fn monitor_info_bounds_are_usable_as_window_space_reference() {
        let monitor = MonitorInfo {
            id: MonitorId::new(2),
            name: "\\\\.\\DISPLAY2".to_string(),
            width: 1920,
            height: 1080,
            origin_x: 3840,
            origin_y: 0,
            dpi_x: 96,
            dpi_y: 96,
            is_primary: false,
        };

        assert_eq!(monitor.bounds().x, 3840);
        assert_eq!(monitor.bounds().width, 1920);
    }
}
