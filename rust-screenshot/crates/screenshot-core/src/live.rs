//! Persistent live-capture contract used by resident capture sessions.
//!
//! [`LiveCaptureBackend`] extends [`CaptureBackend`] with the operations a
//! long-running capture loop needs: a configurable wait for newly delivered
//! compositor frames and per-capture timing/provenance telemetry.
//!
//! A backend that implements this trait keeps its native capture session
//! (a WGC frame pool/session or a DXGI output duplication) alive between
//! calls. The telemetry reports whether a call had to create a new native
//! session, so callers can verify that reuse actually happened.

use crate::backend::CaptureBackend;
use crate::error::Error;
use crate::frame::Frame;
use crate::geometry::Rect;
use crate::monitor::MonitorId;
use crate::window::WindowCaptureTarget;
use std::time::Duration;

/// What a live capture request targets.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveCaptureTarget {
    /// One monitor output, captured as a full-monitor frame.
    Monitor(MonitorId),
    /// A rectangular region in the coordinate space named by the rectangle.
    Region(Rect),
    /// One window surface, captured through a persistent native window
    /// session.
    ///
    /// The target carries the identity snapshot taken when the session
    /// started. A backend must revalidate it on every capture and return
    /// [`Error::WindowIdentityChanged`] when the handle now belongs to a
    /// different window.
    Window(WindowCaptureTarget),
}

/// Timing and provenance reported for one live capture.
///
/// `frame_wait` is the time spent waiting for a newly delivered compositor
/// frame. `buffer_copy` is the time spent copying pixels into the returned
/// frame buffer (GPU readback plus any crop copy). The session measures the
/// total capture latency around the call.
///
/// `fresh_frame` is `true` when the pixels came from a frame that the native
/// API delivered during this call. It is `false` when no new frame arrived
/// within the configured wait and the backend returned its most recently
/// delivered pixels instead. Repeated pixels are never fabricated: they are
/// the newest content the compositor has produced.
///
/// `native_session_created` is `true` only when this call created a new
/// native capture session/duplication instead of reusing the existing one.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct CaptureTelemetry {
    /// Time spent waiting for a compositor frame.
    pub frame_wait: Duration,
    /// Time spent copying pixels into the returned buffer.
    pub buffer_copy: Duration,
    /// Whether the pixels came from a newly delivered compositor frame.
    pub fresh_frame: bool,
    /// Whether this call created a new native capture session.
    pub native_session_created: bool,
}

/// Persistent capture operations for a resident capture loop.
///
/// Implementations must reuse their native capture session across calls.
/// Creating a session per call defeats the purpose of this trait and is
/// reported through [`CaptureTelemetry::native_session_created`].
pub trait LiveCaptureBackend: CaptureBackend {
    /// Captures `target` and reports timing and provenance.
    ///
    /// The call may block for up to the configured frame wait when no new
    /// frame is available. When the wait expires and a previous frame exists,
    /// the previous pixels are returned with
    /// [`CaptureTelemetry::fresh_frame`] set to `false`; this is not an error.
    fn capture_live(
        &mut self,
        target: LiveCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error>;

    /// Sets the maximum time a capture call waits for a new compositor frame.
    ///
    /// The wait applies after the first frame of a session has been received.
    /// The first frame of a new native session may use a longer internal
    /// timeout. Backends that genuinely have no frame wait (for example GDI
    /// `BitBlt`) accept the value and ignore it.
    fn set_frame_wait(&mut self, wait: Duration) -> Result<(), Error>;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_telemetry_is_unspecified_not_fresh() {
        let telemetry = CaptureTelemetry::default();
        assert_eq!(telemetry.frame_wait, Duration::ZERO);
        assert_eq!(telemetry.buffer_copy, Duration::ZERO);
        assert!(!telemetry.fresh_frame);
        assert!(!telemetry.native_session_created);
    }

    #[test]
    fn targets_compare_by_value() {
        let monitor = LiveCaptureTarget::Monitor(MonitorId::new(3));
        assert_eq!(monitor, LiveCaptureTarget::Monitor(MonitorId::new(3)));
        let region = LiveCaptureTarget::Region(Rect::virtual_desktop(1, 2, 3, 4));
        assert_ne!(monitor, region);

        let window = LiveCaptureTarget::Window(crate::WindowCaptureTarget::new(
            crate::WindowIdentity::new(
                crate::WindowId::new(4),
                crate::WindowHandle::new(0x100),
                7,
                1_000,
                0,
            ),
            crate::WindowCaptureOptions::default(),
        ));
        assert_ne!(window, region);
    }
}
