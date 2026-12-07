//! Pixel formats understood by the frame data model.

use std::fmt;

/// Layout of pixels in a [`crate::FrameBuffer`].
///
/// All variants are packed with no per-pixel padding. Rows may still contain
/// padding after the last pixel; see [`crate::Frame::stride`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
pub enum PixelFormat {
    /// 8-bit blue, green, red, alpha. The default capture format on Windows.
    #[default]
    Bgra8,
    /// 8-bit red, green, blue, alpha.
    Rgba8,
    /// 8-bit blue, green, red; no alpha channel.
    Bgr8,
    /// 8-bit red, green, blue; no alpha channel.
    Rgb8,
    /// Four 16-bit IEEE 754 half-floats in R, G, B, A order.
    ///
    /// DXGI uses this format for HDR/advanced-color desktop frames. Converting
    /// these frames into a display format is a backend responsibility, but the
    /// core carries the format so callers can identify them.
    R16G16B16A16Float,
}

impl PixelFormat {
    /// Returns the number of bytes occupied by one pixel.
    pub const fn bytes_per_pixel(self) -> u32 {
        match self {
            Self::Bgra8 | Self::Rgba8 => 4,
            Self::Bgr8 | Self::Rgb8 => 3,
            Self::R16G16B16A16Float => 8,
        }
    }

    /// Returns the number of color channels per pixel.
    pub const fn channel_count(self) -> u8 {
        match self {
            Self::Bgra8 | Self::Rgba8 => 4,
            Self::Bgr8 | Self::Rgb8 => 3,
            Self::R16G16B16A16Float => 4,
        }
    }

    /// Returns whether the format carries an alpha channel.
    pub const fn has_alpha(self) -> bool {
        matches!(self, Self::Bgra8 | Self::Rgba8 | Self::R16G16B16A16Float)
    }

    /// Returns whether this is a high-dynamic-range floating-point format.
    pub const fn is_hdr(self) -> bool {
        matches!(self, Self::R16G16B16A16Float)
    }
}

impl fmt::Display for PixelFormat {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Bgra8 => "BGRA8",
            Self::Rgba8 => "RGBA8",
            Self::Bgr8 => "BGR8",
            Self::Rgb8 => "RGB8",
            Self::R16G16B16A16Float => "R16G16B16A16_FLOAT",
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_is_bgra8() {
        assert_eq!(PixelFormat::default(), PixelFormat::Bgra8);
    }

    #[test]
    fn bytes_per_pixel_is_correct() {
        assert_eq!(PixelFormat::Bgra8.bytes_per_pixel(), 4);
        assert_eq!(PixelFormat::Rgba8.bytes_per_pixel(), 4);
        assert_eq!(PixelFormat::Bgr8.bytes_per_pixel(), 3);
        assert_eq!(PixelFormat::Rgb8.bytes_per_pixel(), 3);
        assert_eq!(PixelFormat::R16G16B16A16Float.bytes_per_pixel(), 8);
    }

    #[test]
    fn channel_and_alpha_metadata_is_correct() {
        assert_eq!(PixelFormat::Bgra8.channel_count(), 4);
        assert_eq!(PixelFormat::Rgb8.channel_count(), 3);
        assert_eq!(PixelFormat::R16G16B16A16Float.channel_count(), 4);

        assert!(PixelFormat::Bgra8.has_alpha());
        assert!(PixelFormat::Rgba8.has_alpha());
        assert!(!PixelFormat::Bgr8.has_alpha());
        assert!(!PixelFormat::Rgb8.has_alpha());
        assert!(PixelFormat::R16G16B16A16Float.has_alpha());
    }

    #[test]
    fn hdr_detection_is_correct() {
        assert!(PixelFormat::R16G16B16A16Float.is_hdr());
        assert!(!PixelFormat::Bgra8.is_hdr());
        assert!(!PixelFormat::Rgba8.is_hdr());
        assert!(!PixelFormat::Bgr8.is_hdr());
        assert!(!PixelFormat::Rgb8.is_hdr());
    }

    #[test]
    fn display_uses_conventional_names() {
        assert_eq!(PixelFormat::Bgra8.to_string(), "BGRA8");
        assert_eq!(PixelFormat::Rgba8.to_string(), "RGBA8");
        assert_eq!(PixelFormat::Bgr8.to_string(), "BGR8");
        assert_eq!(PixelFormat::Rgb8.to_string(), "RGB8");
        assert_eq!(
            PixelFormat::R16G16B16A16Float.to_string(),
            "R16G16B16A16_FLOAT"
        );
    }
}
