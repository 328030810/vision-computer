//! Internal BGRA8 image buffer shared by the capture backends.

use screenshot_core::{
    virtual_desktop_bounds, CaptureSource, Error, Frame, FrameBuffer, FrameParams, MonitorId,
    MonitorInfo, PixelFormat, Rect,
};

/// An owned, top-down BGRA8 image produced by a native capture path.
#[derive(Debug, Clone)]
pub(crate) struct CapturedImage {
    pub width: u32,
    pub height: u32,
    pub stride: u32,
    pub data: Vec<u8>,
    /// Whether the native source format was a floating-point HDR format that
    /// this backend converted to BGRA8.
    pub source_hdr: bool,
}

impl CapturedImage {
    /// Creates an image from tightly packed or padded BGRA8 rows.
    pub(crate) fn new_bgra(
        width: u32,
        height: u32,
        stride: u32,
        data: Vec<u8>,
        source_hdr: bool,
    ) -> Result<Self, Error> {
        let image = Self {
            width,
            height,
            stride,
            data,
            source_hdr,
        };
        image.validate()?;
        Ok(image)
    }

    fn validate(&self) -> Result<(), Error> {
        if self.width == 0 || self.height == 0 {
            return Err(Error::operation_failed(
                "windows",
                "capture",
                "native capture returned an empty image",
            ));
        }
        let min_stride = u64::from(self.width) * 4;
        if u64::from(self.stride) < min_stride {
            return Err(Error::operation_failed(
                "windows",
                "capture",
                format!(
                    "native stride {} is smaller than {} bytes for {} BGRA8 pixels",
                    self.stride, min_stride, self.width
                ),
            ));
        }
        let required = u64::from(self.stride) * u64::from(self.height);
        if required > self.data.len() as u64 {
            return Err(Error::operation_failed(
                "windows",
                "capture",
                format!(
                    "native image buffer is {} bytes, {required} required for {}x{} stride {}",
                    self.data.len(),
                    self.width,
                    self.height,
                    self.stride
                ),
            ));
        }
        Ok(())
    }

    /// Returns the byte offset of a pixel.
    fn offset(&self, x: u32, y: u32) -> usize {
        y as usize * self.stride as usize + x as usize * 4
    }

    /// Copies a rectangle out of this image into a tightly packed image.
    pub(crate) fn crop(
        &self,
        x: i32,
        y: i32,
        width: u32,
        height: u32,
    ) -> Result<CapturedImage, Error> {
        if width == 0 || height == 0 {
            return Err(Error::invalid_argument(
                "capture region must have a non-zero width and height",
            ));
        }
        let right = i64::from(x) + i64::from(width);
        let bottom = i64::from(y) + i64::from(height);
        if x < 0
            || y < 0
            || right > i64::from(self.width)
            || bottom > i64::from(self.height)
        {
            return Err(Error::invalid_argument(format!(
                "capture region ({x},{y},{width}x{height}) is outside the {}x{} captured image",
                self.width, self.height
            )));
        }

        let dst_stride = width * 4;
        let mut data = vec![0u8; dst_stride as usize * height as usize];
        for row in 0..height {
            let src_start = self.offset(x as u32, y as u32 + row);
            let dst_start = row as usize * dst_stride as usize;
            data[dst_start..dst_start + dst_stride as usize]
                .copy_from_slice(&self.data[src_start..src_start + dst_stride as usize]);
        }
        Ok(CapturedImage {
            width,
            height,
            stride: dst_stride,
            data,
            source_hdr: self.source_hdr,
        })
    }

    /// Returns whether every RGB byte is zero (alpha is ignored).
    ///
    /// Used only to identify a driver's blank initialization frame, never to
    /// reject a capture requested by the caller.
    pub(crate) fn is_rgb_black(&self) -> bool {
        for row in 0..self.height as usize {
            let start = row * self.stride as usize;
            let end = start + self.width as usize * 4;
            let Some(row) = self.data.get(start..end) else {
                return false;
            };
            for pixel in row.chunks_exact(4) {
                if pixel[0] != 0 || pixel[1] != 0 || pixel[2] != 0 {
                    return false;
                }
            }
        }
        true
    }

