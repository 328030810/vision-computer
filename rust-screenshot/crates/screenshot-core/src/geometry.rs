//! Rectangles and explicit coordinate spaces.
//!
//! Every rectangle names the coordinate space it belongs to. This prevents a
//! window-relative rectangle from being silently used as a virtual-desktop
//! rectangle, or vice versa.

use crate::monitor::MonitorId;
use crate::window::WindowId;
use std::fmt;

/// The coordinate space a [`Rect`] is expressed in.
///
/// All spaces use physical pixels, a top-left origin, x increasing to the
/// right, and y increasing downwards. Only the position of the origin and the
/// set of valid coordinates differ.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum CoordinateSpace {
    /// The whole virtual desktop. The origin is the top-left corner of the
    /// virtual desktop, which may not coincide with the primary monitor when a
    /// monitor is positioned to the left of or above it. Coordinates can be
    /// negative.
    VirtualDesktop,
    /// One monitor. The origin is the top-left corner of that monitor in
    /// physical pixels; coordinates are monitor-local.
    Monitor(MonitorId),
    /// The client area of one window. The origin is the top-left corner of the
    /// client area (excluding title bar and borders); coordinates are
    /// client-local physical pixels.
    WindowClient(WindowId),
}

impl fmt::Display for CoordinateSpace {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::VirtualDesktop => f.write_str("virtual desktop"),
            Self::Monitor(id) => write!(f, "monitor {id}"),
            Self::WindowClient(id) => write!(f, "window {id} client area"),
        }
    }
}

/// A rectangle in a named coordinate space, measured in physical pixels.
///
/// The origin of a rectangle is its top-left corner. Width and height extend
/// to the right and downwards. A zero width or height makes the rectangle
/// empty; capture operations reject empty rectangles with
/// [`crate::Error::InvalidArgument`].
///
/// # Coordinate conventions
///
/// * `x` and `y` are offsets from the origin of [`Rect::space`], in physical
///   pixels. They may be negative in [`CoordinateSpace::VirtualDesktop`].
/// * `width` and `height` are physical pixel counts, never logical pixels.
/// * Operations such as [`Rect::intersection`] only combine rectangles from
///   the same coordinate space.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Rect {
    /// Horizontal offset in physical pixels from the origin of `space`.
    pub x: i32,
    /// Vertical offset in physical pixels from the origin of `space`.
    pub y: i32,
    /// Width in physical pixels.
    pub width: u32,
    /// Height in physical pixels.
    pub height: u32,
    /// The coordinate space these offsets belong to.
    pub space: CoordinateSpace,
}

impl Rect {
    /// Creates a rectangle in an explicit coordinate space.
    pub const fn new(
        x: i32,
        y: i32,
        width: u32,
        height: u32,
        space: CoordinateSpace,
    ) -> Self {
        Self {
            x,
            y,
            width,
            height,
            space,
        }
    }

    /// Creates a rectangle in virtual-desktop physical pixels.
    pub const fn virtual_desktop(x: i32, y: i32, width: u32, height: u32) -> Self {
        Self::new(x, y, width, height, CoordinateSpace::VirtualDesktop)
    }

    /// Creates a monitor-local rectangle in physical pixels.
    pub const fn monitor(
        monitor_id: MonitorId,
        x: i32,
        y: i32,
        width: u32,
        height: u32,
    ) -> Self {
        Self::new(x, y, width, height, CoordinateSpace::Monitor(monitor_id))
    }

    /// Creates a client-area-local rectangle in physical pixels.
    ///
    /// The origin is the top-left corner of the window's client area, not the
    /// window frame and not the virtual desktop.
    pub const fn window_client(
        window_id: WindowId,
        x: i32,
        y: i32,
        width: u32,
        height: u32,
    ) -> Self {
        Self::new(
            x,
            y,
            width,
            height,
            CoordinateSpace::WindowClient(window_id),
        )
    }

    /// Returns whether the rectangle has zero width or height.
    pub const fn is_empty(&self) -> bool {
        self.width == 0 || self.height == 0
    }

    /// Returns the number of pixels covered by the rectangle.
    pub const fn area(&self) -> u64 {
        self.width as u64 * self.height as u64
    }

    /// Returns the right edge as an exclusive coordinate.
    ///
    /// The result is widened to `i64` so that large coordinates cannot
    /// overflow.
    pub const fn right(&self) -> i64 {
        self.x as i64 + self.width as i64
    }

    /// Returns the bottom edge as an exclusive coordinate.
    ///
    /// The result is widened to `i64` so that large coordinates cannot
    /// overflow.
    pub const fn bottom(&self) -> i64 {
        self.y as i64 + self.height as i64
    }

