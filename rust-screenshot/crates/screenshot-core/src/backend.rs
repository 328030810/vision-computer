//! Capture backend interface and capability declaration.

use crate::error::Error;
use crate::frame::Frame;
use crate::geometry::{CoordinateSpace, Rect};
use crate::monitor::{MonitorId, MonitorInfo};
use crate::window::{
    WindowCaptureMode, WindowCaptureOptions, WindowHandle, WindowId, WindowInfo,
};

/// Declares which capture operations a backend actually implements.
///
/// Backends must report their real support. Callers use these flags to avoid
/// invoking unsupported operations, and backends must still return
/// [`Error::NotSupported`] if an unsupported operation is called.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BackendCapabilities {
    /// [`CaptureBackend::enumerate_monitors`] is supported.
    pub monitor_enumeration: bool,
    /// [`CaptureBackend::capture_screen`] is supported.
    pub screen_capture: bool,
    /// [`CaptureBackend::capture_virtual_desktop`] is supported.
    pub virtual_desktop_capture: bool,
    /// [`CaptureBackend::capture_region`] accepts
    /// [`CoordinateSpace::VirtualDesktop`] rectangles.
    pub region_capture_virtual_desktop: bool,
    /// [`CaptureBackend::capture_region`] accepts
    /// [`CoordinateSpace::Monitor`] rectangles.
    pub region_capture_monitor: bool,
    /// [`CaptureBackend::capture_region`] accepts
    /// [`CoordinateSpace::WindowClient`] rectangles.
    pub region_capture_window_client: bool,
    /// [`CaptureBackend::enumerate_windows`] is supported.
    pub window_enumeration: bool,
    /// [`CaptureBackend::capture_window`] supports
    /// [`WindowCaptureMode::FullWindow`].
    pub window_capture_full: bool,
    /// [`CaptureBackend::capture_window`] supports
    /// [`WindowCaptureMode::ClientArea`].
    pub window_capture_client: bool,
    /// [`CaptureBackend::capture_window_by_hwnd`] is supported.
    pub window_capture_by_handle: bool,
    /// The backend can return frames in an HDR floating-point format such as
    /// [`crate::PixelFormat::R16G16B16A16Float`].
    pub hdr_pixel_formats: bool,
}

impl BackendCapabilities {
    /// Returns a capability set that supports nothing.
    pub const fn none() -> Self {
        Self {
            monitor_enumeration: false,
            screen_capture: false,
            virtual_desktop_capture: false,
            region_capture_virtual_desktop: false,
            region_capture_monitor: false,
            region_capture_window_client: false,
            window_enumeration: false,
            window_capture_full: false,
            window_capture_client: false,
            window_capture_by_handle: false,
            hdr_pixel_formats: false,
        }
    }

    /// Returns whether [`CaptureBackend::capture_region`] supports `space`.
    pub const fn supports_region_space(&self, space: CoordinateSpace) -> bool {
        match space {
            CoordinateSpace::VirtualDesktop => self.region_capture_virtual_desktop,
            CoordinateSpace::Monitor(_) => self.region_capture_monitor,
            CoordinateSpace::WindowClient(_) => self.region_capture_window_client,
        }
    }

    /// Returns whether [`CaptureBackend::capture_window`] supports `mode`.
    pub const fn supports_window_mode(&self, mode: WindowCaptureMode) -> bool {
        match mode {
            WindowCaptureMode::FullWindow => self.window_capture_full,
            WindowCaptureMode::ClientArea => self.window_capture_client,
        }
    }

    /// Returns whether any window capture mode is supported.
    pub const fn supports_window_capture(&self) -> bool {
        self.window_capture_full || self.window_capture_client
    }
}

