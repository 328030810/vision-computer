//! DXGI Desktop Duplication backend.
//!
//! Desktop Duplication captures a monitor output at the compositor level. It is
//! the high-rate fallback for full-desktop capture but has **no window capture
//! capability**: a window rectangle cannot be duplicated independently of the
//! desktop. Window capture requests return
//! [`Error::NotSupported`](screenshot_core::Error::NotSupported); this backend
//! never crops the desktop and labels it as a window.
//!
//! # Driver quirks handled here
//!
//! Phase 0 measured that the first frame after `DuplicateOutput` can be a
//! blank `R16G16B16A16_FLOAT` initialization frame. Phase 2's real-desktop run
//! on the same virtual display returned a blank **BGRA8** frame instead, so the
//! backend discards up to two all-black initial frames regardless of source
//! format and awaits real content. Legitimate black content is returned once
//! those two inspections are used. Legitimate HDR frames are converted to
//! BGRA8 with an sRGB transfer function.
//!
//! `DXGI_ERROR_ACCESS_LOST` (display mode change, desktop switch, adapter
//! reset) recreates the duplication session and retries once.

use crate::device::D3dDevice;
use crate::display::{
    monitor_by_id, monitor_containing, monitor_records, MonitorRecord, TopologySnapshot,
};
use crate::image::CapturedImage;
use screenshot_core::{
    BackendCapabilities, CaptureBackend, CaptureSource, CaptureTelemetry, Error, Frame,
    LiveCaptureBackend, LiveCaptureTarget, MonitorId, MonitorInfo, Rect, WindowCaptureOptions,
    WindowHandle, WindowId, WindowInfo,
};
use std::collections::HashMap;
use std::time::{Duration, Instant};

use windows::core::Interface;
use windows::Win32::Foundation::RECT;
use windows::Win32::Graphics::Direct3D11::ID3D11Texture2D;
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, IDXGIAdapter, IDXGIAdapter1, IDXGIFactory1, IDXGIOutput, IDXGIOutput1,
    IDXGIOutputDuplication, IDXGIResource, DXGI_OUTDUPL_FRAME_INFO,
};

/// How long the first frame after creating a duplication may take.
const FIRST_FRAME_TIMEOUT: Duration = Duration::from_secs(2);
/// How long to wait for a new frame when cached pixels already exist.
const FRAME_WAIT: Duration = Duration::from_millis(100);
/// Maximum adapters and outputs inspected when matching a monitor.
const MAX_ADAPTERS: u32 = 16;
const MAX_OUTPUTS: u32 = 16;

struct Duplication {
    output_bounds: Rect,
    _output: IDXGIOutput,
    dup: IDXGIOutputDuplication,
    device: D3dDevice,
    last: Option<CapturedImage>,
    /// Number of frames inspected for the driver's blank initialization frame.
    /// At most two blank initial frames are discarded; after that whatever the
    /// driver delivers is returned.
    initial_frames_seen: u8,
}

enum AcquireOutcome {
    Frame(CapturedImage, CaptureTelemetry),
    AccessLost,
}

/// Set `SCREENSHOT_WINDOWS_DEBUG=1` to print DXGI frame decisions to stderr.
fn debug_enabled() -> bool {
    std::env::var_os("SCREENSHOT_WINDOWS_DEBUG").is_some()
}

fn debug_image(image: &CapturedImage) -> String {
    let mut seen = [false; 256];
    let mut min = 255u8;
    let mut max = 0u8;
    for row in 0..image.height as usize {
        let start = row * image.stride as usize;
        let end = start + image.width as usize * 4;
        for &byte in &image.data[start..end] {
            seen[byte as usize] = true;
            min = min.min(byte);
            max = max.max(byte);
        }
    }
    format!(
        "{}x{} stride={} hdr={} rgb_black={} min={} max={} distinct={}",
        image.width,
        image.height,
        image.stride,
        image.source_hdr,
        image.is_rgb_black(),
        min,
        max,
        seen.iter().filter(|seen| **seen).count()
    )
}

