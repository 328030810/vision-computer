//! GDI `BitBlt` backend.
//!
//! This is the compatibility fallback. It captures what is visible on the
//! desktop at the moment of the call:
//!
//! * it cannot capture occluded content independently,
//! * it cannot capture minimized windows,
//! * it has no window-based capture modes,
//! * it is considerably slower than WGC/DXGI at high resolutions.
//!
//! Window capture requests return
//! [`Error::NotSupported`](screenshot_core::Error::NotSupported). The backend
//! never substitutes a desktop crop for a window capture.

use crate::display::{
    monitor_by_id, monitor_containing, monitor_records, MonitorRecord, TopologySnapshot,
};
use crate::image::CapturedImage;
use screenshot_core::{
    BackendCapabilities, CaptureBackend, CaptureSource, CaptureTelemetry, Error, Frame,
    LiveCaptureBackend, LiveCaptureTarget, MonitorId, MonitorInfo, Rect, WindowCaptureOptions,
    WindowHandle, WindowId, WindowInfo,
};
use std::time::{Duration, Instant};
use windows::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
    GetDIBits, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, CAPTUREBLT,
    DIB_RGB_COLORS, HBITMAP, HGDIOBJ, ROP_CODE, SRCCOPY,
};

/// GDI `BitBlt` capture backend.
pub struct GdiBackend {
    initialized: bool,
    next_frame_id: u64,
}

impl GdiBackend {
    /// Creates an uninitialized GDI backend.
    pub fn new() -> Self {
        Self {
            initialized: false,
            next_frame_id: 0,
        }
    }

    fn ensure_initialized(&self) -> Result<(), Error> {
        if self.initialized {
            Ok(())
        } else {
            Err(Error::backend_unavailable(
                "gdi",
                "initialize() has not been called",
            ))
        }
    }

    fn capabilities_inner() -> BackendCapabilities {
        BackendCapabilities {
            monitor_enumeration: true,
            screen_capture: true,
            virtual_desktop_capture: true,
            region_capture_virtual_desktop: true,
            region_capture_monitor: true,
            region_capture_window_client: false,
            window_enumeration: true,
            window_capture_full: false,
            window_capture_client: false,
            window_capture_by_handle: false,
            hdr_pixel_formats: false,
        }
    }

    fn next_frame_id(&mut self) -> u64 {
        self.next_frame_id = self.next_frame_id.wrapping_add(1);
        self.next_frame_id
    }

    fn make_frame(
        &mut self,
        image: CapturedImage,
        monitor_id: MonitorId,
        origin_x: i32,
        origin_y: i32,
        source: CaptureSource,
    ) -> Result<Frame, Error> {
        let frame_id = self.next_frame_id();
        image.into_frame(
            frame_id,
            crate::monotonic_now_ns(),
            monitor_id,
            origin_x,
            origin_y,
            source,
            None,
        )
    }

