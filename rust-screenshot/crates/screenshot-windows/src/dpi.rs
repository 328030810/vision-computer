//! DPI awareness and physical/logical coordinate conversion.
//!
//! The screenshot engine always works in physical pixels. Windows reports
//! physical pixels to a process that declares Per-Monitor-V2 awareness; a
//! DPI-unaware process sees virtualized, logical pixels instead. Every backend
//! calls [`ensure_per_monitor_v2`] during initialization and fails if the
//! process ends up with any other awareness context.
//!
//! # Physical vs logical coordinates
//!
//! * **Physical pixels** are the monitor's native pixels. The capture APIs and
//!   every [`screenshot_core::Frame`] use them.
//! * **Logical pixels** are what a DPI-unaware process sees: physical pixels
//!   scaled by `96 / dpi`. At 150% scaling (144 DPI), 150 physical pixels are
//!   100 logical pixels.
//!
//! The conversion helpers here use edge-based conversion for rectangles so
//! that widths are computed from converted edges, not by rounding the width
//! separately. Rounding is to nearest, halves away from zero.
//!
//! # Enforcement
//!
//! A process cannot upgrade its DPI awareness after a window has been created.
//! [`ensure_per_monitor_v2`] therefore verifies the *actual* context instead of
//! treating every `ERROR_ACCESS_DENIED` as success: a process that was already
//! made DPI-unaware or system-aware by its host gets a clear error, because
//! `GetMonitorInfo` would silently return virtualized logical coordinates.

use screenshot_core::{Error, Rect};
use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Gdi::HMONITOR;
use windows::Win32::UI::HiDpi::{
    AreDpiAwarenessContextsEqual, GetAwarenessFromDpiAwarenessContext, GetDpiForMonitor,
    GetDpiForWindow, GetThreadDpiAwarenessContext, SetProcessDpiAwarenessContext,
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    DPI_AWARENESS_CONTEXT_SYSTEM_AWARE, DPI_AWARENESS_CONTEXT_UNAWARE,
    DPI_AWARENESS_CONTEXT_UNAWARE_GDISCALED, MDT_EFFECTIVE_DPI,
};

/// The DPI value that represents 100% scaling.
pub const DEFAULT_DPI: u32 = 96;

/// The standard Windows scaling steps from 100% through 250%.
///
/// Each entry is `(scale_percent, dpi)`. 300% (`288` DPI) is included as a
/// constant because this project's test machine runs at that scale.
pub const STANDARD_SCALES: &[(u32, u32)] = &[
    (100, 96),
    (125, 120),
    (150, 144),
    (175, 168),
    (200, 192),
    (250, 240),
];

/// The DPI-awareness context of the calling process/thread.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DpiAwareness {
    /// The process sees virtualized, logical coordinates.
    Unaware,
    /// The process sees the primary monitor's DPI and system-scaled coordinates.
    SystemAware,
    /// The process is Per-Monitor (V1) aware.
    PerMonitorAware,
    /// The process is Per-Monitor-V2 aware. This is the required context.
    PerMonitorAwareV2,
    /// DPI-unaware with GDI scaling.
    UnawareGdiScaled,
    /// A context this crate does not recognize.
    Unknown(i32),
}

impl DpiAwareness {
    /// Returns a short, stable name for this awareness context.
    pub const fn name(self) -> &'static str {
        match self {
            Self::Unaware => "unaware",
            Self::SystemAware => "system-aware",
            Self::PerMonitorAware => "per-monitor-aware",
            Self::PerMonitorAwareV2 => "per-monitor-v2-aware",
            Self::UnawareGdiScaled => "unaware-gdi-scaled",
            Self::Unknown(_) => "unknown",
        }
    }

    /// Returns whether this is the required Per-Monitor-V2 context.
    pub const fn is_per_monitor_v2(self) -> bool {
        matches!(self, Self::PerMonitorAwareV2)
    }
}

impl std::fmt::Display for DpiAwareness {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unknown(raw) => write!(f, "unknown ({raw})"),
            other => f.write_str(other.name()),
        }
    }
}