/// DXGI Desktop Duplication backend.
pub struct DxgiBackend {
    initialized: bool,
    factory: Option<IDXGIFactory1>,
    duplications: HashMap<u64, Duplication>,
    next_frame_id: u64,
    /// Wait used when a previously delivered frame already exists.
    frame_wait: Duration,
    /// Number of duplication sessions created. Used to verify that live
    /// captures reuse one duplication instead of recreating it per frame.
    session_epoch: u64,
}

impl DxgiBackend {
    /// Creates an uninitialized DXGI backend.
    pub fn new() -> Self {
        Self {
            initialized: false,
            factory: None,
            duplications: HashMap::new(),
            next_frame_id: 0,
            frame_wait: FRAME_WAIT,
            session_epoch: 0,
        }
    }

    fn ensure_initialized(&self) -> Result<(), Error> {
        if self.initialized {
            Ok(())
        } else {
            Err(Error::backend_unavailable(
                "dxgi",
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

    /// Finds the DXGI output whose desktop rectangle matches `record`.
    fn find_output(
        &self,
        record: &MonitorRecord,
    ) -> Result<(IDXGIAdapter, IDXGIOutput), Error> {
        let factory = self.factory.as_ref().ok_or_else(|| {
            Error::backend_unavailable("dxgi", "DXGI factory is unavailable")
        })?;
        unsafe {
            for adapter_index in 0..MAX_ADAPTERS {
                let adapter1: IDXGIAdapter1 = match factory.EnumAdapters1(adapter_index) {
                    Ok(adapter) => adapter,
                    Err(_) => break,
                };
                let adapter: IDXGIAdapter = adapter1.cast().map_err(|error| {
                    crate::winerror::map_error("dxgi", "query_adapter", &error)
                })?;
                for output_index in 0..MAX_OUTPUTS {
                    let output: IDXGIOutput = match adapter.EnumOutputs(output_index) {
                        Ok(output) => output,
                        Err(_) => break,
                    };
                    let Ok(desc) = output.GetDesc() else {
                        continue;
                    };
                    let rc: RECT = desc.DesktopCoordinates;
                    if !desc.AttachedToDesktop.as_bool() {
                        continue;
                    }
                    if rc.left == record.info.origin_x
                        && rc.top == record.info.origin_y
                        && (rc.right - rc.left) == record.info.width as i32
                        && (rc.bottom - rc.top) == record.info.height as i32
                    {
                        return Ok((adapter, output));
                    }
                }
            }
        }
        Err(Error::operation_failed(
            "dxgi",
            "find_output",
            format!(
                "no attached DXGI output matches monitor '{}' at ({},{} {}x{})",
                record.info.name,
                record.info.origin_x,
                record.info.origin_y,
                record.info.width,
                record.info.height
            ),
        ))
    }

    fn ensure_duplication(&mut self, record: &MonitorRecord) -> Result<(), Error> {
        let key = record.info.id.raw();
        if let Some(existing) = self.duplications.get(&key) {
            if existing.output_bounds == record.info.bounds() {
                return Ok(());
            }
        }
        self.duplications.remove(&key);

        let (adapter, output) = self.find_output(record)?;
        let device = D3dDevice::create(Some(&adapter), "dxgi")?;
        let output1: IDXGIOutput1 = output.cast().map_err(|error| {
            crate::winerror::map_error("dxgi", "query_output1", &error)
        })?;
        let dup = unsafe { output1.DuplicateOutput(device.raw_device()) }.map_err(|error| {
            crate::winerror::map_error("dxgi", "duplicate_output", &error)
        })?;
        if debug_enabled() {
            eprintln!(
                "[dxgi] duplication created for monitor {} at ({},{} {}x{})",
                record.info.id.raw(),
                record.info.origin_x,
                record.info.origin_y,
                record.info.width,
                record.info.height
            );
        }
        self.duplications.insert(
            key,
            Duplication {
                output_bounds: record.info.bounds(),
                _output: output,
                dup,
                device,
                last: None,
                initial_frames_seen: 0,
            },
        );
        self.session_epoch = self.session_epoch.wrapping_add(1);
        Ok(())
    }

    fn acquire(&mut self, record: &MonitorRecord) -> Result<AcquireOutcome, Error> {
        let key = record.info.id.raw();
        let frame_wait = self.frame_wait;
        let duplication = self.duplications.get_mut(&key).ok_or_else(|| {
            Error::backend_unavailable("dxgi", "duplication session is unavailable")
        })?;

        let wait = if duplication.last.is_some() {
            frame_wait
        } else {
            FIRST_FRAME_TIMEOUT
        };
        let wait_start = Instant::now();
        let deadline = wait_start + wait;
        let mut discarded_blank = false;

        loop {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return timeout_outcome(
                    duplication,
                    discarded_blank,
                    wait,
                    wait_start.elapsed(),
                );
            }
            let timeout_ms = u32::try_from(remaining.as_millis())
                .unwrap_or(u32::MAX)
                .max(1);
            let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
            let mut resource: Option<IDXGIResource> = None;
            match unsafe {
                duplication
                    .dup
                    .AcquireNextFrame(timeout_ms, &mut frame_info, &mut resource)
            } {
                Ok(()) => {
                    let Some(resource) = resource else {
                        let _ = unsafe { duplication.dup.ReleaseFrame() };
                        return Err(Error::operation_failed(
                            "dxgi",
                            "acquire_frame",
                            "AcquireNextFrame succeeded but returned no desktop resource",
                        ));
                    };
                    if frame_info.ProtectedContentMaskedOut.as_bool() {
                        let _ = unsafe { duplication.dup.ReleaseFrame() };
                        return Err(Error::permission_denied(
                            "dxgi_capture_screen",
                            "the desktop frame has protected content masked out by the OS; \
                             real pixels are unavailable",
                        ));
                    }
                    let texture: ID3D11Texture2D = match resource.cast() {
                        Ok(texture) => texture,
                        Err(error) => {
                            let _ = unsafe { duplication.dup.ReleaseFrame() };
                            return Err(crate::winerror::map_error(
                                "dxgi",
                                "query_desktop_texture",
                                &error,
                            ));
                        }
                    };
                    let copy_start = Instant::now();
                    let image = match duplication.device.copy_texture(&texture) {
                        Ok(image) => image,
                        Err(error) => {
                            let _ = unsafe { duplication.dup.ReleaseFrame() };
                            return Err(error);
                        }
                    };
                    let buffer_copy = copy_start.elapsed();
                    let frame_wait = wait_start.elapsed();
                    let _ = unsafe { duplication.dup.ReleaseFrame() };

                    if debug_enabled() {
                        eprintln!(
                            "[dxgi] acquired frame (accumulated={}, initial_seen={}): {}",
                            frame_info.AccumulatedFrames,
                            duplication.initial_frames_seen,
                            debug_image(&image)
                        );
                    }

                    if duplication.initial_frames_seen < 2 {
                        duplication.initial_frames_seen += 1;
                        if image.is_rgb_black() {
                            // Phase 0 observed a blank FP16 initialization
                            // frame after DuplicateOutput; later runs on the
                            // same display returned a blank BGRA8 frame
                            // instead. Discard an all-black initial frame in
                            // either format and await real content.
                            if debug_enabled() {
                                eprintln!("[dxgi] discarding blank initialization frame");
                            }
                            discarded_blank = true;
                            continue;
                        }
                    }

                    duplication.last = Some(image.clone());
                    return Ok(AcquireOutcome::Frame(
                        image,
                        CaptureTelemetry {
                            frame_wait,
                            buffer_copy,
                            fresh_frame: true,
                            native_session_created: false,
                        },
                    ));
                }
                Err(error) => {
                    if crate::winerror::is_wait_timeout(&error) {
                        return timeout_outcome(
                            duplication,
                            discarded_blank,
                            wait,
                            wait_start.elapsed(),
                        );
                    }
                    if crate::winerror::is_access_lost(&error) {
                        return Ok(AcquireOutcome::AccessLost);
                    }
                    return Err(crate::winerror::map_error(
                        "dxgi",
                        "acquire_frame",
                        &error,
                    ));
                }
            }
        }
    }

    fn capture_monitor_image(
        &mut self,
        record: &MonitorRecord,
    ) -> Result<CapturedImage, Error> {
        self.capture_monitor_image_timed(record)
            .map(|(image, _telemetry)| image)
    }

    fn capture_monitor_image_timed(
        &mut self,
        record: &MonitorRecord,
    ) -> Result<(CapturedImage, CaptureTelemetry), Error> {
        let epoch_before = self.session_epoch;
        match self.capture_monitor_image_inner(record) {
            Ok((image, mut telemetry)) => {
                telemetry.native_session_created = self.session_epoch != epoch_before;
                Ok((image, telemetry))
            }
            Err(error) => Err(refine_monitor_error(record, error)),
        }
    }

    fn capture_monitor_image_inner(
        &mut self,
        record: &MonitorRecord,
    ) -> Result<(CapturedImage, CaptureTelemetry), Error> {
        let key = record.info.id.raw();
        self.ensure_duplication(record)?;
        match self.acquire(record)? {
            AcquireOutcome::Frame(image, telemetry) => Ok((image, telemetry)),
            AcquireOutcome::AccessLost => {
                self.duplications.remove(&key);
                self.ensure_duplication(record)?;
                match self.acquire(record)? {
                    AcquireOutcome::Frame(image, telemetry) => Ok((image, telemetry)),
                    AcquireOutcome::AccessLost => Err(Error::device_lost(
                        "dxgi",
                        "DXGI_ERROR_ACCESS_LOST recurred after recreating the duplication \
                         session",
                    )),
                }
            }
        }
    }

    fn capture_virtual_desktop_impl(&mut self) -> Result<Frame, Error> {
        let records = monitor_records()?;
        // Drop duplication sessions for outputs that no longer exist so that a
        // reconnect starts from a clean state.
        self.duplications
            .retain(|key, _| records.iter().any(|record| record.info.id.raw() == *key));
        let monitors: Vec<MonitorInfo> = records.iter().map(|record| record.info.clone()).collect();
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

    fn capture_screen_live_impl(
        &mut self,
        monitor_id: MonitorId,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        let snapshot = TopologySnapshot::capture()?;
        let record = monitor_by_id(monitor_id)?;
        let (image, telemetry) = self.capture_monitor_image_timed(&record)?;
        snapshot.ensure_unchanged("capture_screen")?;
        let frame = self.make_frame(
            image,
            record.info.id,
            record.info.origin_x,
            record.info.origin_y,
            CaptureSource::MonitorOutput,
        )?;
        Ok((frame, telemetry))
    }

    fn capture_region_live_impl(
        &mut self,
        region: Rect,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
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
                    "dxgi",
                    "window-client region capture",
                ));
            }
        };
        let (image, mut telemetry) = self.capture_monitor_image_timed(&record)?;
        snapshot.ensure_unchanged("capture_region")?;
        let crop_start = Instant::now();
        let cropped = image.crop(
            absolute_x - record.info.origin_x,
            absolute_y - record.info.origin_y,
            region.width,
            region.height,
        )?;
        telemetry.buffer_copy += crop_start.elapsed();
        let frame = self.make_frame(
            cropped,
            record.info.id,
            absolute_x,
            absolute_y,
            CaptureSource::DesktopRegion,
        )?;
        Ok((frame, telemetry))
    }
}