    fn capture_monitor_image(
        &self,
        record: &MonitorRecord,
    ) -> Result<CapturedImage, Error> {
        let width = i32::try_from(record.info.width).map_err(|_| {
            Error::invalid_argument("monitor width does not fit in a Win32 coordinate")
        })?;
        let height = i32::try_from(record.info.height).map_err(|_| {
            Error::invalid_argument("monitor height does not fit in a Win32 coordinate")
        })?;
        if width <= 0 || height <= 0 {
            return Err(Error::operation_failed(
                "gdi",
                "capture_screen",
                "monitor has zero width or height",
            ));
        }
        let stride = record.info.width * 4;
        let mut pixels = vec![0u8; stride as usize * record.info.height as usize];

        unsafe {
            let screen = GetDC(None);
            if screen.0.is_null() {
                return Err(Error::permission_denied(
                    "gdi_capture_screen",
                    format!(
                        "GetDC(NULL) failed (GetLastError={}); the process may not hold an \
                         interactive logon token",
                        windows::Win32::Foundation::GetLastError().0
                    ),
                ));
            }
            let memory = CreateCompatibleDC(Some(screen));
            if memory.0.is_null() {
                let last_error = windows::Win32::Foundation::GetLastError().0;
                let _ = ReleaseDC(None, screen);
                return Err(Error::operation_failed(
                    "gdi",
                    "capture_screen",
                    format!("CreateCompatibleDC failed (GetLastError={last_error})"),
                ));
            }
            let bitmap: HBITMAP = CreateCompatibleBitmap(screen, width, height);
            if bitmap.0.is_null() {
                let last_error = windows::Win32::Foundation::GetLastError().0;
                let _ = DeleteDC(memory);
                let _ = ReleaseDC(None, screen);
                return Err(Error::operation_failed(
                    "gdi",
                    "capture_screen",
                    format!("CreateCompatibleBitmap failed (GetLastError={last_error})"),
                ));
            }
            let previous = SelectObject(memory, HGDIOBJ(bitmap.0));

            let result = (|| -> Result<(), Error> {
                let rop = ROP_CODE(SRCCOPY.0 | CAPTUREBLT.0);
                BitBlt(
                    memory,
                    0,
                    0,
                    width,
                    height,
                    Some(screen),
                    record.info.origin_x,
                    record.info.origin_y,
                    rop,
                )
                .map_err(|error| {
                    crate::winerror::map_error("gdi", "bitblt", &error)
                })?;

                let mut info = BITMAPINFO::default();
                info.bmiHeader.biSize =
                    std::mem::size_of::<BITMAPINFOHEADER>() as u32;
                info.bmiHeader.biWidth = width;
                info.bmiHeader.biHeight = -height; // top-down rows
                info.bmiHeader.biPlanes = 1;
                info.bmiHeader.biBitCount = 32;
                info.bmiHeader.biCompression = 0; // BI_RGB
                let lines = GetDIBits(
                    memory,
                    bitmap,
                    0,
                    record.info.height,
                    Some(pixels.as_mut_ptr() as *mut core::ffi::c_void),
                    &mut info,
                    DIB_RGB_COLORS,
                );
                if lines != height {
                    return Err(Error::operation_failed(
                        "gdi",
                        "get_dibits",
                        format!(
                            "GetDIBits returned {lines} lines for a {height}-line capture \
                             (GetLastError={})",
                            windows::Win32::Foundation::GetLastError().0
                        ),
                    ));
                }
                Ok(())
            })();

            let _ = SelectObject(memory, previous);
            let _ = DeleteObject(HGDIOBJ(bitmap.0));
            let _ = DeleteDC(memory);
            let _ = ReleaseDC(None, screen);
            result?;
        }

        CapturedImage::new_bgra(
            record.info.width,
            record.info.height,
            stride,
            pixels,
            false,
        )
    }
}

impl Default for GdiBackend {
    fn default() -> Self {
        Self::new()
    }
}