/// Returns the process/thread DPI awareness context actually in effect.
pub fn dpi_awareness() -> DpiAwareness {
    let context = unsafe { GetThreadDpiAwarenessContext() };
    if context.0.is_null() {
        return DpiAwareness::Unknown(-1);
    }
    unsafe {
        if AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            .as_bool()
        {
            return DpiAwareness::PerMonitorAwareV2;
        }
        if AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_UNAWARE).as_bool() {
            return DpiAwareness::Unaware;
        }
        if AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_SYSTEM_AWARE).as_bool() {
            return DpiAwareness::SystemAware;
        }
        if AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE).as_bool() {
            return DpiAwareness::PerMonitorAware;
        }
        if AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_UNAWARE_GDISCALED).as_bool()
        {
            return DpiAwareness::UnawareGdiScaled;
        }
        let awareness = GetAwarenessFromDpiAwarenessContext(context);
        DpiAwareness::Unknown(awareness.0)
    }
}

/// Declares Per-Monitor-V2 DPI awareness for the process and verifies it.
///
/// Calling this more than once, or after the host process already set the
/// awareness to Per-Monitor-V2 (for example through the application manifest),
/// is not an error. It is an error if the process has a *different* awareness
/// context, because the process cannot upgrade it after windows exist and
/// monitor rectangles would be virtualized to logical pixels.
///
/// Call this before creating any window. Backend initialization does it
/// automatically, but a test host that creates windows first must call it
/// explicitly.
pub fn ensure_per_monitor_v2() -> Result<(), Error> {
    match unsafe { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) } {
        Ok(()) => {
            let actual = dpi_awareness();
            if actual.is_per_monitor_v2() {
                Ok(())
            } else {
                Err(Error::operation_failed(
                    "windows",
                    "set_dpi_awareness",
                    format!(
                        "SetProcessDpiAwarenessContext succeeded but the active context is \
                         {actual}, not per-monitor-v2"
                    ),
                ))
            }
        }
        Err(error) => {
            let actual = dpi_awareness();
            // ERROR_ACCESS_DENIED (0x80070005) means the awareness is already
            // set. Accept it only when it is the required context.
            if error.code().0 as u32 == 0x8007_0005 && actual.is_per_monitor_v2() {
                Ok(())
            } else if error.code().0 as u32 == 0x8007_0005 {
                Err(Error::operation_failed(
                    "windows",
                    "set_dpi_awareness",
                    format!(
                        "the process DPI awareness is {actual}; the screenshot engine requires \
                         per-monitor-v2. It cannot be upgraded after windows have been created; \
                         declare PerMonitorV2 in the host manifest or call \
                         ensure_per_monitor_v2() before creating any window"
                    ),
                ))
            } else {
                Err(crate::winerror::map_error(
                    "windows",
                    "set_dpi_awareness",
                    &error,
                ))
            }
        }
    }
}

/// Returns the effective DPI of the monitor that hosts `hwnd`.
///
/// Falls back to [`DEFAULT_DPI`] when the window handle is invalid.
pub fn dpi_for_window(hwnd: isize) -> u32 {
    let hwnd = HWND(hwnd as *mut core::ffi::c_void);
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    if dpi == 0 {
        DEFAULT_DPI
    } else {
        dpi
    }
}

/// Returns the effective DPI of a monitor as `(x, y)`.
///
/// Falls back to [`DEFAULT_DPI`] when the monitor handle cannot be queried.
pub fn dpi_for_monitor(hmonitor: isize) -> (u32, u32) {
    let hmonitor = HMONITOR(hmonitor as *mut core::ffi::c_void);
    let mut x = 0u32;
    let mut y = 0u32;
    match unsafe { GetDpiForMonitor(hmonitor, MDT_EFFECTIVE_DPI, &mut x, &mut y) } {
        Ok(()) if x != 0 && y != 0 => (x, y),
        _ => (DEFAULT_DPI, DEFAULT_DPI),
    }
}

/// Converts a physical-pixel value to logical pixels at `dpi`.
///
/// The result is rounded to the nearest logical pixel (halves away from zero).
pub fn physical_to_logical(value: i32, dpi: u32) -> i32 {
    let dpi = if dpi == 0 { DEFAULT_DPI } else { dpi };
    (f64::from(value) * f64::from(DEFAULT_DPI) / f64::from(dpi)).round() as i32
}

