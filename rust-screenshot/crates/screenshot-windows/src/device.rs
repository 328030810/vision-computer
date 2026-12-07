//! Direct3D 11 device management and GPU-texture readback.

use crate::image::CapturedImage;
use screenshot_core::Error;
use windows::core::Interface;
use windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
use windows::Win32::Foundation::HMODULE;
use windows::Win32::Graphics::Direct3D::{
    D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL_10_0,
    D3D_FEATURE_LEVEL_10_1, D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_11_1,
};
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D,
    D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAP_READ,
    D3D11_MAPPED_SUBRESOURCE, D3D11_SDK_VERSION, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
};
use windows::Win32::Graphics::Dxgi::Common::{
    DXGI_FORMAT, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_R16G16B16A16_FLOAT,
    DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_SAMPLE_DESC,
};
use windows::Win32::Graphics::Dxgi::{IDXGIAdapter, IDXGIDevice};
use windows::Win32::System::WinRT::Direct3D11::CreateDirect3D11DeviceFromDXGIDevice;

/// A Direct3D 11 device and its immediate context.
pub(crate) struct D3dDevice {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
}

impl D3dDevice {
    /// Creates a device on `adapter`, or on the default hardware adapter when
    /// `adapter` is `None`.
    pub(crate) fn create(
        adapter: Option<&IDXGIAdapter>,
        backend: &'static str,
    ) -> Result<Self, Error> {
        let mut device: Option<ID3D11Device> = None;
        let mut context: Option<ID3D11DeviceContext> = None;
        let driver = if adapter.is_some() {
            D3D_DRIVER_TYPE_UNKNOWN
        } else {
            D3D_DRIVER_TYPE_HARDWARE
        };
        unsafe {
            D3D11CreateDevice(
                adapter,
                driver,
                HMODULE::default(),
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                Some(&[
                    D3D_FEATURE_LEVEL_11_1,
                    D3D_FEATURE_LEVEL_11_0,
                    D3D_FEATURE_LEVEL_10_1,
                    D3D_FEATURE_LEVEL_10_0,
                ]),
                D3D11_SDK_VERSION,
                Some(&mut device),
                None,
                Some(&mut context),
            )
        }
        .map_err(|error| crate::winerror::map_error(backend, "create_device", &error))?;

        let device = device.ok_or_else(|| {
            Error::operation_failed(backend, "create_device", "D3D11CreateDevice returned no device")
        })?;
        let context = context.ok_or_else(|| {
            Error::operation_failed(
                backend,
                "create_device",
                "D3D11CreateDevice returned no immediate context",
            )
        })?;
        Ok(Self { device, context })
    }

    /// Returns the underlying D3D11 device.
    pub(crate) fn raw_device(&self) -> &ID3D11Device {
        &self.device
    }

    /// Returns the WinRT projection of the DXGI device.
    pub(crate) fn direct3d_device(
        &self,
        backend: &'static str,
    ) -> Result<IDirect3DDevice, Error> {
        let dxgi_device: IDXGIDevice = self.device.cast().map_err(|error| {
            crate::winerror::map_error(backend, "query_dxgi_device", &error)
        })?;
        let inspectable = unsafe { CreateDirect3D11DeviceFromDXGIDevice(&dxgi_device) }
            .map_err(|error| {
                crate::winerror::map_error(backend, "create_direct3d_device", &error)
            })?;
        inspectable.cast().map_err(|error| {
            crate::winerror::map_error(backend, "create_direct3d_device", &error)
        })
    }

