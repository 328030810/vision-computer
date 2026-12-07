//! Backend selection.
//!
//! [`WindowsCapture`] owns exactly one active backend. Selection happens once,
//! during construction: backends are initialized in the requested order and
//! the first one that initializes successfully wins. A runtime capture failure
//! is returned to the caller and is **not** silently retried on a different
//! backend, because switching backends changes the capture semantics (window
//! capture, occlusion behavior, provenance).

use crate::dxgi::DxgiBackend;
use crate::gdi::GdiBackend;
use crate::wgc::WgcBackend;
use screenshot_core::{
    BackendCapabilities, CaptureBackend, CaptureTelemetry, Error, Frame, LiveCaptureBackend,
    LiveCaptureTarget, MonitorId, MonitorInfo, Rect, WindowCaptureOptions, WindowHandle,
    WindowId, WindowInfo,
};
use std::fmt;
use std::time::Duration;

/// A Windows capture backend implementation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BackendKind {
    /// Windows Graphics Capture.
    Wgc,
    /// DXGI Desktop Duplication.
    Dxgi,
    /// GDI `BitBlt`.
    Gdi,
}

impl BackendKind {
    /// Returns the backend's short name (`"wgc"`, `"dxgi"`, or `"gdi"`).
    pub const fn name(self) -> &'static str {
        match self {
            Self::Wgc => "wgc",
            Self::Dxgi => "dxgi",
            Self::Gdi => "gdi",
        }
    }
}

impl fmt::Display for BackendKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

enum Active {
    Wgc(WgcBackend),
    Dxgi(DxgiBackend),
    Gdi(GdiBackend),
}

/// A capture session backed by one selected Windows backend.
pub struct WindowsCapture {
    active: Active,
}

impl WindowsCapture {
    /// Initializes the first backend in `preference` that succeeds.
    ///
    /// # Errors
    ///
    /// Returns [`Error::BackendUnavailable`] when no backend initializes; the
    /// detail lists each backend's initialization failure. The usual cause is
    /// a non-interactive logon token (see [`crate::winerror::has_interactive_token`]).
    pub fn new(preference: &[BackendKind]) -> Result<Self, Error> {
        let mut failures = Vec::new();
        for kind in preference {
            let initialized: Result<Active, Error> = match kind {
                BackendKind::Wgc => {
                    let mut backend = WgcBackend::new();
                    backend.initialize().map(|()| Active::Wgc(backend))
                }
                BackendKind::Dxgi => {
                    let mut backend = DxgiBackend::new();
                    backend.initialize().map(|()| Active::Dxgi(backend))
                }
                BackendKind::Gdi => {
                    let mut backend = GdiBackend::new();
                    backend.initialize().map(|()| Active::Gdi(backend))
                }
            };
            match initialized {
                Ok(active) => return Ok(Self { active }),
                Err(error) => failures.push(format!("{kind}: {error}")),
            }
        }
        Err(Error::backend_unavailable(
            "windows",
            format!(
                "no capture backend initialized ({}); the process needs an interactive \
                 logon token",
                failures.join("; ")
            ),
        ))
    }

    /// Initializes the default preference order: WGC, then DXGI, then GDI.
    pub fn new_auto() -> Result<Self, Error> {
        Self::new(&[BackendKind::Wgc, BackendKind::Dxgi, BackendKind::Gdi])
    }

    /// Returns which backend is active.
    pub fn backend_kind(&self) -> BackendKind {
        match self.active {
            Active::Wgc(_) => BackendKind::Wgc,
            Active::Dxgi(_) => BackendKind::Dxgi,
            Active::Gdi(_) => BackendKind::Gdi,
        }
    }

    fn inner(&self) -> &dyn CaptureBackend {
        match &self.active {
            Active::Wgc(backend) => backend,
            Active::Dxgi(backend) => backend,
            Active::Gdi(backend) => backend,
        }
    }

    fn inner_mut(&mut self) -> &mut dyn CaptureBackend {
        match &mut self.active {
            Active::Wgc(backend) => backend,
            Active::Dxgi(backend) => backend,
            Active::Gdi(backend) => backend,
        }
    }
}

impl CaptureBackend for WindowsCapture {
    fn name(&self) -> &'static str {
        self.inner().name()
    }

    fn capabilities(&self) -> BackendCapabilities {
        self.inner().capabilities()
    }

    fn initialize(&mut self) -> Result<(), Error> {
        self.inner_mut().initialize()
    }

    fn enumerate_monitors(&mut self) -> Result<Vec<MonitorInfo>, Error> {
        self.inner_mut().enumerate_monitors()
    }

    fn capture_screen(&mut self, monitor_id: MonitorId) -> Result<Frame, Error> {
        self.inner_mut().capture_screen(monitor_id)
    }

    fn capture_virtual_desktop(&mut self) -> Result<Frame, Error> {
        self.inner_mut().capture_virtual_desktop()
    }

    fn capture_region(&mut self, region: Rect) -> Result<Frame, Error> {
        self.inner_mut().capture_region(region)
    }

    fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error> {
        self.inner_mut().enumerate_windows()
    }

    fn capture_window(
        &mut self,
        window_id: WindowId,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.inner_mut().capture_window(window_id, options)
    }

    fn capture_window_by_hwnd(
        &mut self,
        hwnd: WindowHandle,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.inner_mut().capture_window_by_hwnd(hwnd, options)
    }

    fn shutdown(&mut self) -> Result<(), Error> {
        self.inner_mut().shutdown()
    }
}

impl LiveCaptureBackend for WindowsCapture {
    fn capture_live(
        &mut self,
        target: LiveCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        match &mut self.active {
            Active::Wgc(backend) => backend.capture_live(target),
            Active::Dxgi(backend) => backend.capture_live(target),
            Active::Gdi(backend) => backend.capture_live(target),
        }
    }

    fn set_frame_wait(&mut self, wait: Duration) -> Result<(), Error> {
        match &mut self.active {
            Active::Wgc(backend) => backend.set_frame_wait(wait),
            Active::Dxgi(backend) => backend.set_frame_wait(wait),
            Active::Gdi(backend) => backend.set_frame_wait(wait),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backend_kind_names_and_display_match() {
        assert_eq!(BackendKind::Wgc.name(), "wgc");
        assert_eq!(BackendKind::Dxgi.to_string(), "dxgi");
        assert_eq!(BackendKind::Gdi.to_string(), "gdi");
    }

    #[test]
    fn empty_preference_fails_with_a_clear_error() {
        match WindowsCapture::new(&[]) {
            Err(Error::BackendUnavailable { backend, detail }) => {
                assert_eq!(backend, "windows");
                assert!(detail.contains("interactive logon token"));
            }
            other => panic!("expected BackendUnavailable, got {:?}", other.map(|_| "ok")),
        }
    }
}