/// Common interface implemented by every capture backend.
///
/// # Lifecycle
///
/// [`CaptureBackend::initialize`] must be called before any other operation.
/// It must be idempotent and return `Ok(())` if the backend is already
/// initialized. [`CaptureBackend::shutdown`] releases all resources, must be
/// safe to call at any time, and must also be idempotent. After shutdown,
/// operations other than `initialize` return [`Error::BackendUnavailable`].
///
/// # Capabilities
///
/// Each backend reports its real support through
/// [`CaptureBackend::capabilities`]. Backends must return
/// [`Error::NotSupported`] for operations they do not implement; they must not
/// silently emulate an operation. The only permitted emulation is the explicit
/// desktop-crop fallback for window capture when
/// [`WindowCaptureOptions::allow_desktop_fallback`] is `true`, and in that case
/// the returned frame must report
/// [`CaptureSource::DesktopRegion`](crate::CaptureSource::DesktopRegion).
///
/// # Freshness and identifiers
///
/// Every returned [`Frame`] carries a backend-assigned, strictly increasing
/// [`Frame::frame_id`] and a monotonic [`Frame::timestamp_ns`]. Backends must
/// not reuse frame ids. Capture methods return the newest frame available at
/// call time; a frame captured before an action must not be reported as a new
/// post-action frame. The feedback layer uses the frame id to enforce this.
///
/// # Errors
///
/// Backends translate native failures into [`Error`] variants. Permission
/// failures use [`Error::PermissionDenied`], lost devices and duplication
/// sessions use [`Error::DeviceLost`], and invalid caller input uses
/// [`Error::InvalidArgument`].
pub trait CaptureBackend {
    /// Returns a short, stable backend name such as `"wgc"`, `"dxgi"`, or
    /// `"gdi"`.
    fn name(&self) -> &'static str;

    /// Returns the operations this backend actually supports.
    fn capabilities(&self) -> BackendCapabilities;

    /// Creates the underlying device or capture session.
    fn initialize(&mut self) -> Result<(), Error>;

    /// Enumerates all active monitors.
    ///
    /// Requires [`BackendCapabilities::monitor_enumeration`].
    fn enumerate_monitors(&mut self) -> Result<Vec<MonitorInfo>, Error>;

    /// Captures the newest frame of one monitor.
    ///
    /// Requires [`BackendCapabilities::screen_capture`]. The returned frame
    /// must report
    /// [`CaptureSource::MonitorOutput`](crate::CaptureSource::MonitorOutput).
    fn capture_screen(&mut self, monitor_id: MonitorId) -> Result<Frame, Error>;

    /// Captures all monitors and composes them into one virtual-desktop frame.
    ///
    /// Requires [`BackendCapabilities::virtual_desktop_capture`]. The returned
    /// frame covers [`virtual_desktop_bounds`](crate::virtual_desktop_bounds)
    /// of the current topology, with
    /// [`Frame::origin_x`](crate::Frame::origin_x)/[`Frame::origin_y`](crate::Frame::origin_y)
    /// set to that rectangle's origin (which may be negative) and
    /// [`Frame::monitor_id`](crate::Frame::monitor_id) set to
    /// [`MonitorId::VIRTUAL_DESKTOP`]. The capture source is
    /// [`CaptureSource::VirtualDesktopComposite`](crate::CaptureSource::VirtualDesktopComposite).
    ///
    /// Areas of the bounding rectangle not covered by any monitor are filled
    /// with opaque black, because no desktop pixels exist there. Every other
    /// pixel comes from a real per-monitor capture.
    ///
    /// If the display topology changes while the frame is being assembled, the
    /// frame is discarded and [`Error::DisplayTopologyChanged`] is returned.
    fn capture_virtual_desktop(&mut self) -> Result<Frame, Error>;

    /// Captures a rectangular region in the coordinate space named by the
    /// rectangle.
    ///
    /// The required capability depends on `region.space`:
    /// [`BackendCapabilities::region_capture_virtual_desktop`],
    /// [`BackendCapabilities::region_capture_monitor`], or
    /// [`BackendCapabilities::region_capture_window_client`]. Empty regions
    /// return [`Error::InvalidArgument`]. The returned frame's capture source
    /// must describe what was actually captured.
    fn capture_region(&mut self, region: Rect) -> Result<Frame, Error>;

