//! Windows Graphics Capture (WGC) backend.
//!
//! WGC captures a monitor output or an individual window surface through
//! `Windows.Graphics.Capture`. It is the primary backend: it is the only one
//! that can capture a window independently of desktop occlusion and the only
//! one that supports both `FullWindow` and `ClientArea` modes.
//!
//! # Frame delivery and caching
//!
//! WGC delivers frames when the target content changes. A capture call waits
//! for a new frame; when the target is static and no frame arrives within the
//! short delivery window, the most recently delivered pixels are returned with
//! a fresh frame id and timestamp. The cache is invalidated whenever the
//! capture target changes or the target size changes, in which case a new
//! session is created and a fresh first frame is required.

use crate::device::D3dDevice;
use crate::display::{
    monitor_by_id, monitor_containing, monitor_records, MonitorRecord, TopologySnapshot,
};
use crate::image::CapturedImage;
use crate::window::{
    geometry, geometry_checked, hwnd, hwnd_from_handle, resolve_window_identity,
    WindowGeometry,
};
use screenshot_core::{
    BackendCapabilities, CaptureBackend, CaptureSource, CaptureTelemetry, Error, Frame,
    LiveCaptureBackend, LiveCaptureTarget, MonitorId, MonitorInfo, Rect, WindowCaptureMode,
    WindowCaptureOptions, WindowCaptureTarget, WindowHandle, WindowId, WindowIdentity, WindowInfo,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::Arc;
use std::time::{Duration, Instant};

use windows::core::{factory, Interface};
use windows::Foundation::TypedEventHandler;
use windows::Graphics::Capture::{
    Direct3D11CaptureFrame, Direct3D11CaptureFramePool, GraphicsCaptureItem,
    GraphicsCaptureSession,
};
use windows::Graphics::DirectX::DirectXPixelFormat;
use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Gdi::HMONITOR;
use windows::Win32::System::WinRT::Direct3D11::IDirect3DDxgiInterfaceAccess;
use windows::Win32::System::WinRT::Graphics::Capture::IGraphicsCaptureItemInterop;

/// How long the first frame of a new capture session may take.
const FIRST_FRAME_TIMEOUT: Duration = Duration::from_secs(2);
/// How long an established session waits for a new frame before returning the
/// latest delivered pixels.
const FRAME_TIMEOUT: Duration = Duration::from_millis(300);
/// Tolerance when matching a captured frame size against window rectangles.
const SIZE_TOLERANCE: u32 = 2;
/// Capacity of the callback-to-consumer frame channel.
///
/// The WGC pool itself has two buffers. A bounded channel guarantees that a
/// slow consumer can never accumulate an unbounded queue of frames: when the
/// channel is full the newly arrived frame is closed (returning its pool
/// buffer) instead of being queued.
const FRAME_CHANNEL_CAPACITY: usize = 2;

/// One image delivered by [`WgcSession::capture`] plus its timing.
struct SessionCapture {
    image: CapturedImage,
    fresh: bool,
    frame_wait: Duration,
    buffer_copy: Duration,
}

/// The capture target of a WGC session.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Target {
    Monitor(isize),
    Window(isize),
}

/// One live WGC capture session.
struct WgcSession {
    target: Target,
    item: GraphicsCaptureItem,
    pool: Direct3D11CaptureFramePool,
    session: GraphicsCaptureSession,
    receiver: Receiver<Direct3D11CaptureFrame>,
    closed: Arc<AtomicBool>,
    item_size: (i32, i32),
    last: Option<CapturedImage>,
}

