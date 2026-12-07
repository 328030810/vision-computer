//! Dependency-free BMP and PNG encoding.
//!
//! The engine's capture path never encodes images; encoding is an optional CLI
//! output stage. BMP is written as uncompressed 32-bit BI_RGB. PNG is written
//! as 8-bit RGBA with a valid zlib stream whose deflate blocks are stored
//! (uncompressed). That keeps the tool free of third-party codec dependencies
//! and produces a standards-compliant PNG, at the cost of larger files.

use screenshot_core::{Frame, PixelFormat};
use std::fmt;
use std::sync::OnceLock;

/// Encoding failure.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EncodeError {
    /// The frame uses a pixel format this encoder cannot represent.
    UnsupportedFormat(PixelFormat),
    /// The frame layout cannot be represented in the output format.
    Layout(String),
}

impl fmt::Display for EncodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::UnsupportedFormat(format) => write!(
                f,
                "cannot encode {format} frames; BMP/PNG output supports BGRA8, RGBA8, BGR8, and RGB8"
            ),
            Self::Layout(detail) => write!(f, "cannot encode frame: {detail}"),
        }
    }
}

impl std::error::Error for EncodeError {}

/// Encodes a frame as an uncompressed 32-bit BMP.
///
/// Rows are written bottom-up as required by BMP. The source pixel format is
/// converted to BGRA; formats without an alpha channel get opaque alpha.
pub fn encode_bmp(frame: &Frame) -> Result<Vec<u8>, EncodeError> {
    let width = frame.width();
    let height = frame.height();
    if width > i32::MAX as u32 || height > i32::MAX as u32 {
        return Err(EncodeError::Layout(format!(
            "{}x{} exceeds the BMP coordinate range",
            width, height
        )));
    }
    let row_bytes = (width as usize)
        .checked_mul(4)
        .ok_or_else(|| EncodeError::Layout("BMP row size overflow".to_string()))?;
    let pixel_bytes = row_bytes
        .checked_mul(height as usize)
        .ok_or_else(|| EncodeError::Layout("BMP pixel buffer size overflow".to_string()))?;
    let file_size = 54usize
        .checked_add(pixel_bytes)
        .ok_or_else(|| EncodeError::Layout("BMP file size overflow".to_string()))?;
    let file_size = u32::try_from(file_size)
        .map_err(|_| EncodeError::Layout("BMP file exceeds 4 GiB".to_string()))?;
    let pixel_bytes_u32 = u32::try_from(pixel_bytes)
        .map_err(|_| EncodeError::Layout("BMP pixel data exceeds 4 GiB".to_string()))?;

    let mut out = Vec::with_capacity(file_size as usize);
    out.extend_from_slice(b"BM");
    out.extend_from_slice(&file_size.to_le_bytes());
    out.extend_from_slice(&[0u8; 4]);
    out.extend_from_slice(&54u32.to_le_bytes());
    // BITMAPINFOHEADER
    out.extend_from_slice(&40u32.to_le_bytes());
    out.extend_from_slice(&(width as i32).to_le_bytes());
    out.extend_from_slice(&(height as i32).to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes());
    out.extend_from_slice(&32u16.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes()); // BI_RGB
    out.extend_from_slice(&pixel_bytes_u32.to_le_bytes());
    out.extend_from_slice(&2835i32.to_le_bytes()); // 72 DPI
    out.extend_from_slice(&2835i32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    debug_assert_eq!(out.len(), 54);

    for y in (0..height).rev() {
        append_bgra_row(frame, y, &mut out)?;
    }
    Ok(out)
}

/// Encodes a frame as an 8-bit RGBA PNG.
///
/// The zlib stream uses stored (uncompressed) deflate blocks and an Adler-32
/// checksum. Filter type 0 (None) is used for every row.
pub fn encode_png(frame: &Frame) -> Result<Vec<u8>, EncodeError> {
    let width = frame.width();
    let height = frame.height();
    let row_bytes = (width as usize)
        .checked_mul(4)
        .ok_or_else(|| EncodeError::Layout("PNG row size overflow".to_string()))?;
    let raw_len = (row_bytes + 1)
        .checked_mul(height as usize)
        .ok_or_else(|| EncodeError::Layout("PNG image data size overflow".to_string()))?;
    if u32::try_from(raw_len).is_err() {
        return Err(EncodeError::Layout(
            "PNG image data exceeds the 4 GiB chunk limit".to_string(),
        ));
    }

    let mut raw = Vec::with_capacity(raw_len);
    for y in 0..height {
        raw.push(0); // filter: None
        append_rgba_row(frame, y, &mut raw)?;
    }
    let compressed = zlib_stored(&raw);

    let mut out = Vec::with_capacity(compressed.len() + 64);
    out.extend_from_slice(&[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);
    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&width.to_be_bytes());
    ihdr.extend_from_slice(&height.to_be_bytes());
    ihdr.push(8); // bit depth
    ihdr.push(6); // color type: truecolor with alpha
    ihdr.push(0); // compression
    ihdr.push(0); // filter method
    ihdr.push(0); // interlace
    write_chunk(&mut out, b"IHDR", &ihdr);
    write_chunk(&mut out, b"IDAT", &compressed);
    write_chunk(&mut out, b"IEND", &[]);
    Ok(out)
}

fn append_bgra_row(frame: &Frame, y: u32, out: &mut Vec<u8>) -> Result<(), EncodeError> {
    let row = frame
        .row(y)
        .ok_or_else(|| EncodeError::Layout(format!("row {y} is missing")))?;
    match frame.pixel_format() {
        PixelFormat::Bgra8 => out.extend_from_slice(row),
        PixelFormat::Rgba8 => {
            for pixel in row.chunks_exact(4) {
                out.extend_from_slice(&[pixel[2], pixel[1], pixel[0], pixel[3]]);
            }
        }
        PixelFormat::Bgr8 => {
            for pixel in row.chunks_exact(3) {
                out.extend_from_slice(&[pixel[0], pixel[1], pixel[2], 255]);
            }
        }
        PixelFormat::Rgb8 => {
            for pixel in row.chunks_exact(3) {
                out.extend_from_slice(&[pixel[2], pixel[1], pixel[0], 255]);
            }
        }
        PixelFormat::R16G16B16A16Float => {
            return Err(EncodeError::UnsupportedFormat(PixelFormat::R16G16B16A16Float));
        }
    }
    Ok(())
}

fn append_rgba_row(frame: &Frame, y: u32, out: &mut Vec<u8>) -> Result<(), EncodeError> {
    let row = frame
        .row(y)
        .ok_or_else(|| EncodeError::Layout(format!("row {y} is missing")))?;
    match frame.pixel_format() {
        PixelFormat::Bgra8 => {
            for pixel in row.chunks_exact(4) {
                out.extend_from_slice(&[pixel[2], pixel[1], pixel[0], pixel[3]]);
            }
        }
        PixelFormat::Rgba8 => out.extend_from_slice(row),
        PixelFormat::Bgr8 => {
            for pixel in row.chunks_exact(3) {
                out.extend_from_slice(&[pixel[2], pixel[1], pixel[0], 255]);
            }
        }
        PixelFormat::Rgb8 => {
            for pixel in row.chunks_exact(3) {
                out.extend_from_slice(&[pixel[0], pixel[1], pixel[2], 255]);
            }
        }
        PixelFormat::R16G16B16A16Float => {
            return Err(EncodeError::UnsupportedFormat(PixelFormat::R16G16B16A16Float));
        }
    }
    Ok(())
}

/// Wraps `data` in a zlib stream using stored deflate blocks.
fn zlib_stored(data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(data.len() + data.len() / 65_535 * 5 + 16);
    out.extend_from_slice(&[0x78, 0x01]); // CMF/FLG: 32K window, no dictionary, fastest
    let mut position = 0usize;
    loop {
        let remaining = data.len() - position;
        let length = remaining.min(65_535);
        let last = position + length == data.len();
        out.push(if last { 1 } else { 0 });
        let length_u16 = length as u16;
        out.extend_from_slice(&length_u16.to_le_bytes());
        out.extend_from_slice(&(!length_u16).to_le_bytes());
        out.extend_from_slice(&data[position..position + length]);
        position += length;
        if last {
            break;
        }
    }
    out.extend_from_slice(&adler32(data).to_be_bytes());
    out
}

fn write_chunk(out: &mut Vec<u8>, kind: &[u8; 4], data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    let start = out.len();
    out.extend_from_slice(kind);
    out.extend_from_slice(data);
    let checksum = crc32(&out[start..]);
    out.extend_from_slice(&checksum.to_be_bytes());
}

fn crc32(data: &[u8]) -> u32 {
    static TABLE: OnceLock<[u32; 256]> = OnceLock::new();
    let table = TABLE.get_or_init(|| {
        let mut table = [0u32; 256];
        for (index, entry) in table.iter_mut().enumerate() {
            let mut value = index as u32;
            for _ in 0..8 {
                value = if value & 1 != 0 {
                    0xEDB8_8320 ^ (value >> 1)
                } else {
                    value >> 1
                };
            }
            *entry = value;
        }
        table
    });
    let mut crc = 0xFFFF_FFFFu32;
    for &byte in data {
        crc = table[((crc ^ u32::from(byte)) & 0xFF) as usize] ^ (crc >> 8);
    }
    crc ^ 0xFFFF_FFFF
}

fn adler32(data: &[u8]) -> u32 {
    const MOD_ADLER: u32 = 65_521;
    let mut a = 1u32;
    let mut b = 0u32;
    for &byte in data {
        a = (a + u32::from(byte)) % MOD_ADLER;
        b = (b + a) % MOD_ADLER;
    }
    (b << 16) | a
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_core::{
        CaptureSource, FrameBuffer, FrameParams, MonitorId, PixelFormat,
    };

    /// 2x2 BGRA frame:
    /// row 0: (1,2,3,4) (5,6,7,8)
    /// row 1: (9,10,11,12) (13,14,15,16)
    fn frame(format: PixelFormat, bytes: Vec<u8>) -> Frame {
        let stride = 2 * format.bytes_per_pixel();
        let len = Frame::required_buffer_len(2, 2, stride, format).unwrap();
        assert_eq!(bytes.len(), len);
        Frame::new(
            FrameParams {
                frame_id: 5,
                width: 2,
                height: 2,
                stride,
                pixel_format: format,
                timestamp_ns: 123,
                monitor_id: MonitorId::new(1),
                origin_x: 0,
                origin_y: 0,
                capture_source: CaptureSource::MonitorOutput,
                window: None,
            },
            FrameBuffer::new(bytes),
        )
        .unwrap()
    }

    fn bgra_frame() -> Frame {
        frame(
            PixelFormat::Bgra8,
            vec![
                1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
            ],
        )
    }

    #[test]
    fn bmp_header_and_bottom_up_pixels_are_correct() {
        let encoded = encode_bmp(&bgra_frame()).unwrap();
        assert_eq!(&encoded[0..2], b"BM");
        assert_eq!(encoded.len(), 54 + 16);
        assert_eq!(u32::from_le_bytes(encoded[2..6].try_into().unwrap()), 70);
        assert_eq!(u32::from_le_bytes(encoded[10..14].try_into().unwrap()), 54);
        assert_eq!(u32::from_le_bytes(encoded[14..18].try_into().unwrap()), 40);
        assert_eq!(i32::from_le_bytes(encoded[18..22].try_into().unwrap()), 2);
        assert_eq!(i32::from_le_bytes(encoded[22..26].try_into().unwrap()), 2);
        assert_eq!(u16::from_le_bytes(encoded[26..28].try_into().unwrap()), 1);
        assert_eq!(u16::from_le_bytes(encoded[28..30].try_into().unwrap()), 32);
        // BMP row 0 is source row 1 (BGRA preserved).
        assert_eq!(
            &encoded[54..62],
            &[9, 10, 11, 12, 13, 14, 15, 16]
        );
        assert_eq!(&encoded[62..70], &[1, 2, 3, 4, 5, 6, 7, 8]);
    }

    #[test]
    fn bmp_converts_rgb_and_rgba_sources() {
        let rgb = frame(
            PixelFormat::Rgb8,
            vec![1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
        );
        let encoded = encode_bmp(&rgb).unwrap();
        assert_eq!(
            &encoded[54..58],
            &[9, 8, 7, 255],
            "RGB row 1 pixel 0 must become BGRA with opaque alpha"
        );

        let rgba = frame(
            PixelFormat::Rgba8,
            vec![1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16],
        );
        let encoded = encode_bmp(&rgba).unwrap();
        assert_eq!(&encoded[54..58], &[11, 10, 9, 12]);
    }

    fn png_idat(png: &[u8]) -> &[u8] {
        assert_eq!(&png[..8], &[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);
        let mut position = 8;
        while position + 8 <= png.len() {
            let length =
                u32::from_be_bytes(png[position..position + 4].try_into().unwrap()) as usize;
            let kind = &png[position + 4..position + 8];
            let data = &png[position + 8..position + 8 + length];
            if kind == b"IDAT" {
                return data;
            }
            position += 12 + length;
        }
        panic!("no IDAT chunk");
    }

    #[test]
    fn png_chunks_and_pixels_are_correct() {
        let png = encode_png(&bgra_frame()).unwrap();
        assert_eq!(&png[..8], &[0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A]);
        // IHDR is the first chunk.
        assert_eq!(&png[12..16], b"IHDR");
        assert_eq!(u32::from_be_bytes(png[16..20].try_into().unwrap()), 2);
        assert_eq!(u32::from_be_bytes(png[20..24].try_into().unwrap()), 2);
        assert_eq!(png[24], 8);
        assert_eq!(png[25], 6);
        // IEND is last.
        assert_eq!(&png[png.len() - 8..png.len() - 4], b"IEND");

        let idat = png_idat(&png);
        assert_eq!(&idat[..2], &[0x78, 0x01]);
        // One stored deflate block: final=1, type=00 -> 0x01.
        assert_eq!(idat[2], 0x01);
        let length = u16::from_le_bytes(idat[3..5].try_into().unwrap()) as usize;
        assert_eq!(length, 18); // (2*4 + 1) * 2
        assert_eq!(
            u16::from_le_bytes(idat[5..7].try_into().unwrap()),
            !(length as u16)
        );
        let raw = &idat[7..7 + length];
        // Row 0 filter byte, then RGBA conversions of BGRA.
        assert_eq!(raw[0], 0);
        assert_eq!(&raw[1..5], &[3, 2, 1, 4]);
        assert_eq!(&raw[5..9], &[7, 6, 5, 8]);
        assert_eq!(raw[9], 0);
        assert_eq!(&raw[10..14], &[11, 10, 9, 12]);
        assert_eq!(&raw[14..18], &[15, 14, 13, 16]);
        // Adler-32 is appended after the stored block.
        let expected = adler32(raw);
        assert_eq!(
            u32::from_be_bytes(idat[7 + length..11 + length].try_into().unwrap()),
            expected
        );
    }

    #[test]
    fn png_handles_multiple_stored_blocks() {
        // 70000 bytes of raw data -> more than one 65535-byte block.
        let tiny = zlib_stored(&vec![0xABu8; 70_000]);
        let mut position = 2;
        let mut blocks = 0;
        loop {
            let header = tiny[position];
            let length =
                u16::from_le_bytes(tiny[position + 1..position + 3].try_into().unwrap()) as usize;
            blocks += 1;
            position += 5 + length;
            if header & 1 == 1 {
                break;
            }
        }
        assert!(blocks >= 2);
        assert_eq!(tiny.len(), position + 4);
    }

    #[test]
    fn checksums_match_known_values() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
        assert_eq!(adler32(b"Wikipedia"), 0x11E6_0398);
    }

    #[test]
    fn hdr_frames_are_rejected_with_a_clear_error() {
        let stride = 2 * 8;
        let len = Frame::required_buffer_len(2, 2, stride, PixelFormat::R16G16B16A16Float)
            .unwrap();
        let hdr = Frame::new(
            FrameParams {
                frame_id: 1,
                width: 2,
                height: 2,
                stride,
                pixel_format: PixelFormat::R16G16B16A16Float,
                timestamp_ns: 0,
                monitor_id: MonitorId::new(1),
                origin_x: 0,
                origin_y: 0,
                capture_source: CaptureSource::MonitorOutput,
                window: None,
            },
            FrameBuffer::zeroed(len),
        )
        .unwrap();
        assert!(matches!(
            encode_png(&hdr),
            Err(EncodeError::UnsupportedFormat(_))
        ));
        assert!(matches!(
            encode_bmp(&hdr),
            Err(EncodeError::UnsupportedFormat(_))
        ));
    }

    #[test]
    fn padded_source_rows_are_not_written_to_the_file() {
        // 2x2 BGRA with 4 bytes of padding per row.
        let stride = 12;
        let bytes = vec![
            1, 2, 3, 4, 5, 6, 7, 8, 0xAA, 0xAA, 0xAA, 0xAA, 9, 10, 11, 12, 13, 14, 15, 16,
            0xAA, 0xAA, 0xAA, 0xAA,
        ];
        let padded = Frame::new(
            FrameParams {
                frame_id: 1,
                width: 2,
                height: 2,
                stride,
                pixel_format: PixelFormat::Bgra8,
                timestamp_ns: 0,
                monitor_id: MonitorId::new(1),
                origin_x: 0,
                origin_y: 0,
                capture_source: CaptureSource::MonitorOutput,
                window: None,
            },
            FrameBuffer::new(bytes),
        )
        .unwrap();
        let bmp = encode_bmp(&padded).unwrap();
        assert_eq!(bmp.len(), 54 + 16);
        assert_eq!(&bmp[54..62], &[9, 10, 11, 12, 13, 14, 15, 16]);
        let png = encode_png(&padded).unwrap();
        let idat = png_idat(&png);
        assert_eq!(idat[3..5], (18u16).to_le_bytes());
    }
}