/// Refines a capture failure using the current topology.
///
/// A monitor that disappeared is reported as [`Error::MonitorNotFound`] and a
/// monitor whose geometry or DPI changed is reported as
/// [`Error::DisplayTopologyChanged`], instead of a generic native error.
fn refine_monitor_error(record: &MonitorRecord, error: Error) -> Error {
    match monitor_by_id(record.info.id) {
        Err(not_found @ Error::MonitorNotFound { .. }) => not_found,
        Ok(current) if current.info != record.info => Error::display_topology_changed(format!(
            "monitor {} ({}) changed from ({},{} {}x{} @ {} DPI) to ({},{} {}x{} @ {} DPI) \
             during capture",
            record.info.id,
            record.info.name,
            record.info.origin_x,
            record.info.origin_y,
            record.info.width,
            record.info.height,
            record.info.dpi_x,
            current.info.origin_x,
            current.info.origin_y,
            current.info.width,
            current.info.height,
            current.info.dpi_x
        )),
        _ => error,
    }
}

fn timeout_outcome(
    duplication: &Duplication,
    discarded_blank: bool,
    wait: Duration,
    frame_wait: Duration,
) -> Result<AcquireOutcome, Error> {
    if let Some(last) = &duplication.last {
        return Ok(AcquireOutcome::Frame(
            last.clone(),
            CaptureTelemetry {
                frame_wait,
                buffer_copy: Duration::ZERO,
                fresh_frame: false,
                native_session_created: false,
            },
        ));
    }
    if discarded_blank {
        return Err(Error::operation_failed(
            "dxgi",
            "capture_screen",
            "the first desktop frame was a blank HDR initialization frame and no \
             subsequent frame arrived before the timeout; try again after a desktop change",
        ));
    }
    Err(Error::timeout("dxgi_capture_screen", wait))
}