/// Converts a logical-pixel value to physical pixels at `dpi`.
///
/// The result is rounded to the nearest physical pixel (halves away from zero).
pub fn logical_to_physical(value: i32, dpi: u32) -> i32 {
    let dpi = if dpi == 0 { DEFAULT_DPI } else { dpi };
    (f64::from(value) * f64::from(dpi) / f64::from(DEFAULT_DPI)).round() as i32
}

/// Returns the scale factor for `dpi` (1.0 at 96 DPI).
pub fn scale_factor(dpi: u32) -> f32 {
    if dpi == 0 {
        1.0
    } else {
        dpi as f32 / DEFAULT_DPI as f32
    }
}

/// Converts a physical-pixel point to logical pixels.
pub fn physical_point_to_logical(
    x: i32,
    y: i32,
    dpi_x: u32,
    dpi_y: u32,
) -> (i32, i32) {
    (
        physical_to_logical(x, dpi_x),
        physical_to_logical(y, dpi_y),
    )
}

/// Converts a logical-pixel point to physical pixels.
pub fn logical_point_to_physical(
    x: i32,
    y: i32,
    dpi_x: u32,
    dpi_y: u32,
) -> (i32, i32) {
    (
        logical_to_physical(x, dpi_x),
        logical_to_physical(y, dpi_y),
    )
}

/// Converts a physical-pixel rectangle to logical pixels.
///
/// Both edges are converted and the width/height are derived from the
/// converted edges. The coordinate space of the rectangle is preserved.
/// Round trips are exact only when the edges align with the DPI grid;
/// otherwise an edge can shift by at most half a logical pixel.
pub fn physical_rect_to_logical(rect: Rect, dpi_x: u32, dpi_y: u32) -> Rect {
    convert_rect(rect, dpi_x, dpi_y, physical_to_logical)
}

/// Converts a logical-pixel rectangle to physical pixels.
///
/// Both edges are converted and the width/height are derived from the
/// converted edges. The coordinate space of the rectangle is preserved.
/// Round trips are exact only when the edges align with the DPI grid;
/// otherwise an edge can shift by at most half a physical pixel.
pub fn logical_rect_to_physical(rect: Rect, dpi_x: u32, dpi_y: u32) -> Rect {
    convert_rect(rect, dpi_x, dpi_y, logical_to_physical)
}