impl WgcSession {
    fn new(
        interop: &IGraphicsCaptureItemInterop,
        device: &D3dDevice,
        target: Target,
    ) -> Result<Self, Error> {
        let item: GraphicsCaptureItem = unsafe {
            match target {
                Target::Monitor(raw) => {
                    interop.CreateForMonitor(HMONITOR(raw as *mut core::ffi::c_void))
                }
                Target::Window(raw) => interop.CreateForWindow(HWND(raw as *mut core::ffi::c_void)),
            }
        }
        .map_err(|error| item_creation_error(target, error))?;

        let size = item.Size().map_err(|error| {
            crate::winerror::map_error("wgc", "capture_item_size", &error)
        })?;
        if size.Width <= 0 || size.Height <= 0 {
            return Err(Error::operation_failed(
                "wgc",
                "create_capture_item",
                format!(
                    "capture item has an empty size ({}x{}); the window may be minimized, \
                     hidden, or zero-sized",
                    size.Width, size.Height
                ),
            ));
        }

        let rt_device = device.direct3d_device("wgc")?;
        let pool = Direct3D11CaptureFramePool::CreateFreeThreaded(
            &rt_device,
            DirectXPixelFormat::B8G8R8A8UIntNormalized,
            2,
            size,
        )
        .map_err(|error| {
            crate::winerror::map_error("wgc", "create_frame_pool", &error)
        })?;
        let session = pool.CreateCaptureSession(&item).map_err(|error| {
            crate::winerror::map_error("wgc", "create_capture_session", &error)
        })?;

        // The yellow capture border is not part of the captured pixels, but
        // disabling it avoids a visual side effect on the desktop. The API is
        // Windows 11+; older systems simply keep the border.
        let _ = session.SetIsBorderRequired(false);

        let closed = Arc::new(AtomicBool::new(false));
        let closed_callback = Arc::clone(&closed);
        let _ = item.Closed(&TypedEventHandler::<
            GraphicsCaptureItem,
            windows::core::IInspectable,
        >::new(move |_sender, _args| {
            closed_callback.store(true, Ordering::SeqCst);
            Ok(())
        }));

        let (sender, receiver) = sync_channel::<Direct3D11CaptureFrame>(FRAME_CHANNEL_CAPACITY);
        let pool_callback = pool.clone();
        pool.FrameArrived(&TypedEventHandler::<
            Direct3D11CaptureFramePool,
            windows::core::IInspectable,
        >::new(move |_sender, _args| {
            deliver_frame(&pool_callback, &sender);
            Ok(())
        }))
        .map_err(|error| {
            crate::winerror::map_error("wgc", "register_frame_arrived", &error)
        })?;

        session.StartCapture().map_err(|error| {
            crate::winerror::map_error("wgc", "start_capture", &error)
        })?;

        Ok(Self {
            target,
            item,
            pool,
            session,
            receiver,
            closed,
            item_size: (size.Width, size.Height),
            last: None,
        })
    }

    fn has_frame(&self) -> bool {
        self.last.is_some()
    }

    fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    fn closed_error(&self) -> Error {
        match self.target {
            Target::Monitor(_) => Error::monitor_not_found(
                "the monitor capture item was closed during capture; the monitor was \
                 disconnected or its display mode changed",
            ),
            Target::Window(_) => {
                Error::window_not_found("the capture target was closed during capture")
            }
        }
    }

    fn size_matches(&self, image: &CapturedImage) -> bool {
        image.width == self.item_size.0.max(0) as u32
            && image.height == self.item_size.1.max(0) as u32
    }

    /// Waits up to `wait` for a frame and returns the newest available image.
    fn capture(
        &mut self,
        device: &D3dDevice,
        wait: Duration,
    ) -> Result<SessionCapture, Error> {
        if self.is_closed() {
            return Err(self.closed_error());
        }
        let wait_start = Instant::now();
        match self.receiver.recv_timeout(wait) {
            Ok(frame) => {
                let frame_wait = wait_start.elapsed();
                let mut newest = frame;
                while let Ok(next) = self.receiver.try_recv() {
                    let _ = newest.Close();
                    newest = next;
                }
                let copied = copy_frame(device, &newest);
                let _ = newest.Close();
                let (image, buffer_copy) = copied?;
                self.last = Some(image.clone());
                Ok(SessionCapture {
                    image,
                    fresh: true,
                    frame_wait,
                    buffer_copy,
                })
            }
            Err(RecvTimeoutError::Timeout) => {
                let frame_wait = wait_start.elapsed();
                let image = self.last.clone().ok_or_else(|| {
                    Error::timeout("wgc_first_frame", FIRST_FRAME_TIMEOUT)
                })?;
                Ok(SessionCapture {
                    image,
                    fresh: false,
                    frame_wait,
                    buffer_copy: Duration::ZERO,
                })
            }
            Err(RecvTimeoutError::Disconnected) => Err(Error::device_lost(
                "wgc",
                "the frame pool event stream disconnected",
            )),
        }
    }
}

impl Drop for WgcSession {
    fn drop(&mut self) {
        // Stop the capture session before releasing the pool and item.
        let _ = self.session.Close();
        let _ = self.pool.Close();
    }
}

