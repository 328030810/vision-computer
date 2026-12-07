//! Frames, owned pixel buffers, and frame metadata.

use crate::error::Error;
use crate::geometry::Rect;
use crate::monitor::MonitorId;
use crate::pixel_format::PixelFormat;
use crate::window::{WindowId, WindowIdentity};
use std::fmt;

/// Describes what a frame was actually captured from.
///
/// This is provenance metadata, not a backend name. Feedback layers combine it
/// with [`crate::CaptureBackend::name`] to report a capture source such as
/// `WGC_Window` or `DXGI_Desktop`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[non_exhaustive]
pub enum CaptureSource {
    /// A direct capture of a monitor or display output.
    MonitorOutput,
    /// Pixels cropped from a desktop or monitor capture. This is not an
    /// independent window capture, even when the rectangle happens to match a
    /// window. Region captures report this source, and so does the explicitly
    /// opted-in desktop-crop fallback for window capture.
    DesktopRegion,
    /// A direct capture of a window surface, independent of desktop
    /// occlusion when the backend supports it.
    WindowSurface,
    /// A composition of independent per-monitor captures into one frame that
    /// covers the bounding rectangle of the virtual desktop.
    ///
    /// Every pixel is copied from a real monitor capture. Areas of the
    /// bounding rectangle that are not covered by any monitor are filled with
    /// opaque black, because those positions do not exist on the desktop.
    VirtualDesktopComposite,
}

impl fmt::Display for CaptureSource {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::MonitorOutput => "monitor output",
            Self::DesktopRegion => "desktop region",
            Self::WindowSurface => "window surface",
            Self::VirtualDesktopComposite => "virtual desktop composite",
        })
    }
}

/// Metadata required to construct a [`Frame`].
///
/// The layout fields are validated by [`Frame::new`]. Keeping them in a
/// dedicated value type keeps frame construction readable and makes it easy to
/// reuse the metadata when publishing frame information later.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FrameParams {
    /// Monotonically increasing identifier assigned by the backend. Frame ids
    /// must never be reused within a backend session.
    pub frame_id: u64,
    /// Frame width in physical pixels.
    pub width: u32,
    /// Frame height in physical pixels.
    pub height: u32,
    /// Bytes per row, including any row padding. Must be at least
    /// `width * bytes_per_pixel`.
    pub stride: u32,
    /// Pixel layout of the buffer.
    pub pixel_format: PixelFormat,
    /// Monotonic-clock timestamp in nanoseconds. Only differences between
    /// timestamps from the same clock are meaningful.
    pub timestamp_ns: u64,
    /// Monitor associated with this frame.
    pub monitor_id: MonitorId,
    /// Left edge of the frame in virtual-desktop physical pixels. May be
    /// negative.
    pub origin_x: i32,
    /// Top edge of the frame in virtual-desktop physical pixels. May be
    /// negative.
    pub origin_y: i32,
    /// What the frame was actually captured from.
    pub capture_source: CaptureSource,
    /// Identity of the window this frame was captured from, when the request
    /// targeted a window.
    ///
    /// This is present for native window-surface captures **and** for the
    /// explicitly opted-in desktop-crop fallback, so consumers can always tell
    /// which window a frame was requested for. Combine it with
    /// [`capture_source`](Self::capture_source) to distinguish a real window
    /// capture ([`CaptureSource::WindowSurface`]) from a desktop crop
    /// ([`CaptureSource::DesktopRegion`]). `None` for desktop, monitor, and
    /// region captures that did not target a window.
    pub window: Option<WindowIdentity>,
}

/// An owned, immutable buffer of pixel bytes.
///
/// `FrameBuffer` owns its allocation and is moved into a [`Frame`] without
/// copying. It deliberately does not implement `Clone`: duplicating a
/// multi-megabyte frame must be an explicit decision
/// ([`FrameBuffer::copy_from_slice`]) or the frame must be shared through an
/// `Arc<Frame>`. Borrowed views returned by [`FrameBuffer::as_slice`] live only
/// as long as the buffer.
pub struct FrameBuffer {
    bytes: Vec<u8>,
}

impl FrameBuffer {
    /// Takes ownership of an existing vector without copying its contents.
    pub fn new(bytes: Vec<u8>) -> Self {
        Self { bytes }
    }

    /// Creates a zero-filled buffer of `len` bytes.
    pub fn zeroed(len: usize) -> Self {
        Self {
            bytes: vec![0; len],
        }
    }