fn convert_rect(
    rect: Rect,
    dpi_x: u32,
    dpi_y: u32,
    convert: fn(i32, u32) -> i32,
) -> Rect {
    let left = convert(rect.x, dpi_x);
    let top = convert(rect.y, dpi_y);
    let right = convert(rect.right().clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32, dpi_x);
    let bottom =
        convert(rect.bottom().clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32, dpi_y);
    Rect {
        x: left,
        y: top,
        width: right.saturating_sub(left).max(0) as u32,
        height: bottom.saturating_sub(top).max(0) as u32,
        space: rect.space,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_core::{CoordinateSpace, MonitorId};

    #[test]
    fn conversion_round_trips_at_common_scales() {
        for (dpi, logical, physical) in [
            (96u32, 100i32, 100i32),
            (120, 100, 125),
            (144, 100, 150),
            (168, 100, 175),
            (192, 100, 200),
            (240, 100, 250),
            (288, 1280, 3840),
            (288, 720, 2160),
        ] {
            assert_eq!(logical_to_physical(logical, dpi), physical, "logical at {dpi} DPI");
            assert_eq!(physical_to_logical(physical, dpi), logical, "physical at {dpi} DPI");
        }
    }

    #[test]
    fn standard_scale_matrix_is_complete() {
        assert_eq!(STANDARD_SCALES.len(), 6);
        for &(percent, dpi) in STANDARD_SCALES {
            assert_eq!(dpi, percent * 96 / 100, "{percent}% DPI");
            assert!((scale_factor(dpi) - percent as f32 / 100.0).abs() < 1e-6);
        }
    }

    #[test]
    fn rounding_is_nearest() {
        assert_eq!(logical_to_physical(1, 144), 2); // 1.5 -> 2
        assert_eq!(physical_to_logical(1, 144), 1); // 0.667 -> 1
        assert_eq!(physical_to_logical(2, 144), 1); // 1.333 -> 1
    }

    #[test]
    fn negative_values_convert_symmetrically() {
        assert_eq!(logical_to_physical(-100, 144), -150);
        assert_eq!(physical_to_logical(-150, 144), -100);
    }

    #[test]
    fn zero_dpi_falls_back_to_default() {
        assert_eq!(logical_to_physical(50, 0), 50);
        assert_eq!(physical_to_logical(50, 0), 50);
        assert!((scale_factor(0) - 1.0).abs() < f32::EPSILON);
    }

    #[test]
    fn scale_factor_matches_dpi() {
        assert!((scale_factor(96) - 1.0).abs() < f32::EPSILON);
        assert!((scale_factor(144) - 1.5).abs() < f32::EPSILON);
        assert!((scale_factor(288) - 3.0).abs() < f32::EPSILON);
    }

    #[test]
    fn point_conversions_match_scalar_conversions() {
        for &(_, dpi) in STANDARD_SCALES {
            for (x, y) in [(0, 0), (1, 1), (-37, 91), (1920, 1080)] {
                assert_eq!(
                    physical_point_to_logical(x, y, dpi, dpi),
                    (physical_to_logical(x, dpi), physical_to_logical(y, dpi)),
                    "physical point at {dpi} DPI"
                );
                assert_eq!(
                    logical_point_to_physical(x, y, dpi, dpi),
                    (logical_to_physical(x, dpi), logical_to_physical(y, dpi)),
                    "logical point at {dpi} DPI"
                );
            }
        }
    }

    #[test]
    fn rect_conversion_uses_edges_and_preserves_space() {
        let monitor_id = MonitorId::new(7);
        let rect = Rect::monitor(monitor_id, 1280, 720, 1920, 1080);
        let logical = physical_rect_to_logical(rect, 288, 288);
        assert_eq!(
            logical,
            Rect::monitor(monitor_id, 427, 240, 640, 360)
        );
        assert_eq!(logical.space, CoordinateSpace::Monitor(monitor_id));

        let physical = logical_rect_to_physical(logical, 288, 288);
        // The origin was not aligned to the 300% grid (1280 is not a multiple
        // of 3), so rounding shifts it by at most half a logical pixel. Size
        // and coordinate space round-trip.
        assert_eq!((physical.width, physical.height), (1920, 1080));
        assert!(physical.x.abs_diff(1280) <= 2, "origin {}", physical.x);
        assert!(physical.y.abs_diff(720) <= 2, "origin {}", physical.y);
        assert_eq!(physical.space, rect.space);
    }

    #[test]
    fn rect_conversion_maps_standard_resolutions_exactly() {
        // 3840x2160 at 300% is 1280x720 logical; 1920x1080 at 150% is
        // 1280x720 logical; 2560x1440 at 125% is 2048x1152 logical.
        let cases = [
            (3840u32, 2160u32, 288u32, 1280u32, 720u32),
            (1920, 1080, 144, 1280, 720),
            (2560, 1440, 120, 2048, 1152),
            (1280, 1024, 96, 1280, 1024),
        ];
        for (pw, ph, dpi, lw, lh) in cases {
            let physical = Rect::virtual_desktop(0, 0, pw, ph);
            let logical = physical_rect_to_logical(physical, dpi, dpi);
            assert_eq!((logical.width, logical.height), (lw, lh), "{pw}x{ph} at {dpi} DPI");
            assert_eq!(logical_rect_to_physical(logical, dpi, dpi), physical);
        }
    }

    #[test]
    fn negative_origin_rectangles_convert_correctly() {
        let rect = Rect::virtual_desktop(-1920, -1080, 1920, 1080);
        let logical = physical_rect_to_logical(rect, 144, 144);
        assert_eq!(logical, Rect::virtual_desktop(-1280, -720, 1280, 720));
        assert_eq!(logical_rect_to_physical(logical, 144, 144), rect);
    }

    #[test]
    fn tiny_rectangles_do_not_produce_negative_dimensions() {
        let rect = Rect::virtual_desktop(1, 1, 1, 1);
        let logical = physical_rect_to_logical(rect, 144, 144);
        assert_eq!(logical.width, 0);
        assert_eq!(logical.height, 0);
    }
}