    /// Enumerates top-level windows.
    ///
    /// Requires [`BackendCapabilities::window_enumeration`].
    fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error>;

    /// Captures a window by backend-assigned id.
    ///
    /// Requires the capability matching `options.mode`:
    /// [`BackendCapabilities::window_capture_full`] or
    /// [`BackendCapabilities::window_capture_client`].
    fn capture_window(
        &mut self,
        window_id: WindowId,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error>;

    /// Captures a window by native handle.
    ///
    /// Requires [`BackendCapabilities::window_capture_by_handle`] in addition
    /// to the capability matching `options.mode`.
    fn capture_window_by_hwnd(
        &mut self,
        hwnd: WindowHandle,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error>;

    /// Releases devices and capture sessions.
    ///
    /// Must be safe to call at any time and must be idempotent. A backend must
    /// be re-initialized before it can capture again.
    fn shutdown(&mut self) -> Result<(), Error>;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_capabilities_supports_nothing() {
        let caps = BackendCapabilities::none();

        assert!(!caps.monitor_enumeration);
        assert!(!caps.screen_capture);
        assert!(!caps.virtual_desktop_capture);
        assert!(!caps.region_capture_virtual_desktop);
        assert!(!caps.region_capture_monitor);
        assert!(!caps.region_capture_window_client);
        assert!(!caps.window_enumeration);
        assert!(!caps.window_capture_full);
        assert!(!caps.window_capture_client);
        assert!(!caps.window_capture_by_handle);
        assert!(!caps.hdr_pixel_formats);

        assert!(!caps.supports_region_space(CoordinateSpace::VirtualDesktop));
        assert!(!caps.supports_region_space(CoordinateSpace::Monitor(MonitorId::new(1))));
        assert!(!caps.supports_region_space(CoordinateSpace::WindowClient(WindowId::new(1))));
        assert!(!caps.supports_window_mode(WindowCaptureMode::FullWindow));
        assert!(!caps.supports_window_mode(WindowCaptureMode::ClientArea));
        assert!(!caps.supports_window_capture());
    }

    #[test]
    fn region_capabilities_are_per_space() {
        let caps = BackendCapabilities {
            region_capture_virtual_desktop: true,
            region_capture_window_client: true,
            ..BackendCapabilities::none()
        };

        assert!(caps.supports_region_space(CoordinateSpace::VirtualDesktop));
        assert!(!caps.supports_region_space(CoordinateSpace::Monitor(MonitorId::new(1))));
        assert!(caps.supports_region_space(CoordinateSpace::WindowClient(WindowId::new(1))));
    }

    #[test]
    fn virtual_desktop_capability_is_independent() {
        let caps = BackendCapabilities {
            virtual_desktop_capture: true,
            ..BackendCapabilities::none()
        };
        assert!(caps.virtual_desktop_capture);
        assert!(!caps.screen_capture);
    }

    #[test]
    fn window_capabilities_are_per_mode() {
        let full_only = BackendCapabilities {
            window_capture_full: true,
            ..BackendCapabilities::none()
        };
        assert!(full_only.supports_window_mode(WindowCaptureMode::FullWindow));
        assert!(!full_only.supports_window_mode(WindowCaptureMode::ClientArea));
        assert!(full_only.supports_window_capture());

        let client_only = BackendCapabilities {
            window_capture_client: true,
            ..BackendCapabilities::none()
        };
        assert!(!client_only.supports_window_mode(WindowCaptureMode::FullWindow));
        assert!(client_only.supports_window_mode(WindowCaptureMode::ClientArea));
        assert!(client_only.supports_window_capture());
    }

    #[test]
    fn trait_is_object_safe() {
        fn accepts(_backend: Option<&dyn CaptureBackend>) {}
        accepts(None);
    }
}