    /// Returns whether a physical-pixel point lies inside the rectangle.
    ///
    /// The left and top edges are inclusive; the right and bottom edges are
    /// exclusive. Empty rectangles contain no points.
    pub fn contains(&self, x: i32, y: i32) -> bool {
        let x = x as i64;
        let y = y as i64;
        x >= self.x as i64
            && x < self.right()
            && y >= self.y as i64
            && y < self.bottom()
    }

    /// Returns the overlapping rectangle, or `None` if the rectangles do not
    /// overlap or belong to different coordinate spaces.
    pub fn intersection(&self, other: &Rect) -> Option<Rect> {
        if self.space != other.space || self.is_empty() || other.is_empty() {
            return None;
        }

        let left = self.x.max(other.x);
        let top = self.y.max(other.y);
        let right = self.right().min(other.right());
        let bottom = self.bottom().min(other.bottom());

        if left as i64 >= right || top as i64 >= bottom {
            return None;
        }

        Some(Rect::new(
            left,
            top,
            (right - left as i64) as u32,
            (bottom - top as i64) as u32,
            self.space,
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn desktop(x: i32, y: i32, width: u32, height: u32) -> Rect {
        Rect::virtual_desktop(x, y, width, height)
    }

    #[test]
    fn constructors_record_the_coordinate_space() {
        let monitor_id = MonitorId::new(2);
        let window_id = WindowId::new(9);

        assert_eq!(
            Rect::monitor(monitor_id, 10, 20, 30, 40).space,
            CoordinateSpace::Monitor(monitor_id)
        );
        assert_eq!(
            Rect::window_client(window_id, 1, 2, 3, 4).space,
            CoordinateSpace::WindowClient(window_id)
        );
        assert_eq!(
            desktop(-5, 7, 8, 9).space,
            CoordinateSpace::VirtualDesktop
        );
    }

    #[test]
    fn edges_and_containment_use_exclusive_right_and_bottom() {
        let rect = desktop(-10, -20, 100, 50);

        assert_eq!(rect.right(), 90);
        assert_eq!(rect.bottom(), 30);
        assert!(rect.contains(-10, -20));
        assert!(rect.contains(89, 29));
        assert!(!rect.contains(90, 29));
        assert!(!rect.contains(89, 30));
        assert!(!rect.contains(-11, -20));
        assert!(!rect.contains(-10, -21));
    }

    #[test]
    fn empty_rectangles_have_no_area_and_contain_nothing() {
        let zero_width = desktop(0, 0, 0, 10);
        let zero_height = desktop(0, 0, 10, 0);

        assert!(zero_width.is_empty());
        assert!(zero_height.is_empty());
        assert_eq!(zero_width.area(), 0);
        assert!(!zero_width.contains(0, 0));
        assert!(!zero_height.contains(0, 0));
    }

    #[test]
    fn area_is_calculated_without_overflow() {
        let rect = desktop(0, 0, u32::MAX, u32::MAX);
        assert_eq!(rect.area(), u64::from(u32::MAX) * u64::from(u32::MAX));
    }

    #[test]
    fn intersection_returns_the_overlap() {
        let a = desktop(0, 0, 100, 100);
        let b = desktop(50, 25, 100, 100);

        assert_eq!(a.intersection(&b), Some(desktop(50, 25, 50, 75)));
        assert_eq!(b.intersection(&a), Some(desktop(50, 25, 50, 75)));
    }

    #[test]
    fn intersection_handles_negative_coordinates() {
        let a = desktop(-50, -50, 100, 100);
        let b = desktop(-25, -75, 100, 50);

        assert_eq!(a.intersection(&b), Some(desktop(-25, -50, 75, 25)));
    }

    #[test]
    fn touching_or_disjoint_rectangles_do_not_intersect() {
        let a = desktop(0, 0, 10, 10);
        let touching = desktop(10, 0, 10, 10);
        let disjoint = desktop(100, 100, 10, 10);

        assert_eq!(a.intersection(&touching), None);
        assert_eq!(a.intersection(&disjoint), None);
        assert_eq!(a.intersection(&desktop(0, 0, 0, 10)), None);
    }

    #[test]
    fn rectangles_in_different_spaces_never_intersect() {
        let window_id = WindowId::new(1);
        let desktop_rect = desktop(0, 0, 100, 100);
        let client_rect = Rect::window_client(window_id, 0, 0, 100, 100);

        assert_eq!(desktop_rect.intersection(&client_rect), None);
        assert_eq!(
            client_rect,
            Rect::window_client(window_id, 0, 0, 100, 100)
        );
    }

    #[test]
    fn coordinate_space_display_is_descriptive() {
        assert_eq!(CoordinateSpace::VirtualDesktop.to_string(), "virtual desktop");
        assert_eq!(
            CoordinateSpace::Monitor(MonitorId::new(3)).to_string(),
            "monitor 3"
        );
        assert_eq!(
            CoordinateSpace::WindowClient(WindowId::new(4)).to_string(),
            "window 4 client area"
        );
    }
}