    /// Creates a buffer by explicitly copying `source`.
    pub fn copy_from_slice(source: &[u8]) -> Self {
        Self {
            bytes: source.to_vec(),
        }
    }

    /// Returns the buffer contents as a byte slice.
    pub fn as_slice(&self) -> &[u8] {
        &self.bytes
    }

    /// Returns the buffer length in bytes.
    pub fn len(&self) -> usize {
        self.bytes.len()
    }

    /// Returns whether the buffer contains no bytes.
    pub fn is_empty(&self) -> bool {
        self.bytes.is_empty()
    }

    /// Consumes the buffer and returns its vector without copying.
    pub fn into_vec(self) -> Vec<u8> {
        self.bytes
    }
}

impl From<Vec<u8>> for FrameBuffer {
    fn from(bytes: Vec<u8>) -> Self {
        Self::new(bytes)
    }
}

impl AsRef<[u8]> for FrameBuffer {
    fn as_ref(&self) -> &[u8] {
        self.as_slice()
    }
}

impl fmt::Debug for FrameBuffer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("FrameBuffer")
            .field("len", &self.bytes.len())
            .finish()
    }
}

/// A single captured image and its metadata.
///
/// Pixels are stored top-down, beginning at the top-left pixel. The buffer is
/// owned by the frame, so the frame can be moved without copying pixel data.
/// Row padding is never interpreted as pixels; use [`Frame::row`] to read a
/// row without padding.
pub struct Frame {
    params: FrameParams,
    data: FrameBuffer,
}

impl Frame {
    /// Creates a frame and validates its layout against `data`.
    ///
    /// Validation requires a non-zero width and height, a `stride` of at least
    /// `width * bytes_per_pixel`, and a buffer of at least `stride * height`
    /// bytes. Extra trailing bytes are allowed and preserved.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] when the layout is invalid or the
    /// buffer is too small. The size arithmetic is checked and cannot panic.
    pub fn new(params: FrameParams, data: FrameBuffer) -> Result<Self, Error> {
        let required = Self::required_buffer_len(
            params.width,
            params.height,
            params.stride,
            params.pixel_format,
        )?;

        if data.len() < required {
            return Err(Error::invalid_argument(format!(
                "frame buffer is too small: {} bytes provided, {required} required for \
                 {}x{} {} with stride {}",
                data.len(),
                params.width,
                params.height,
                params.pixel_format,
                params.stride
            )));
        }

        Ok(Self { params, data })
    }

    /// Returns the minimum valid stride in bytes for `width` pixels.
    ///
    /// This is `width * bytes_per_pixel`; real strides may be larger to
    /// satisfy alignment or pitch requirements.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] when `width` is zero or the
    /// multiplication overflows a `u32`.
    pub fn min_stride(width: u32, pixel_format: PixelFormat) -> Result<u32, Error> {
        if width == 0 {
            return Err(Error::invalid_argument(
                "frame width must be greater than zero",
            ));
        }

        width
            .checked_mul(pixel_format.bytes_per_pixel())
            .ok_or_else(|| {
                Error::invalid_argument(format!(
                    "row size for {width} pixels of {pixel_format} overflows a u32 stride"
                ))
            })
    }

    /// Returns the minimum buffer length in bytes for a frame layout.
    ///
    /// The result is `stride * height`, checked against `usize` so that
    /// allocating or validating a frame cannot overflow.
    ///
    /// # Errors
    ///
    /// Returns [`Error::InvalidArgument`] when the dimensions are zero, the
    /// stride is below the minimum, or the total size does not fit in `usize`.
    pub fn required_buffer_len(
        width: u32,
        height: u32,
        stride: u32,
        pixel_format: PixelFormat,
    ) -> Result<usize, Error> {
        if width == 0 || height == 0 {
            return Err(Error::invalid_argument(
                "frame width and height must be greater than zero",
            ));
        }

        let min_stride = Self::min_stride(width, pixel_format)?;
        if stride < min_stride {
            return Err(Error::invalid_argument(format!(
                "stride {stride} is smaller than the minimum {min_stride} bytes \
                 for {width} pixels of {pixel_format}"
            )));
        }

        let required = u64::from(stride) * u64::from(height);
        usize::try_from(required).map_err(|_| {
            Error::invalid_argument(format!(
                "frame buffer size of {required} bytes does not fit in usize"
            ))
        })
    }