fn item_creation_error(target: Target, error: windows::core::Error) -> Error {
    let mapped = crate::winerror::map_error("wgc", "create_capture_item", &error);
    if let Target::Monitor(raw) = target {
        let still_present = monitor_records()
            .map(|records| {
                records
                    .iter()
                    .any(|record| record.hmonitor.0 as usize as isize == raw)
            })
            .unwrap_or(true);
        if !still_present {
            return Error::monitor_not_found(format!(
                "the monitor capture item could not be created and the monitor is no longer \
                 present in the display topology (native error: {error})"
            ));
        }
    }
    mapped
}

fn deliver_frame(
    pool: &Direct3D11CaptureFramePool,
    sender: &SyncSender<Direct3D11CaptureFrame>,
) {
    if let Ok(frame) = pool.TryGetNextFrame() {
        match sender.try_send(frame) {
            Ok(()) => {}
            Err(TrySendError::Full(frame)) | Err(TrySendError::Disconnected(frame)) => {
                // The consumer is behind or gone. Release the pool buffer
                // immediately instead of growing an unbounded queue.
                let _ = frame.Close();
            }
        }
    }
}

fn copy_frame(
    device: &D3dDevice,
    frame: &Direct3D11CaptureFrame,
) -> Result<(CapturedImage, Duration), Error> {
    let start = Instant::now();
    let surface = frame.Surface().map_err(|error| {
        crate::winerror::map_error("wgc", "frame_surface", &error)
    })?;
    let access: IDirect3DDxgiInterfaceAccess = surface.cast().map_err(|error| {
        crate::winerror::map_error("wgc", "access_frame_surface", &error)
    })?;
    let texture = unsafe { access.GetInterface() }.map_err(|error| {
        crate::winerror::map_error("wgc", "frame_texture", &error)
    })?;
    let image = device.copy_texture(&texture)?;
    Ok((image, start.elapsed()))
}

/// Windows Graphics Capture backend.
pub struct WgcBackend {
    initialized: bool,
    interop: Option<IGraphicsCaptureItemInterop>,
    device: Option<D3dDevice>,
    session: Option<WgcSession>,
    next_frame_id: u64,
    /// Wait used for established sessions; the first frame of a new session
    /// still uses `FIRST_FRAME_TIMEOUT`.
    frame_wait: Duration,
    /// Number of native WGC sessions created. Used to verify that live
    /// captures reuse one session instead of recreating it per frame.
    session_epoch: u64,
}

impl WgcBackend {
    /// Creates an uninitialized WGC backend.
    pub fn new() -> Self {
        Self {
            initialized: false,
            interop: None,
            device: None,
            session: None,
            next_frame_id: 0,
            frame_wait: FRAME_TIMEOUT,
            session_epoch: 0,
        }
    }