    /// Copies a GPU texture into a tightly packed BGRA8 CPU image.
    ///
    /// Supported source formats are `B8G8R8A8_UNORM`, `R8G8B8A8_UNORM`, and
    /// `R16G16B16A16_FLOAT`. HDR values are converted to 8-bit sRGB with
    /// clamping; the image records `source_hdr = true` so callers can report
    /// that a conversion happened.
    pub(crate) fn copy_texture(
        &self,
        texture: &ID3D11Texture2D,
    ) -> Result<CapturedImage, Error> {
        unsafe {
            let mut desc = D3D11_TEXTURE2D_DESC::default();
            texture.GetDesc(&mut desc);
            if desc.Width == 0 || desc.Height == 0 {
                return Err(Error::operation_failed(
                    "windows",
                    "copy_texture",
                    "captured texture has zero width or height",
                ));
            }
            if !matches!(
                desc.Format,
                DXGI_FORMAT_B8G8R8A8_UNORM
                    | DXGI_FORMAT_R8G8B8A8_UNORM
                    | DXGI_FORMAT_R16G16B16A16_FLOAT
            ) {
                return Err(Error::operation_failed(
                    "windows",
                    "copy_texture",
                    format!(
                        "unsupported texture format DXGI_FORMAT({}) for {}x{} capture",
                        desc.Format.0, desc.Width, desc.Height
                    ),
                ));
            }

            let staging_desc = D3D11_TEXTURE2D_DESC {
                Width: desc.Width,
                Height: desc.Height,
                MipLevels: 1,
                ArraySize: 1,
                Format: desc.Format,
                SampleDesc: DXGI_SAMPLE_DESC {
                    Count: 1,
                    Quality: 0,
                },
                Usage: D3D11_USAGE_STAGING,
                BindFlags: 0,
                CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
                MiscFlags: 0,
            };
            let mut staging: Option<ID3D11Texture2D> = None;
            self.device
                .CreateTexture2D(&staging_desc, None, Some(&mut staging))
                .map_err(|error| {
                    crate::winerror::map_error("windows", "create_staging_texture", &error)
                })?;
            let staging = staging.ok_or_else(|| {
                Error::operation_failed(
                    "windows",
                    "create_staging_texture",
                    "CreateTexture2D returned no texture",
                )
            })?;

            self.context.CopyResource(&staging, texture);
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            self.context
                .Map(&staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))
                .map_err(|error| {
                    crate::winerror::map_error("windows", "map_staging_texture", &error)
                })?;

            let output = convert_mapped(
                desc.Format,
                desc.Width,
                desc.Height,
                &mapped,
            );
            self.context.Unmap(&staging, 0);
            output
        }
    }
}

fn convert_mapped(
    format: DXGI_FORMAT,
    width: u32,
    height: u32,
    mapped: &D3D11_MAPPED_SUBRESOURCE,
) -> Result<CapturedImage, Error> {
    if mapped.pData.is_null() {
        return Err(Error::operation_failed(
            "windows",
            "copy_texture",
            "mapped staging texture returned a null data pointer",
        ));
    }
    let src_stride = mapped.RowPitch as usize;
    let row_bytes = width as usize * 4;
    if src_stride < row_bytes {
        return Err(Error::operation_failed(
            "windows",
            "copy_texture",
            format!("mapped row pitch {src_stride} is smaller than {row_bytes}"),
        ));
    }
    let mut data = vec![0u8; row_bytes * height as usize];
    let source_hdr = format == DXGI_FORMAT_R16G16B16A16_FLOAT;

    for y in 0..height as usize {
        let src = unsafe {
            std::slice::from_raw_parts(
                (mapped.pData as *const u8).add(y * src_stride),
                if source_hdr { width as usize * 8 } else { row_bytes },
            )
        };
        let dst = &mut data[y * row_bytes..(y + 1) * row_bytes];
        match format {
            DXGI_FORMAT_B8G8R8A8_UNORM => dst.copy_from_slice(src),
            DXGI_FORMAT_R8G8B8A8_UNORM => {
                for (src_pixel, dst_pixel) in
                    src.chunks_exact(4).zip(dst.chunks_exact_mut(4))
                {
                    dst_pixel[0] = src_pixel[2];
                    dst_pixel[1] = src_pixel[1];
                    dst_pixel[2] = src_pixel[0];
                    dst_pixel[3] = src_pixel[3];
                }
            }
            DXGI_FORMAT_R16G16B16A16_FLOAT => convert_hdr_row(src, dst),
            _ => unreachable!("format was validated by the caller"),
        }
    }

    CapturedImage::new_bgra(width, height, width * 4, data, source_hdr)
}