    /// Returns a copy of the frame's metadata.
    pub fn params(&self) -> FrameParams {
        self.params
    }

    /// Returns the backend-assigned frame id.
    pub fn frame_id(&self) -> u64 {
        self.params.frame_id
    }

    /// Returns the frame width in physical pixels.
    pub fn width(&self) -> u32 {
        self.params.width
    }

    /// Returns the frame height in physical pixels.
    pub fn height(&self) -> u32 {
        self.params.height
    }

    /// Returns the number of bytes per row, including padding.
    pub fn stride(&self) -> u32 {
        self.params.stride
    }

    /// Returns the pixel format of the buffer.
    pub fn pixel_format(&self) -> PixelFormat {
        self.params.pixel_format
    }

    /// Returns the monotonic timestamp in nanoseconds.
    pub fn timestamp_ns(&self) -> u64 {
        self.params.timestamp_ns
    }

    /// Returns the monitor associated with the frame.
    pub fn monitor_id(&self) -> MonitorId {
        self.params.monitor_id
    }

    /// Returns the left edge in virtual-desktop physical pixels.
    pub fn origin_x(&self) -> i32 {
        self.params.origin_x
    }

    /// Returns the top edge in virtual-desktop physical pixels.
    pub fn origin_y(&self) -> i32 {
        self.params.origin_y
    }

    /// Returns what the frame was captured from.
    pub fn capture_source(&self) -> CaptureSource {
        self.params.capture_source
    }

    /// Returns the identity of the targeted window, if this was a window
    /// capture.
    pub fn window_identity(&self) -> Option<WindowIdentity> {
        self.params.window
    }

    /// Returns the backend-assigned id of the targeted window, if any.
    pub fn window_id(&self) -> Option<WindowId> {
        self.params.window.map(|identity| identity.id)
    }

    /// Returns the frame's position and size as a virtual-desktop rectangle.
    ///
    /// For window captures this is the position of the captured area (full
    /// window or client area) in virtual-desktop physical pixels.
    pub fn origin_rect(&self) -> Rect {
        Rect::virtual_desktop(
            self.params.origin_x,
            self.params.origin_y,
            self.params.width,
            self.params.height,
        )
    }

    /// Returns the number of pixels in the frame (`width * height`).
    pub fn pixel_count(&self) -> u64 {
        u64::from(self.params.width) * u64::from(self.params.height)
    }

    /// Returns the row length in bytes without stride padding.
    ///
    /// This is `width * bytes_per_pixel`.
    pub fn row_bytes(&self) -> usize {
        self.params.width as usize * self.params.pixel_format.bytes_per_pixel() as usize
    }

    /// Returns one row's pixels without stride padding.
    ///
    /// The returned slice is exactly [`Frame::row_bytes`] long. It returns
    /// `None` when `y >= height`.
    pub fn row(&self, y: u32) -> Option<&[u8]> {
        if y >= self.params.height {
            return None;
        }

        let start = self.params.stride as usize * y as usize;
        let end = start + self.row_bytes();
        self.data.as_slice().get(start..end)
    }

    /// Returns the owned pixel buffer.
    pub fn data(&self) -> &FrameBuffer {
        &self.data
    }

    /// Returns the entire buffer, including row padding and trailing bytes.
    pub fn bytes(&self) -> &[u8] {
        self.data.as_slice()
    }

    /// Consumes the frame and returns its pixel buffer without copying.
    pub fn into_data(self) -> FrameBuffer {
        self.data
    }
}

impl fmt::Debug for Frame {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Frame")
            .field("params", &self.params)
            .field("data_len", &self.data.len())
            .finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn params(width: u32, height: u32, stride: u32, pixel_format: PixelFormat) -> FrameParams {
        FrameParams {
            frame_id: 7,
            width,
            height,
            stride,
            pixel_format,
            timestamp_ns: 1_234_567,
            monitor_id: MonitorId::new(3),
            origin_x: -1920,
            origin_y: -100,
            capture_source: CaptureSource::MonitorOutput,
            window: None,
        }
    }

    fn assert_invalid<T: std::fmt::Debug>(result: Result<T, Error>) {
        match result {
            Err(Error::InvalidArgument { .. }) => {}
            other => panic!("expected InvalidArgument, got {other:?}"),
        }
    }