    /// Consumes the image and wraps it in a validated core [`Frame`].
    pub(crate) fn into_frame(
        self,
        frame_id: u64,
        timestamp_ns: u64,
        monitor_id: MonitorId,
        origin_x: i32,
        origin_y: i32,
        capture_source: CaptureSource,
        window: Option<screenshot_core::WindowIdentity>,
    ) -> Result<Frame, Error> {
        Frame::new(
            FrameParams {
                frame_id,
                width: self.width,
                height: self.height,
                stride: self.stride,
                pixel_format: PixelFormat::Bgra8,
                timestamp_ns,
                monitor_id,
                origin_x,
                origin_y,
                capture_source,
                window,
            },
            FrameBuffer::new(self.data),
        )
    }

    /// Composes one image per monitor into a virtual-desktop image.
    ///
    /// `monitors` and `images` must be in the same order and the image size
    /// must equal the monitor's physical size. The destination covers the
    /// bounding rectangle of all monitors. Positions not covered by any
    /// monitor are filled with opaque black; every other pixel is copied from
    /// the corresponding real monitor image.
    ///
    /// Returns the composed image and the virtual-desktop bounds it covers.
    pub(crate) fn compose_virtual_desktop(
        monitors: &[MonitorInfo],
        images: &[CapturedImage],
    ) -> Result<(CapturedImage, Rect), Error> {
        if monitors.is_empty() || monitors.len() != images.len() {
            return Err(Error::invalid_argument(format!(
                "virtual-desktop composition needs one image per monitor \
                 ({} monitors, {} images)",
                monitors.len(),
                images.len()
            )));
        }
        let bounds = virtual_desktop_bounds(monitors).ok_or_else(|| {
            Error::operation_failed(
                "windows",
                "compose_virtual_desktop",
                "the monitor bounding rectangle overflows the coordinate range",
            )
        })?;
        let stride = bounds.width.checked_mul(4).ok_or_else(|| {
            Error::operation_failed(
                "windows",
                "compose_virtual_desktop",
                "virtual-desktop row size overflow",
            )
        })?;
        let len = u64::from(stride)
            .checked_mul(u64::from(bounds.height))
            .and_then(|bytes| usize::try_from(bytes).ok())
            .ok_or_else(|| {
                Error::operation_failed(
                    "windows",
                    "compose_virtual_desktop",
                    format!(
                        "virtual-desktop buffer of {}x{} pixels is too large",
                        bounds.width, bounds.height
                    ),
                )
            })?;
        let mut data = vec![0u8; len];
        // Unexplored positions are opaque black. Missing desktop pixels are
        // represented as black rather than transparent so that consumers that
        // ignore alpha still see a defined color.
        for pixel in data.chunks_exact_mut(4) {
            pixel[3] = 255;
        }

        let mut source_hdr = false;
        for (monitor, image) in monitors.iter().zip(images) {
            if image.width != monitor.width || image.height != monitor.height {
                return Err(Error::operation_failed(
                    "windows",
                    "compose_virtual_desktop",
                    format!(
                        "monitor {} ({}) is {}x{} but its captured image is {}x{}",
                        monitor.id,
                        monitor.name,
                        monitor.width,
                        monitor.height,
                        image.width,
                        image.height
                    ),
                ));
            }
            let dest_x = monitor.origin_x - bounds.x;
            let dest_y = monitor.origin_y - bounds.y;
            if dest_x < 0
                || dest_y < 0
                || dest_x as u32 + monitor.width > bounds.width
                || dest_y as u32 + monitor.height > bounds.height
            {
                return Err(Error::operation_failed(
                    "windows",
                    "compose_virtual_desktop",
                    format!(
                        "monitor {} at ({},{}) falls outside virtual-desktop bounds \
                         ({},{} {}x{})",
                        monitor.id,
                        monitor.origin_x,
                        monitor.origin_y,
                        bounds.x,
                        bounds.y,
                        bounds.width,
                        bounds.height
                    ),
                ));
            }
            source_hdr |= image.source_hdr;
            let row_bytes = monitor.width as usize * 4;
            for row in 0..monitor.height {
                let src_start = row as usize * image.stride as usize;
                let dst_start = (dest_y as usize + row as usize) * stride as usize
                    + dest_x as usize * 4;
                data[dst_start..dst_start + row_bytes]
                    .copy_from_slice(&image.data[src_start..src_start + row_bytes]);
            }
        }

        Ok((
            CapturedImage {
                width: bounds.width,
                height: bounds.height,
                stride,
                data,
                source_hdr,
            },
            bounds,
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn image(width: u32, height: u32) -> CapturedImage {
        // Pixels encode their (x, y) position so crops can be verified.
        let mut data = Vec::new();
        for y in 0..height {
            for x in 0..width {
                data.extend_from_slice(&[
                    x as u8,
                    y as u8,
                    0,
                    255,
                ]);
            }
        }
        CapturedImage::new_bgra(width, height, width * 4, data, false).unwrap()
    }

    #[test]
    fn crop_copies_the_requested_rectangle() {
        let source = image(8, 6);
        let cropped = source.crop(2, 1, 3, 4).unwrap();

        assert_eq!((cropped.width, cropped.height, cropped.stride), (3, 4, 12));
        assert_eq!(cropped.data.len(), 48);
        assert_eq!(&cropped.data[0..4], &[2, 1, 0, 255]);
        assert_eq!(&cropped.data[12..16], &[2, 2, 0, 255]);
        assert_eq!(&cropped.data[44..48], &[4, 4, 0, 255]);
    }

    #[test]
    fn crop_rejects_out_of_bounds_rectangles() {
        let source = image(4, 4);
        assert!(matches!(
            source.crop(-1, 0, 2, 2),
            Err(Error::InvalidArgument { .. })
        ));
        assert!(matches!(
            source.crop(3, 0, 2, 2),
            Err(Error::InvalidArgument { .. })
        ));
        assert!(matches!(
            source.crop(0, 0, 0, 2),
            Err(Error::InvalidArgument { .. })
        ));
        assert!(matches!(
            source.crop(0, 3, 2, 2),
            Err(Error::InvalidArgument { .. })
        ));
    }

    #[test]
    fn padded_rows_are_cropped_correctly() {
        // 2x2 image with 4 bytes of padding per row.
        let mut data = Vec::new();
        data.extend_from_slice(&[1, 2, 3, 4, 5, 6, 7, 8, 0xAA, 0xAA, 0xAA, 0xAA]);
        data.extend_from_slice(&[9, 10, 11, 12, 13, 14, 15, 16, 0xAA, 0xAA, 0xAA, 0xAA]);
        let source = CapturedImage::new_bgra(2, 2, 12, data, false).unwrap();

        let cropped = source.crop(1, 1, 1, 1).unwrap();
        assert_eq!(cropped.data, vec![13, 14, 15, 16]);
    }

    #[test]
    fn padding_is_not_treated_as_pixels_by_black_detection() {
        let data = vec![0u8; 4 * 2 * 3];
        let source = CapturedImage::new_bgra(2, 2, 12, data, true).unwrap();
        assert!(source.is_rgb_black());

        let mut data = vec![0u8; 4 * 2 * 3];
        data[5] = 1; // green byte of the second pixel
        let source = CapturedImage::new_bgra(2, 2, 12, data, true).unwrap();
        assert!(!source.is_rgb_black());
    }

    #[test]
    fn invalid_layouts_are_rejected() {
        assert!(CapturedImage::new_bgra(0, 2, 0, vec![0; 32], false).is_err());
        assert!(CapturedImage::new_bgra(2, 2, 4, vec![0; 32], false).is_err());
        assert!(CapturedImage::new_bgra(2, 2, 8, vec![0; 8], false).is_err());
    }

    fn solid_image(width: u32, height: u32, color: [u8; 4]) -> CapturedImage {
        let mut data = Vec::with_capacity(width as usize * height as usize * 4);
        for _ in 0..width * height {
            data.extend_from_slice(&color);
        }
        CapturedImage::new_bgra(width, height, width * 4, data, false).unwrap()
    }

    fn monitor(
        id: u64,
        x: i32,
        y: i32,
        width: u32,
        height: u32,
    ) -> MonitorInfo {
        MonitorInfo {
            id: MonitorId::new(id),
            name: format!("\\\\.\\DISPLAY{id}"),
            width,
            height,
            origin_x: x,
            origin_y: y,
            dpi_x: 96,
            dpi_y: 96,
            is_primary: id == 1,
        }
    }

    #[test]
    fn composition_places_each_monitor_at_its_origin() {
        let monitors = [
            monitor(1, 0, 0, 2, 2),
            monitor(2, -3, 0, 3, 2),
        ];
        let images = [
            solid_image(2, 2, [10, 20, 30, 255]),
            solid_image(3, 2, [40, 50, 60, 255]),
        ];
        let (composed, bounds) =
            CapturedImage::compose_virtual_desktop(&monitors, &images).unwrap();

        assert_eq!(bounds, Rect::virtual_desktop(-3, 0, 5, 2));
        assert_eq!((composed.width, composed.height, composed.stride), (5, 2, 20));
        // Left 3 pixels come from monitor 2 (negative origin), right 2 from
        // monitor 1.
        assert_eq!(&composed.data[0..4], &[40, 50, 60, 255]);
        assert_eq!(&composed.data[2 * 4..2 * 4 + 4], &[40, 50, 60, 255]);
        assert_eq!(&composed.data[3 * 4..3 * 4 + 4], &[10, 20, 30, 255]);
        assert_eq!(&composed.data[4 * 4..4 * 4 + 4], &[10, 20, 30, 255]);
    }

    #[test]
    fn composition_handles_vertical_layouts() {
        let monitors = [
            monitor(1, 0, 0, 2, 1),
            monitor(2, 0, -2, 2, 2),
        ];
        let images = [
            solid_image(2, 1, [1, 2, 3, 255]),
            solid_image(2, 2, [9, 8, 7, 255]),
        ];
        let (composed, bounds) =
            CapturedImage::compose_virtual_desktop(&monitors, &images).unwrap();
        assert_eq!(bounds, Rect::virtual_desktop(0, -2, 2, 3));
        // Row 0 and row 1 are the upper monitor; row 2 is the lower one.
        assert_eq!(&composed.data[0..4], &[9, 8, 7, 255]);
        assert_eq!(&composed.data[8..12], &[9, 8, 7, 255]);
        assert_eq!(&composed.data[16..20], &[1, 2, 3, 255]);
    }

    #[test]
    fn composition_fills_gaps_with_opaque_black() {
        let monitors = [
            monitor(1, 0, 0, 2, 2),
            monitor(2, 4, 0, 2, 2),
        ];
        let images = [
            solid_image(2, 2, [255, 0, 0, 255]),
            solid_image(2, 2, [0, 0, 255, 255]),
        ];
        let (composed, bounds) =
            CapturedImage::compose_virtual_desktop(&monitors, &images).unwrap();
        assert_eq!(bounds, Rect::virtual_desktop(0, 0, 6, 2));
        // Gap columns 2 and 3 are opaque black.
        assert_eq!(&composed.data[2 * 4..3 * 4], &[0, 0, 0, 255]);
        assert_eq!(&composed.data[3 * 4..4 * 4], &[0, 0, 0, 255]);
        // Right monitor starts at column 4.
        assert_eq!(&composed.data[4 * 4..5 * 4], &[0, 0, 255, 255]);
    }

    #[test]
    fn composition_rejects_size_mismatches_and_empty_inputs() {
        let monitors = [monitor(1, 0, 0, 2, 2), monitor(2, 2, 0, 3, 2)];
        let images = [solid_image(2, 2, [0, 0, 0, 255])];
        assert!(CapturedImage::compose_virtual_desktop(&monitors, &images).is_err());
        let wrong = [solid_image(2, 2, [0; 4]), solid_image(2, 2, [0; 4])];
        assert!(CapturedImage::compose_virtual_desktop(&monitors, &wrong).is_err());
        assert!(CapturedImage::compose_virtual_desktop(&[], &[]).is_err());
    }
}