fn convert_hdr_row(src: &[u8], dst: &mut [u8]) {
    for (src_pixel, dst_pixel) in src.chunks_exact(8).zip(dst.chunks_exact_mut(4)) {
        let r = half_to_f32(u16::from_le_bytes([src_pixel[0], src_pixel[1]]));
        let g = half_to_f32(u16::from_le_bytes([src_pixel[2], src_pixel[3]]));
        let b = half_to_f32(u16::from_le_bytes([src_pixel[4], src_pixel[5]]));
        dst_pixel[0] = linear_to_srgb_u8(b);
        dst_pixel[1] = linear_to_srgb_u8(g);
        dst_pixel[2] = linear_to_srgb_u8(r);
        dst_pixel[3] = 255;
    }
}

/// Converts an IEEE 754 binary16 value to `f32`.
pub(crate) fn half_to_f32(bits: u16) -> f32 {
    let sign = (bits >> 15) & 1;
    let exponent = (bits >> 10) & 0x1f;
    let fraction = bits & 0x3ff;
    let magnitude = if exponent == 0 {
        // Subnormal (including zero).
        f32::from(fraction) * 2.0f32.powi(-24)
    } else if exponent == 0x1f {
        if fraction == 0 {
            f32::INFINITY
        } else {
            f32::NAN
        }
    } else {
        (1.0 + f32::from(fraction) / 1024.0) * 2.0f32.powi(i32::from(exponent) - 15)
    };
    if sign == 1 {
        -magnitude
    } else {
        magnitude
    }
}

/// Encodes a linear-light value as an 8-bit sRGB channel.
///
/// Values outside `[0, 1]` are clamped. This is a display-referred conversion,
/// not a full color-managed HDR tone map.
fn linear_to_srgb_u8(value: f32) -> u8 {
    let value = if value.is_nan() {
        0.0
    } else {
        value.clamp(0.0, 1.0)
    };
    let encoded = if value <= 0.003_130_8 {
        12.92 * value
    } else {
        1.055 * value.powf(1.0 / 2.4) - 0.055
    };
    (encoded * 255.0 + 0.5) as u8
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn half_float_decoding_handles_normal_subnormal_and_special_values() {
        assert_eq!(half_to_f32(0x0000), 0.0);
        assert_eq!(half_to_f32(0x3C00), 1.0);
        assert_eq!(half_to_f32(0x3800), 0.5);
        assert_eq!(half_to_f32(0x4000), 2.0);
        assert_eq!(half_to_f32(0xBC00), -1.0);
        assert!((half_to_f32(0x0001) - 2.0f32.powi(-24)).abs() < f32::EPSILON);
        assert!(half_to_f32(0x7C00).is_infinite());
        assert!(half_to_f32(0x7C01).is_nan());
    }

    #[test]
    fn srgb_encoding_matches_known_values() {
        assert_eq!(linear_to_srgb_u8(0.0), 0);
        assert_eq!(linear_to_srgb_u8(1.0), 255);
        assert_eq!(linear_to_srgb_u8(0.5), 188);
        assert_eq!(linear_to_srgb_u8(2.0), 255);
        assert_eq!(linear_to_srgb_u8(-1.0), 0);
        assert_eq!(linear_to_srgb_u8(f32::NAN), 0);
    }

    #[test]
    fn hdr_row_converts_to_bgra() {
        // One pixel: R=1.0, G=0.5, B=0.0, A=1.0 in scRGB half floats.
        let mut src = Vec::new();
        for half in [0x3C00u16, 0x3800, 0x0000, 0x3C00] {
            src.extend_from_slice(&half.to_le_bytes());
        }
        let mut dst = [0u8; 4];
        convert_hdr_row(&src, &mut dst);
        assert_eq!(dst, [0, 188, 255, 255]);
    }
}