impl Default for DxgiBackend {
    fn default() -> Self {
        Self::new()
    }
}

impl CaptureBackend for DxgiBackend {
    fn name(&self) -> &'static str {
        "dxgi"
    }

    fn capabilities(&self) -> BackendCapabilities {
        Self::capabilities_inner()
    }

    fn initialize(&mut self) -> Result<(), Error> {
        if self.initialized {
            return Ok(());
        }
        crate::dpi::ensure_per_monitor_v2()?;
        let factory: IDXGIFactory1 = unsafe { CreateDXGIFactory1() }.map_err(|error| {
            crate::winerror::map_error("dxgi", "create_factory", &error)
        })?;
        self.factory = Some(factory);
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
        self.capture_virtual_desktop_impl()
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
                    "dxgi",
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
            "dxgi",
            "window capture (Desktop Duplication cannot capture individual windows)",
        ))
    }

    fn capture_window_by_hwnd(
        &mut self,
        _hwnd: WindowHandle,
        _options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        Err(Error::not_supported(
            "dxgi",
            "window capture (Desktop Duplication cannot capture individual windows)",
        ))
    }

    fn shutdown(&mut self) -> Result<(), Error> {
        self.duplications.clear();
        self.factory = None;
        self.initialized = false;
        Ok(())
    }
}

