//! Platform-independent core types and interfaces for the screenshot engine.
//!
//! This crate defines the data model and backend contract shared by every
//! capture implementation. It contains no Windows API usage and no external
//! dependencies; Windows-specific backends live in `screenshot-windows`.
//!
//! # Coordinate conventions
//!
//! All geometry in this crate is expressed in **physical pixels**, with the
//! origin at the **top-left** corner, x increasing to the right, and y
//! increasing downwards. Logical (DPI-scaled) coordinates are never accepted
//! by the capture API. See [`Rect`], [`CoordinateSpace`], and
//! `docs/architecture.md` for the complete conventions.
//!
//! # Example
//!
//! ```
//! use screenshot_core::{
//!     CaptureSource, Frame, FrameBuffer, FrameParams, MonitorId, PixelFormat,
//! };
//!
//! let params = FrameParams {
//!     frame_id: 1,
//!     width: 2,
//!     height: 2,
//!     stride: 8,
//!     pixel_format: PixelFormat::Bgra8,
//!     timestamp_ns: 1_000,
//!     monitor_id: MonitorId::new(1),
//!     origin_x: 0,
//!     origin_y: 0,
//!     capture_source: CaptureSource::MonitorOutput,
//!     window: None,
//! };
//! let frame = Frame::new(params, FrameBuffer::zeroed(16)).unwrap();
//!
//! assert_eq!(frame.width(), 2);
//! assert_eq!(frame.row(0).unwrap().len(), 8);
//! ```
#![forbid(unsafe_code)]
#![deny(missing_docs)]

pub mod backend;
pub mod error;
pub mod frame;
pub mod geometry;
pub mod live;
pub mod monitor;
pub mod pixel_format;
pub mod window;

pub use backend::{BackendCapabilities, CaptureBackend};
pub use error::Error;
pub use frame::{CaptureSource, Frame, FrameBuffer, FrameParams};
pub use geometry::{CoordinateSpace, Rect};
pub use live::{CaptureTelemetry, LiveCaptureBackend, LiveCaptureTarget};
pub use monitor::{virtual_desktop_bounds, MonitorId, MonitorInfo};
pub use pixel_format::PixelFormat;
pub use window::{
    WindowCaptureMode, WindowCaptureOptions, WindowCaptureTarget, WindowHandle, WindowId,
    WindowIdentity, WindowInfo,
};
