//! Monitor identifiers and physical-display metadata.

use crate::geometry::Rect;
use std::fmt;

/// Opaque backend-assigned identifier for a monitor.
///
/// The identifier stays stable for the lifetime of a backend session and may
/// be reused for a different monitor after re-initialization. It is not the
/// Windows `HMONITOR` value and must not be interpreted by callers.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct MonitorId(u64);

impl MonitorId {
    /// Identifier used by a frame that covers the whole virtual desktop.
    ///
    /// A virtual-desktop frame is a composition of several monitors, so no
    /// single monitor id describes it. `0` is used because a real
    /// `HMONITOR` is never null. Backends must not use this id to look up a
    /// monitor.
    pub const VIRTUAL_DESKTOP: MonitorId = MonitorId(0);

    /// Creates an identifier from a backend-assigned raw value.
    pub const fn new(raw: u64) -> Self {
        Self(raw)
    }

    /// Returns whether this is [`MonitorId::VIRTUAL_DESKTOP`].
    pub const fn is_virtual_desktop(self) -> bool {
        self.0 == 0
    }

    /// Returns the raw backend-assigned value.
    pub const fn raw(self) -> u64 {
        self.0
    }
}

impl fmt::Display for MonitorId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

impl From<u64> for MonitorId {
    fn from(raw: u64) -> Self {
        Self::new(raw)
    }
}

impl From<MonitorId> for u64 {
    fn from(id: MonitorId) -> Self {
        id.raw()
    }
}

/// Metadata for one physical monitor.
///
/// All dimensions and origins are physical pixels. `dpi_x` and `dpi_y` report
/// the monitor's effective DPI; use [`MonitorInfo::scale_x`] and
/// [`MonitorInfo::scale_y`] to obtain the scale factor (1.0 at 96 DPI).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MonitorInfo {
    /// Backend-assigned identifier, stable for the backend session.
    pub id: MonitorId,
    /// Human-readable device name, for example `\\.\DISPLAY1`.
    pub name: String,
    /// Width in physical pixels.
    pub width: u32,
    /// Height in physical pixels.
    pub height: u32,
    /// Left edge in virtual-desktop physical pixels. May be negative.
    pub origin_x: i32,
    /// Top edge in virtual-desktop physical pixels. May be negative.
    pub origin_y: i32,
    /// Horizontal dots per inch. 96 means 100% scaling.
    pub dpi_x: u32,
    /// Vertical dots per inch. 96 means 100% scaling.
    pub dpi_y: u32,
    /// Whether this is the primary monitor.
    pub is_primary: bool,
}

impl MonitorInfo {
    /// Returns the monitor's bounds in virtual-desktop physical pixels.
    pub fn bounds(&self) -> Rect {
        Rect::virtual_desktop(self.origin_x, self.origin_y, self.width, self.height)
    }

    /// Returns the horizontal scale factor (`dpi_x / 96`).
    pub fn scale_x(&self) -> f32 {
        self.dpi_x as f32 / 96.0
    }

    /// Returns the vertical scale factor (`dpi_y / 96`).
    pub fn scale_y(&self) -> f32 {
        self.dpi_y as f32 / 96.0
    }
}