    fn ensure_initialized(&self) -> Result<(), Error> {
        if self.initialized {
            Ok(())
        } else {
            Err(Error::backend_unavailable(
                "wgc",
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
            region_capture_window_client: true,
            window_enumeration: true,
            window_capture_full: true,
            window_capture_client: true,
            window_capture_by_handle: true,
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
        self.make_frame_with_window(image, monitor_id, origin_x, origin_y, source, None)
    }

    fn make_frame_with_window(
        &mut self,
        image: CapturedImage,
        monitor_id: MonitorId,
        origin_x: i32,
        origin_y: i32,
        source: CaptureSource,
        window: Option<WindowIdentity>,
    ) -> Result<Frame, Error> {
        let frame_id = self.next_frame_id();
        image.into_frame(
            frame_id,
            crate::monotonic_now_ns(),
            monitor_id,
            origin_x,
            origin_y,
            source,
            window,
        )
    }

    /// Ensures a live session for `target`, recreating it when the target
    /// changed or its size no longer matches the session.
    fn ensure_session(&mut self, target: Target) -> Result<(), Error> {
        let mut recreate = self.session.is_none();
        if let Some(session) = &self.session {
            if session.target != target || session.is_closed() {
                recreate = true;
            } else if let Ok(size) = session.item.Size() {
                if (size.Width, size.Height) != session.item_size {
                    recreate = true;
                }
            } else {
                recreate = true;
            }
        }
        if !recreate {
            return Ok(());
        }

        self.session = None;
        let interop = self.interop.clone().ok_or_else(|| {
            Error::backend_unavailable("wgc", "capture item interop is unavailable")
        })?;
        let device = self.device.as_ref().ok_or_else(|| {
            Error::backend_unavailable("wgc", "Direct3D device is unavailable")
        })?;
        let session = WgcSession::new(&interop, device, target)?;
        self.session = Some(session);
        self.session_epoch = self.session_epoch.wrapping_add(1);
        Ok(())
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
        self.ensure_session(Target::Monitor(record.hmonitor.0 as usize as isize))?;
        let frame_wait = self.frame_wait;
        let device = self.device.as_ref().ok_or_else(|| {
            Error::backend_unavailable("wgc", "Direct3D device is unavailable")
        })?;
        let session = self.session.as_mut().ok_or_else(|| {
            Error::backend_unavailable("wgc", "capture session is unavailable")
        })?;
        let wait = if session.has_frame() {
            frame_wait
        } else {
            FIRST_FRAME_TIMEOUT
        };
        let result = session.capture(device, wait);
        let size_mismatch = match &result {
            Ok(captured) => !session.size_matches(&captured.image),
            Err(_) => false,
        };
        if size_mismatch {
            // The compositor frame does not match the item size; force a new
            // session on the next call instead of reusing inconsistent state.
            self.session = None;
        }
        let captured = result?;
        let telemetry = CaptureTelemetry {
            frame_wait: captured.frame_wait,
            buffer_copy: captured.buffer_copy,
            fresh_frame: captured.fresh,
            native_session_created: self.session_epoch != epoch_before,
        };
        Ok((captured.image, telemetry))
    }

    /// Captures a window natively (never a desktop crop) and returns the image
    /// together with its virtual-desktop origin and window geometry.
    fn capture_window_native(
        &mut self,
        hwnd_value: isize,
        mode: WindowCaptureMode,
        expected: Option<&WindowIdentity>,
    ) -> Result<(CapturedImage, i32, i32, MonitorId, WindowGeometry), Error> {
        self.capture_window_native_timed(hwnd_value, mode, expected)
            .map(|(image, x, y, monitor_id, geom, _telemetry)| {
                (image, x, y, monitor_id, geom)
            })
    }

    fn capture_window_native_timed(
        &mut self,
        hwnd_value: isize,
        mode: WindowCaptureMode,
        expected: Option<&WindowIdentity>,
    ) -> Result<
        (
            CapturedImage,
            i32,
            i32,
            MonitorId,
            WindowGeometry,
            CaptureTelemetry,
        ),
        Error,
    > {
        let geom = match expected {
            Some(expected) => geometry_checked(hwnd(hwnd_value), expected)?,
            None => geometry(hwnd(hwnd_value))?,
        };
        if !geom.is_visible {
            return Err(Error::operation_failed(
                "wgc",
                "capture_window",
                format!(
                    "window 0x{hwnd_value:X} is not visible and cannot be captured"
                ),
            ));
        }

        let epoch_before = self.session_epoch;
        self.ensure_session(Target::Window(hwnd_value))?;
        let frame_wait = self.frame_wait;
        let device = self.device.as_ref().ok_or_else(|| {
            Error::backend_unavailable("wgc", "Direct3D device is unavailable")
        })?;
        let session = self.session.as_mut().ok_or_else(|| {
            Error::backend_unavailable("wgc", "capture session is unavailable")
        })?;
        let wait = if session.has_frame() {
            frame_wait
        } else {
            FIRST_FRAME_TIMEOUT
        };
        let captured = session.capture(device, wait);
        let size_mismatch = match &captured {
            Ok(captured) => !session.size_matches(&captured.image),
            Err(_) => false,
        };
        if size_mismatch {
            self.session = None;
        }
        let captured = captured?;
        let mut telemetry = CaptureTelemetry {
            frame_wait: captured.frame_wait,
            buffer_copy: captured.buffer_copy,
            fresh_frame: captured.fresh,
            native_session_created: self.session_epoch != epoch_before,
        };
        let image = captured.image;

        // Re-read geometry after delivery so origins and client offsets match
        // the current window position as closely as possible, and prove again
        // that the handle still belongs to the same window.
        let geom = match expected {
            Some(expected) => geometry_checked(hwnd(hwnd_value), expected)?,
            None => geometry(hwnd(hwnd_value))?,
        };
        let (origin_x, origin_y) = match mode {
            WindowCaptureMode::FullWindow => {
                ensure_full_window(image.width, image.height, &geom, hwnd_value)?;
                frame_origin(&geom, image.width, image.height)
            }
            WindowCaptureMode::ClientArea => {
                let (offset_x, offset_y) = client_offset(&geom, image.width, image.height);
                if offset_x < 0
                    || offset_y < 0
                    || offset_x as u32 + geom.client_width > image.width
                    || offset_y as u32 + geom.client_height > image.height
                {
                    return Err(Error::operation_failed(
                        "wgc",
                        "capture_window",
                        format!(
                            "client area (offset {offset_x},{offset_y} {}x{}) does not fit \
                             inside the {}x{} captured frame of window 0x{hwnd_value:X}; \
                             the window geometry changed during capture",
                            geom.client_width, geom.client_height, image.width, image.height
                        ),
                    ));
                }
                let crop_start = Instant::now();
                let cropped = image.crop(
                    offset_x,
                    offset_y,
                    geom.client_width,
                    geom.client_height,
                )?;
                telemetry.buffer_copy += crop_start.elapsed();
                let origin = (
                    geom.client_origin_x,
                    geom.client_origin_y,
                );
                return Ok((
                    cropped,
                    origin.0,
                    origin.1,
                    geom.monitor_id,
                    geom,
                    telemetry,
                ));
            }
        };

        Ok((
            image,
            origin_x,
            origin_y,
            geom.monitor_id,
            geom,
            telemetry,
        ))
    }

    fn capture_window_with_fallback(
        &mut self,
        hwnd_value: isize,
        expected: Option<&WindowIdentity>,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        let geom = match expected {
            Some(expected) => geometry_checked(hwnd(hwnd_value), expected)?,
            None => geometry(hwnd(hwnd_value))?,
        };
        if !geom.is_visible {
            return Err(Error::operation_failed(
                "wgc",
                "capture_window",
                format!("window 0x{hwnd_value:X} is not visible"),
            ));
        }

        match self.capture_window_native(hwnd_value, options.mode, expected) {
            Ok((image, origin_x, origin_y, monitor_id, geom)) => self.make_frame_with_window(
                image,
                monitor_id,
                origin_x,
                origin_y,
                CaptureSource::WindowSurface,
                Some(geom.identity),
            ),
            Err(native_error) => {
                let can_fallback = options.allow_desktop_fallback
                    && !matches!(
                        native_error,
                        Error::WindowNotFound { .. }
                            | Error::WindowIdentityChanged { .. }
                            | Error::WindowMinimized { .. }
                            | Error::InvalidArgument { .. }
                    );
                if !can_fallback {
                    return Err(native_error);
                }
                self.capture_window_desktop_fallback_timed(hwnd_value, expected, options.mode)
                    .map(|(frame, _telemetry)| frame)
            }
        }
    }

    /// Explicit, caller-approved fallback: crop the window rectangle from a
    /// monitor capture and label the frame as [`CaptureSource::DesktopRegion`].
    /// The frame still carries the targeted window's identity; the source
    /// makes clear that the pixels are a desktop crop, not a window surface.
    fn capture_window_desktop_fallback_timed(
        &mut self,
        hwnd_value: isize,
        expected: Option<&WindowIdentity>,
        mode: WindowCaptureMode,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        let geom = match expected {
            Some(expected) => geometry_checked(hwnd(hwnd_value), expected)?,
            None => geometry(hwnd(hwnd_value))?,
        };
        let target = match mode {
            WindowCaptureMode::FullWindow => geom.frame_bounds,
            WindowCaptureMode::ClientArea => geom.client_bounds(),
        };
        let record = monitor_by_id(geom.monitor_id)?;
        let monitor_bounds = record.info.bounds();
        let visible = target.intersection(&monitor_bounds).ok_or_else(|| {
            Error::operation_failed(
                "wgc",
                "capture_window_desktop_fallback",
                format!(
                    "window 0x{hwnd_value:X} has no area on its monitor; desktop crop \
                     fallback is impossible"
                ),
            )
        })?;
        let (image, telemetry) = self.capture_monitor_image_timed(&record)?;
        let offset_x = visible.x - record.info.origin_x;
        let offset_y = visible.y - record.info.origin_y;
        let cropped = image.crop(offset_x, offset_y, visible.width, visible.height)?;
        let frame = self.make_frame_with_window(
            cropped,
            record.info.id,
            visible.x,
            visible.y,
            CaptureSource::DesktopRegion,
            Some(geom.identity),
        )?;
        Ok((frame, telemetry))
    }

    fn capture_region_impl(&mut self, region: Rect) -> Result<Frame, Error> {
        if region.is_empty() {
            return Err(Error::invalid_argument(
                "capture region must have a non-zero width and height",
            ));
        }
        match region.space {
            screenshot_core::CoordinateSpace::VirtualDesktop
            | screenshot_core::CoordinateSpace::Monitor(_) => {
                let snapshot = TopologySnapshot::capture()?;
                let record = monitor_containing(region)?;
                let (absolute_x, absolute_y) = match region.space {
                    screenshot_core::CoordinateSpace::VirtualDesktop => (region.x, region.y),
                    screenshot_core::CoordinateSpace::Monitor(_) => (
                        record.info.origin_x + region.x,
                        record.info.origin_y + region.y,
                    ),
                    screenshot_core::CoordinateSpace::WindowClient(_) => unreachable!(),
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
            screenshot_core::CoordinateSpace::WindowClient(window_id) => {
                let identity = resolve_window_identity(window_id).ok_or_else(|| {
                    Error::window_not_found(format!(
                        "window id {} was not issued by this process's window enumeration; \
                         re-enumerate windows and use the returned id",
                        window_id.raw()
                    ))
                })?;
                let hwnd_value = hwnd_from_handle(identity.handle);
                let (image, origin_x, origin_y, monitor_id, geom) = self
                    .capture_window_native(
                        hwnd_value,
                        WindowCaptureMode::ClientArea,
                        Some(&identity),
                    )?;
                let cropped = image.crop(region.x, region.y, region.width, region.height)?;
                self.make_frame_with_window(
                    cropped,
                    monitor_id,
                    origin_x + region.x,
                    origin_y + region.y,
                    CaptureSource::WindowSurface,
                    Some(geom.identity),
                )
            }
        }
    }

    fn capture_virtual_desktop_impl(&mut self) -> Result<Frame, Error> {
        let records = monitor_records()?;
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
        match region.space {
            screenshot_core::CoordinateSpace::VirtualDesktop
            | screenshot_core::CoordinateSpace::Monitor(_) => {
                let snapshot = TopologySnapshot::capture()?;
                let record = monitor_containing(region)?;
                let (absolute_x, absolute_y) = match region.space {
                    screenshot_core::CoordinateSpace::VirtualDesktop => (region.x, region.y),
                    screenshot_core::CoordinateSpace::Monitor(_) => (
                        record.info.origin_x + region.x,
                        record.info.origin_y + region.y,
                    ),
                    screenshot_core::CoordinateSpace::WindowClient(_) => unreachable!(),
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
            screenshot_core::CoordinateSpace::WindowClient(window_id) => {
                let identity = resolve_window_identity(window_id).ok_or_else(|| {
                    Error::window_not_found(format!(
                        "window id {} was not issued by this process's window enumeration; \
                         re-enumerate windows and use the returned id",
                        window_id.raw()
                    ))
                })?;
                let hwnd_value = hwnd_from_handle(identity.handle);
                let (image, origin_x, origin_y, monitor_id, geom, mut telemetry) = self
                    .capture_window_native_timed(
                        hwnd_value,
                        WindowCaptureMode::ClientArea,
                        Some(&identity),
                    )?;
                let crop_start = Instant::now();
                let cropped = image.crop(region.x, region.y, region.width, region.height)?;
                telemetry.buffer_copy += crop_start.elapsed();
                let frame = self.make_frame_with_window(
                    cropped,
                    monitor_id,
                    origin_x + region.x,
                    origin_y + region.y,
                    CaptureSource::WindowSurface,
                    Some(geom.identity),
                )?;
                Ok((frame, telemetry))
            }
        }
    }

    fn capture_window_live_impl(
        &mut self,
        target: WindowCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        let identity = target.identity;
        let hwnd_value = hwnd_from_handle(identity.handle);
        match self.capture_window_native_timed(
            hwnd_value,
            target.options.mode,
            Some(&identity),
        ) {
            Ok((image, origin_x, origin_y, monitor_id, geom, telemetry)) => {
                let frame = self.make_frame_with_window(
                    image,
                    monitor_id,
                    origin_x,
                    origin_y,
                    CaptureSource::WindowSurface,
                    Some(geom.identity),
                )?;
                Ok((frame, telemetry))
            }
            Err(native_error) => {
                let can_fallback = target.options.allow_desktop_fallback
                    && !matches!(
                        native_error,
                        Error::WindowNotFound { .. }
                            | Error::WindowIdentityChanged { .. }
                            | Error::WindowMinimized { .. }
                            | Error::InvalidArgument { .. }
                    );
                if !can_fallback {
                    return Err(native_error);
                }
                self.capture_window_desktop_fallback_timed(
                    hwnd_value,
                    Some(&identity),
                    target.options.mode,
                )
            }
        }
    }
}

impl Default for WgcBackend {
    fn default() -> Self {
        Self::new()
    }
}

fn approx_eq(a: u32, b: u32) -> bool {
    a.abs_diff(b) <= SIZE_TOLERANCE
}

/// Chooses the virtual-desktop origin that corresponds to a captured frame of
/// `width` x `height`.
fn frame_origin(geom: &WindowGeometry, width: u32, height: u32) -> (i32, i32) {
    if approx_eq(width, geom.frame_bounds.width) && approx_eq(height, geom.frame_bounds.height) {
        (geom.frame_bounds.x, geom.frame_bounds.y)
    } else if approx_eq(width, geom.window_bounds.width)
        && approx_eq(height, geom.window_bounds.height)
    {
        (geom.window_bounds.x, geom.window_bounds.y)
    } else if approx_eq(width, geom.client_width) && approx_eq(height, geom.client_height) {
        (geom.client_origin_x, geom.client_origin_y)
    } else {
        (geom.frame_bounds.x, geom.frame_bounds.y)
    }
}

/// Returns the offset of the client area inside a captured frame.
fn client_offset(geom: &WindowGeometry, width: u32, height: u32) -> (i32, i32) {
    let (origin_x, origin_y) = frame_origin(geom, width, height);
    (geom.client_origin_x - origin_x, geom.client_origin_y - origin_y)
}

/// Rejects a `FullWindow` capture that only contains the client area of a
/// window that has non-client chrome.
fn ensure_full_window(
    width: u32,
    height: u32,
    geom: &WindowGeometry,
    hwnd_value: isize,
) -> Result<(), Error> {
    let matches_frame =
        approx_eq(width, geom.frame_bounds.width) && approx_eq(height, geom.frame_bounds.height);
    let matches_window = approx_eq(width, geom.window_bounds.width)
        && approx_eq(height, geom.window_bounds.height);
    let matches_client =
        approx_eq(width, geom.client_width) && approx_eq(height, geom.client_height);
    let window_is_borderless = approx_eq(geom.window_bounds.width, geom.client_width)
        && approx_eq(geom.window_bounds.height, geom.client_height);
    if matches_frame || matches_window || (matches_client && window_is_borderless) {
        return Ok(());
    }
    if matches_client {
        return Err(Error::operation_failed(
            "wgc",
            "capture_window",
            format!(
                "WGC returned only the client area ({}x{}) for window 0x{hwnd_value:X}; \
                 FullWindow (including non-client chrome) is not available for this window",
                width, height
            ),
        ));
    }
    Err(Error::operation_failed(
        "wgc",
        "capture_window",
        format!(
            "captured frame {}x{} does not match window 0x{hwnd_value:X} geometry \
             (frame {}x{}, window {}x{}, client {}x{}); the window may have been resized \
             during capture",
            width,
            height,
            geom.frame_bounds.width,
            geom.frame_bounds.height,
            geom.window_bounds.width,
            geom.window_bounds.height,
            geom.client_width,
            geom.client_height
        ),
    ))
}

impl CaptureBackend for WgcBackend {
    fn name(&self) -> &'static str {
        "wgc"
    }

    fn capabilities(&self) -> BackendCapabilities {
        Self::capabilities_inner()
    }

    fn initialize(&mut self) -> Result<(), Error> {
        if self.initialized {
            return Ok(());
        }
        crate::dpi::ensure_per_monitor_v2()?;
        let device = D3dDevice::create(None, "wgc")?;
        let interop: IGraphicsCaptureItemInterop =
            factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>().map_err(|error| {
                crate::winerror::map_error("wgc", "create_capture_interop", &error)
            })?;
        self.device = Some(device);
        self.interop = Some(interop);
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
        self.capture_region_impl(region)
    }

    fn enumerate_windows(&mut self) -> Result<Vec<WindowInfo>, Error> {
        self.ensure_initialized()?;
        crate::window::enumerate_windows()
    }

    fn capture_window(
        &mut self,
        window_id: WindowId,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        // Id-based capture requires a registered identity. Passing a raw HWND
        // as a WindowId is refused: without the identity snapshot, a recycled
        // handle could not be distinguished from the original window.
        let identity = resolve_window_identity(window_id).ok_or_else(|| {
            Error::window_not_found(format!(
                "window id {} was not issued by this process's window enumeration; \
                 re-enumerate windows and use the returned id",
                window_id.raw()
            ))
        })?;
        self.capture_window_with_fallback(
            hwnd_from_handle(identity.handle),
            Some(&identity),
            options,
        )
    }

    fn capture_window_by_hwnd(
        &mut self,
        hwnd: WindowHandle,
        options: WindowCaptureOptions,
    ) -> Result<Frame, Error> {
        self.ensure_initialized()?;
        // The caller supplied the native handle directly and owns its
        // lifetime. The returned frame is stamped with the identity observed
        // during capture; use capture_window with an enumerated id when the
        // handle must survive across calls.
        self.capture_window_with_fallback(hwnd_from_handle(hwnd), None, options)
    }

    fn shutdown(&mut self) -> Result<(), Error> {
        self.session = None;
        self.device = None;
        self.interop = None;
        self.initialized = false;
        Ok(())
    }
}

impl LiveCaptureBackend for WgcBackend {
    fn capture_live(
        &mut self,
        target: LiveCaptureTarget,
    ) -> Result<(Frame, CaptureTelemetry), Error> {
        self.ensure_initialized()?;
        match target {
            LiveCaptureTarget::Monitor(id) => self.capture_screen_live_impl(id),
            LiveCaptureTarget::Region(region) => self.capture_region_live_impl(region),
            LiveCaptureTarget::Window(target) => self.capture_window_live_impl(target),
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

    fn geometry_with(
        frame: (i32, i32, u32, u32),
        window: (i32, i32, u32, u32),
        client: (i32, i32, u32, u32),
    ) -> WindowGeometry {
        WindowGeometry {
            identity: WindowIdentity::new(
                WindowId::new(1),
                WindowHandle::new(0x100),
                42,
                1_000,
                0,
            ),
            window_bounds: Rect::virtual_desktop(window.0, window.1, window.2, window.3),
            frame_bounds: Rect::virtual_desktop(frame.0, frame.1, frame.2, frame.3),
            client_origin_x: client.0,
            client_origin_y: client.1,
            client_width: client.2,
            client_height: client.3,
            is_visible: true,
            monitor_id: MonitorId::new(1),
        }
    }

    #[test]
    fn frame_origin_uses_dwm_bounds_when_sizes_match() {
        let geom = geometry_with((100, 100, 640, 480), (92, 92, 656, 496), (108, 140, 624, 440));
        assert_eq!(frame_origin(&geom, 640, 480), (100, 100));
        assert_eq!(client_offset(&geom, 640, 480), (8, 40));
    }

    #[test]
    fn frame_origin_handles_client_only_captures() {
        let geom = geometry_with((100, 100, 640, 480), (92, 92, 656, 496), (108, 140, 624, 440));
        assert_eq!(frame_origin(&geom, 624, 440), (108, 140));
        assert_eq!(client_offset(&geom, 624, 440), (0, 0));
        // A client-only frame cannot satisfy FullWindow for a window with chrome.
        assert!(ensure_full_window(624, 440, &geom, 0x1234).is_err());
    }

    #[test]
    fn full_window_accepts_matching_frame_and_window_rectangles() {
        let geom = geometry_with((100, 100, 640, 480), (92, 92, 656, 496), (108, 140, 624, 440));
        assert!(ensure_full_window(640, 480, &geom, 1).is_ok());
        assert!(ensure_full_window(656, 496, &geom, 1).is_ok());
        assert!(ensure_full_window(650, 480, &geom, 1).is_err());
    }

    #[test]
    fn borderless_windows_accept_client_sized_full_window_frames() {
        let geom = geometry_with((100, 100, 400, 300), (100, 100, 400, 300), (100, 100, 400, 300));
        assert!(ensure_full_window(400, 300, &geom, 1).is_ok());
    }

    #[test]
    fn capabilities_include_window_and_region_capture() {
        let caps = WgcBackend::capabilities_inner();
        assert!(caps.screen_capture);
        assert!(caps.virtual_desktop_capture);
        assert!(caps.window_capture_full);
        assert!(caps.window_capture_client);
        assert!(caps.window_capture_by_handle);
        assert!(caps.region_capture_window_client);
        assert!(!caps.hdr_pixel_formats);
    }
}