impl LiveCaptureBackend for DxgiBackend {
    fn capture_live(
        &mut self,
        target: LiveCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        self.ensure_initialized()?;
        match target {
            LiveCaptureTarget::Monitor(id) => self.capture_screen_live_impl(id),
            LiveCaptureTarget::Region(region) => self.capture_region_live_impl(region),
            LiveCaptureTarget::Window(_) => Err(Error::not_supported(
                "dxgi",
                "window capture (Desktop Duplication cannot capture individual windows)",
            )),
        }
    }

    fn set_frame_wait(&mut self, wait: Duration) -> Result<(), Error> {
        self.ensure_initialized()?;
        self.frame_wait = wait;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capabilities_do_not_claim_window_capture() {
        let caps = DxgiBackend::capabilities_inner();
        assert!(caps.screen_capture);
        assert!(caps.virtual_desktop_capture);
        assert!(caps.monitor_enumeration);
        assert!(caps.region_capture_virtual_desktop);
        assert!(!caps.region_capture_window_client);
        assert!(caps.window_enumeration);
        assert!(!caps.window_capture_full);
        assert!(!caps.window_capture_client);
        assert!(!caps.window_capture_by_handle);
        assert!(!caps.hdr_pixel_formats);
    }

    #[test]
    fn uninitialized_capture_is_rejected() {
        let mut backend = DxgiBackend::new();
        assert!(matches!(
            backend.capture_screen(MonitorId::new(1)),
            Err(Error::BackendUnavailable { .. })
        ));
    }
}