    #[test]
    fn valid_frame_exposes_all_metadata() {
        let frame = Frame::new(
            params(3, 2, 16, PixelFormat::Bgra8),
            FrameBuffer::zeroed(32),
        )
        .expect("valid frame");

        assert_eq!(frame.frame_id(), 7);
        assert_eq!(frame.width(), 3);
        assert_eq!(frame.height(), 2);
        assert_eq!(frame.stride(), 16);
        assert_eq!(frame.pixel_format(), PixelFormat::Bgra8);
        assert_eq!(frame.timestamp_ns(), 1_234_567);
        assert_eq!(frame.monitor_id(), MonitorId::new(3));
        assert_eq!(frame.origin_x(), -1920);
        assert_eq!(frame.origin_y(), -100);
        assert_eq!(frame.capture_source(), CaptureSource::MonitorOutput);
        assert_eq!(frame.window_identity(), None);
        assert_eq!(frame.window_id(), None);
        assert_eq!(frame.params(), params(3, 2, 16, PixelFormat::Bgra8));
        assert_eq!(frame.row_bytes(), 12);
        assert_eq!(frame.pixel_count(), 6);
        assert_eq!(
            frame.origin_rect(),
            Rect::virtual_desktop(-1920, -100, 3, 2)
        );
        assert_eq!(frame.data().len(), 32);
        assert_eq!(frame.bytes().len(), 32);
    }

    #[test]
    fn rows_skip_stride_padding() {
        let row0: Vec<u8> = (0u8..8).collect();
        let row1: Vec<u8> = (12u8..20).collect();
        let row2: Vec<u8> = (24u8..32).collect();
        let data: Vec<u8> = (0u8..36).collect();
        let frame = Frame::new(
            params(2, 3, 12, PixelFormat::Bgra8),
            FrameBuffer::new(data),
        )
        .expect("valid frame");

        assert_eq!(frame.row(0).unwrap(), row0.as_slice());
        assert_eq!(frame.row(1).unwrap(), row1.as_slice());
        assert_eq!(frame.row(2).unwrap(), row2.as_slice());
        assert!(frame.row(3).is_none());
        assert!(frame.row(u32::MAX).is_none());
    }

    #[test]
    fn rows_use_the_pixel_format_width() {
        let frame = Frame::new(
            params(5, 2, 20, PixelFormat::Rgb8),
            FrameBuffer::zeroed(40),
        )
        .expect("valid frame");

        assert_eq!(frame.row_bytes(), 15);
        assert_eq!(frame.row(0).unwrap().len(), 15);
        assert_eq!(frame.row(1).unwrap().len(), 15);
        assert!(frame.row(2).is_none());
    }

    #[test]
    fn buffers_larger_than_required_are_accepted() {
        let frame = Frame::new(
            params(2, 2, 8, PixelFormat::Bgra8),
            FrameBuffer::zeroed(100),
        )
        .expect("valid frame");

        assert_eq!(frame.bytes().len(), 100);
        assert_eq!(frame.row(1).unwrap().len(), 8);
    }

    #[test]
    fn zero_dimensions_are_rejected() {
        assert_invalid(Frame::new(
            params(0, 2, 16, PixelFormat::Bgra8),
            FrameBuffer::zeroed(0),
        ));
        assert_invalid(Frame::new(
            params(4, 0, 16, PixelFormat::Bgra8),
            FrameBuffer::zeroed(0),
        ));
        assert_invalid(Frame::required_buffer_len(
            0,
            1,
            0,
            PixelFormat::Bgra8,
        ));
    }

    #[test]
    fn shortcut_stride_is_rejected() {
        let result = Frame::new(
            params(4, 2, 15, PixelFormat::Bgra8),
            FrameBuffer::zeroed(32),
        );

        match result {
            Err(Error::InvalidArgument { detail }) => {
                assert!(detail.contains("stride"), "unexpected detail: {detail}");
            }
            other => panic!("expected InvalidArgument, got {other:?}"),
        }
    }

    #[test]
    fn short_buffers_are_rejected() {
        let result = Frame::new(
            params(4, 2, 16, PixelFormat::Bgra8),
            FrameBuffer::zeroed(31),
        );

        match result {
            Err(Error::InvalidArgument { detail }) => {
                assert!(detail.contains("too small"), "unexpected detail: {detail}");
            }
            other => panic!("expected InvalidArgument, got {other:?}"),
        }
    }