/// Returns the bounding rectangle of all monitors in virtual-desktop physical
/// pixels, or `None` when `monitors` is empty.
///
/// The origin can be negative when a monitor is left of or above the primary
/// monitor. The bounding rectangle may contain gaps between monitors that are
/// not covered by any display.
pub fn virtual_desktop_bounds(monitors: &[MonitorInfo]) -> Option<Rect> {
    let first = monitors.first()?;
    let mut left = i64::from(first.origin_x);
    let mut top = i64::from(first.origin_y);
    let mut right = left + i64::from(first.width);
    let mut bottom = top + i64::from(first.height);
    for monitor in &monitors[1..] {
        let x = i64::from(monitor.origin_x);
        let y = i64::from(monitor.origin_y);
        left = left.min(x);
        top = top.min(y);
        right = right.max(x + i64::from(monitor.width));
        bottom = bottom.max(y + i64::from(monitor.height));
    }
    let width = u32::try_from(right - left).ok()?;
    let height = u32::try_from(bottom - top).ok()?;
    let origin_x = i32::try_from(left).ok()?;
    let origin_y = i32::try_from(top).ok()?;
    Some(Rect::virtual_desktop(origin_x, origin_y, width, height))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn monitor(dpi_x: u32, dpi_y: u32) -> MonitorInfo {
        MonitorInfo {
            id: MonitorId::new(1),
            name: "\\\\.\\DISPLAY1".to_string(),
            width: 3840,
            height: 2160,
            origin_x: -1920,
            origin_y: 0,
            dpi_x,
            dpi_y,
            is_primary: false,
        }
    }

    #[test]
    fn identifiers_expose_their_raw_value() {
        let id = MonitorId::new(42);
        assert_eq!(id.raw(), 42);
        assert_eq!(id.to_string(), "42");
        assert_eq!(MonitorId::from(7), MonitorId::new(7));
        assert_eq!(u64::from(MonitorId::new(9)), 9);
    }

    #[test]
    fn bounds_are_virtual_desktop_physical_rectangles() {
        let info = monitor(96, 96);

        assert_eq!(
            info.bounds(),
            Rect::virtual_desktop(-1920, 0, 3840, 2160)
        );
        assert_eq!(
            info.bounds().space,
            crate::CoordinateSpace::VirtualDesktop
        );
        assert!(!info.is_primary);
    }

    #[test]
    fn scale_factors_use_96_dpi_as_one() {
        let at_100 = monitor(96, 96);
        let at_150 = monitor(144, 144);
        let at_200 = monitor(192, 192);
        let mixed = monitor(120, 144);

        assert!((at_100.scale_x() - 1.0).abs() < f32::EPSILON);
        assert!((at_150.scale_x() - 1.5).abs() < f32::EPSILON);
        assert!((at_200.scale_y() - 2.0).abs() < f32::EPSILON);
        assert!((mixed.scale_x() - 1.25).abs() < f32::EPSILON);
        assert!((mixed.scale_y() - 1.5).abs() < f32::EPSILON);
    }

    fn monitor_at(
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
            is_primary: false,
        }
    }

    #[test]
    fn virtual_desktop_bounds_cover_negative_origins() {
        let monitors = [
            monitor_at(1, 0, 0, 3840, 2160),
            monitor_at(2, -1920, 0, 1920, 1080),
            monitor_at(3, 3840, -1080, 1920, 1080),
        ];
        assert_eq!(
            virtual_desktop_bounds(&monitors),
            Some(Rect::virtual_desktop(-1920, -1080, 7680, 3240))
        );
    }

    #[test]
    fn virtual_desktop_bounds_include_gaps_between_monitors() {
        let monitors = [
            monitor_at(1, 0, 0, 1920, 1080),
            monitor_at(2, 3000, 0, 1920, 1080),
        ];
        assert_eq!(
            virtual_desktop_bounds(&monitors),
            Some(Rect::virtual_desktop(0, 0, 4920, 1080))
        );
    }

    #[test]
    fn virtual_desktop_bounds_handle_vertical_layouts() {
        let monitors = [
            monitor_at(1, 0, 0, 1920, 1080),
            monitor_at(2, 0, -1080, 1920, 1080),
            monitor_at(3, 0, 1080, 1920, 1080),
        ];
        assert_eq!(
            virtual_desktop_bounds(&monitors),
            Some(Rect::virtual_desktop(0, -1080, 1920, 3240))
        );
    }

    #[test]
    fn virtual_desktop_bounds_of_empty_or_single_layouts() {
        assert_eq!(virtual_desktop_bounds(&[]), None);
        let single = [monitor_at(9, -100, -200, 800, 600)];
        assert_eq!(
            virtual_desktop_bounds(&single),
            Some(Rect::virtual_desktop(-100, -200, 800, 600))
        );
    }

    #[test]
    fn virtual_desktop_monitor_id_is_a_documented_sentinel() {
        assert!(MonitorId::VIRTUAL_DESKTOP.is_virtual_desktop());
        assert_eq!(MonitorId::VIRTUAL_DESKTOP.raw(), 0);
        assert!(!MonitorId::new(1).is_virtual_desktop());
    }
}