impl CaptureBackend for GdiBackend {
    fn name(&self) -> &'static str {
        "gdi"
    }

    fn capabilities(&self) -> BackendCapabilities {
        Self::capabilities_inner()
    }

    fn initialize(&mut self) -> Result<(), Error> {
        if self.initialized {
            return Ok(());
        }
        crate::dpi::ensure_per_monitor_v2()?;
        // Fail fast when the process cannot obtain a screen DC (the usual
        // symptom of a non-interactive logon token).
        unsafe {
            let screen = GetDC(None);
            if screen.0.is_null() {
                return Err(Error::permission_denied(
                    "gdi_initialize",
                    format!(
                        "GetDC(NULL) failed (GetLastError={}); the process may not hold an \
                         interactive logon token",
                        windows::Win32::Foundation::GetLastError().0
                    ),
                ));
            }
            let _ = ReleaseDC(None, screen);
        }
        self.initialized = true;
        Ok(())
    }

    fn enumerate_monitors(&mut self) -> Result<Vec<MonitorInfo>, Error> {
        self.ensure_initialized()?;
        crate::display::enumerate_monitors()
    }

    fn capture_screen(&mut self, monitor_id: MonitorId) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        let snapshot = TopologySnapshot::capture()?;
        let record = monitor_by_id(monitor_id)?;
        let image = self.capture_monitor_image(&record)?;
        snapshot.ensure_unchanged("capture_screen")?;
        self.make_frame(
            image,
            record.info.id,
            record.info.origin_x,
            record.info.origin_y,
            CaptureSource::MonitorOutput,
        )
    }

    fn capture_virtual_desktop(&mut self) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        let records = monitor_records()?;
        let monitors: Vec<screenshot_core::MonitorInfo> =
            records.iter().map(|record| record.info.clone()).collect();
        let snapshot = TopologySnapshot::from_monitors(monitors.clone());
        let mut images = Vec::with_capacity(records.len());
        for record in &records {
            images.push(self.capture_monitor_image(record)?);
        }
        snapshot.ensure_unchanged("capture_virtual_desktop")?;
        let (image, bounds) = CapturedImage::compose_virtual_desktop(&monitors, &images)?;
        self.make_frame(
            image,
            MonitorId::VIRTUAL_DESKTOP,
            bounds.x,
            bounds.y,
            CaptureSource::VirtualDesktopComposite,
        )
    }

    fn capture_region(&mut self, region: Rect) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        if region.is_empty() {
            return Err(Error::invalid_argument(
                "capture region must have a non-zero width and height",
            ));
        }
        let snapshot = TopologySnapshot::capture()?;
        let record = monitor_containing(region)?;
        let (absolute_x, absolute_y) = match region.space {
            screenshot_core::CoordinateSpace::VirtualDesktop => (region.x, region.y),
            screenshot_core::CoordinateSpace::Monitor(_) => (
                record.info.origin_x + region.x,
                record.info.origin_y + region.y,
            ),
            screenshot_core::CoordinateSpace::WindowClient(_) => {
                return Err(Error::not_supported(
                    "gdi",
                    "window-client region capture",
                ));
            }
        };
        let image = self.capture_monitor_image(&record)?;
        snapshot.ensure_unchanged("capture_region")?;
        let cropped = image.crop(
            absolute_x - record.info.origin_x,
            absolute_y - record.info.origin_y,
            region.width,
            region.height,
        )?;
        self.make_frame(
            cropped,
            record.info.id,
            absolute_x,
            absolute_y,
            CaptureSource::DesktopRegion,
        )
    }

    fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error> {
        self.ensure_initialized()?;
        crate::window::enumerate_windows()
    }

    fn capture_window(
        &mut self,
        _window_id: WindowId,
        _options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        Err(Error::not_supported(
            "gdi",
            "window capture (GDI BitBlt captures the visible desktop only)",
        ))
    }

    fn capture_window_by_hwnd(
        &mut self,
        _hwnd: WindowHandle,
        _options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        Err(Error::not_supported(
            "gdi",
            "window capture (GDI BitBlt captures the visible desktop only)",
        ))
    }

    fn shutdown(&mut self) -> Result<(), Error> {
        self.initialized = false;
        Ok(())
    }
}

impl LiveCaptureBackend for GdiBackend {
    /// GDI `BitBlt` has no native session and no frame wait: every call
    /// captures the desktop immediately. Because GDI has no separable readback
    /// stage, the whole capture call (topology checks, `BitBlt`, `GetDIBits`,
    /// frame construction) is reported as buffer-copy time.
    fn capture_live(
        &mut self,
        target: LiveCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        self.ensure_initialized()?;
        let start = Instant::now();
        let frame = match target {
            LiveCaptureTarget::Monitor(id) => self.capture_screen(id)?,
            LiveCaptureTarget::Region(region) => self.capture_region(region)?,
            LiveCaptureTarget::Window(_) => {
                return Err(Error::not_supported(
                    "gdi",
                    "window capture (GDI BitBlt captures the visible desktop only)",
                ))
            }
        };
        Ok((
            frame,
            CaptureTelemetry {
                frame_wait: Duration::ZERO,
                buffer_copy: start.elapsed(),
                fresh_frame: true,
                native_session_created: false,
            },
        ))
    }

    fn set_frame_wait(&mut self, _wait: Duration) -> Result<(), Error> {
        self.ensure_initialized()?;
        // BitBlt never waits for a compositor frame; accepting the setting
        // keeps the live-capture contract uniform without pretending to use it.
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capabilities_do_not_claim_window_capture() {
        let caps = GdiBackend::capabilities_inner();
        assert!(caps.screen_capture);
        assert!(caps.virtual_desktop_capture);
        assert!(caps.monitor_enumeration);
        assert!(!caps.region_capture_window_client);
        assert!(!caps.window_capture_full);
        assert!(!caps.window_capture_client);
        assert!(!caps.window_capture_by_handle);
    }

    #[test]
    fn uninitialized_capture_is_rejected() {
        let mut backend = GdiBackend::new();
        assert!(matches!(
            backend.capture_screen(MonitorId::new(1)),
            Err(Error::BackendUnavailable { .. })
        ));
    }
}