    #[test]
    fn overflowing_layouts_are_rejected_without_panicking() {
        assert_invalid(Frame::min_stride(u32::MAX, PixelFormat::Bgra8));
        assert_invalid(Frame::required_buffer_len(
            u32::MAX,
            1,
            u32::MAX,
            PixelFormat::Bgra8,
        ));
    }

    #[test]
    fn minimum_stride_and_buffer_length_are_computed() {
        assert_eq!(
            Frame::min_stride(1920, PixelFormat::Bgra8).unwrap(),
            7680
        );
        assert_eq!(
            Frame::required_buffer_len(1920, 1080, 7680, PixelFormat::Bgra8).unwrap(),
            8_294_400
        );
        assert_eq!(
            Frame::required_buffer_len(1920, 1080, 8192, PixelFormat::Bgra8).unwrap(),
            8_847_360
        );
        assert_eq!(
            Frame::min_stride(5, PixelFormat::Rgb8).unwrap(),
            15
        );
        assert_invalid(Frame::required_buffer_len(
            1920,
            1080,
            7679,
            PixelFormat::Bgra8,
        ));
    }

    #[test]
    fn data_can_be_taken_back_without_copying() {
        let frame = Frame::new(
            params(2, 1, 8, PixelFormat::Bgra8),
            FrameBuffer::new(vec![1, 2, 3, 4, 5, 6, 7, 8]),
        )
        .expect("valid frame");

        assert_eq!(frame.into_data().into_vec(), vec![1, 2, 3, 4, 5, 6, 7, 8]);
    }

    #[test]
    fn window_frames_carry_window_identity_metadata() {
        use crate::window::{WindowHandle, WindowId, WindowIdentity};

        let identity = WindowIdentity::from_class_name(
            WindowId::new(9),
            WindowHandle::new(0x1234),
            42,
            7_000,
            "Notepad",
        );
        let mut frame_params = params(4, 2, 16, PixelFormat::Bgra8);
        frame_params.capture_source = CaptureSource::WindowSurface;
        frame_params.window = Some(identity);
        let frame = Frame::new(frame_params, FrameBuffer::zeroed(32)).expect("valid frame");

        assert_eq!(frame.window_identity(), Some(identity));
        assert_eq!(frame.window_id(), Some(WindowId::new(9)));
        assert_eq!(frame.capture_source(), CaptureSource::WindowSurface);
    }

    #[test]
    fn capture_source_display_is_descriptive() {
        assert_eq!(
            CaptureSource::MonitorOutput.to_string(),
            "monitor output"
        );
        assert_eq!(CaptureSource::DesktopRegion.to_string(), "desktop region");
        assert_eq!(CaptureSource::WindowSurface.to_string(), "window surface");
    }

    #[test]
    fn buffer_constructors_and_views_work() {
        let from_vec = FrameBuffer::from(vec![1, 2, 3]);
        assert_eq!(from_vec.as_slice(), &[1, 2, 3]);
        assert_eq!(from_vec.as_ref(), &[1, 2, 3]);
        assert_eq!(from_vec.len(), 3);
        assert!(!from_vec.is_empty());
        assert_eq!(from_vec.into_vec(), vec![1, 2, 3]);

        let zeroed = FrameBuffer::zeroed(4);
        assert_eq!(zeroed.as_slice(), &[0, 0, 0, 0]);

        let copied = FrameBuffer::copy_from_slice(&[9, 8, 7]);
        assert_eq!(copied.as_slice(), &[9, 8, 7]);

        let empty = FrameBuffer::new(Vec::new());
        assert!(empty.is_empty());
        assert_eq!(empty.len(), 0);
    }

    #[test]
    fn buffer_debug_does_not_dump_pixels() {
        let debug = format!("{:?}", FrameBuffer::zeroed(1_000_000));
        assert_eq!(debug, "FrameBuffer { len: 1000000 }");
    }

    #[test]
    fn frame_debug_is_compact() {
        let frame = Frame::new(
            params(1000, 1000, 4000, PixelFormat::Bgra8),
            FrameBuffer::zeroed(4_000_000),
        )
        .expect("valid frame");
        let debug = format!("{frame:?}");

        assert!(debug.starts_with("Frame {"));
        assert!(debug.contains("data_len: 4000000"));
        assert!(debug.len() < 500, "debug output was {} bytes", debug.len());
    }
}
