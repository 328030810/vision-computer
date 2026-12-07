//! Optional visual-stability detection.
//!
//! Stability is a feedback policy, not a capture requirement. When enabled,
//! the feedback waiter keeps reading the bounded mailbox after the first new
//! frame and returns only after the selected region has stopped changing for
//! [`StabilityConfig::stable_duration`]. Animations and video may never
//! stabilize; in that case the waiter returns the newest verified post-action
//! frame at [`StabilityConfig::max_wait`] with
//! [`StabilityReport::stable`] set to `false`, never an old frame and never a
//! silent success.
//!
//! Pixel comparison is sampled: every `sample_step`-th pixel in both axes is
//! compared, which keeps the cost bounded for 4K frames. The tolerance is the
//! fraction of sampled pixels that may differ while still counting as stable.
//!
//! The detector runs on the consumer side. It polls the mailbox and sleeps;
//! it never blocks the capture thread.

use crate::mailbox::{FrameRecord, LatestFrameMailbox};
use crate::synchronizer::{FrameBaseline, FreshnessPolicy};
use screenshot_core::{Frame, Rect};
use std::fmt;
use std::thread;
use std::time::{Duration, Instant};

/// Configuration for optional stability detection.
///
/// The defaults are disabled, so ordinary feedback returns the first verified
/// new frame. Enabling stability is an explicit policy choice.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StabilityConfig {
    /// Whether to wait for the image to stop changing before returning.
    pub enabled: bool,
    /// How long the region must remain unchanged to count as stable.
    pub stable_duration: Duration,
    /// Maximum time to wait for stability. When exceeded, the newest verified
    /// post-action frame is returned with [`StabilityReport::stable`] set to
    /// `false` and [`StabilityReport::timed_out`] set to `true`.
    pub max_wait: Duration,
    /// Polling interval while waiting for stability.
    pub poll_interval: Duration,
    /// Region to inspect in virtual-desktop physical pixels. `None` compares
    /// the whole frame. When feedback mode is
    /// [`crate::FeedbackMode::Region`] and this is `None`, the action's
    /// `target_region` is used.
    pub region: Option<Rect>,
    /// Fraction of sampled pixels allowed to differ while still being treated
    /// as unchanged. `0.0` means any sampled difference is a change.
    pub changed_fraction_tolerance: f64,
    /// Sample every `sample_step`-th pixel in both axes during comparison.
    pub sample_step: usize,
}

impl Default for StabilityConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            stable_duration: Duration::from_millis(100),
            max_wait: Duration::from_millis(1500),
            poll_interval: Duration::from_millis(5),
            region: None,
            changed_fraction_tolerance: 0.0,
            sample_step: 8,
        }
    }
}

impl StabilityConfig {
    /// Validates the configuration when stability is enabled.
    ///
    /// # Errors
    ///
    /// Returns [`StabilityError::InvalidConfig`] for a zero stable duration,
    /// zero polling interval, `max_wait` shorter than `stable_duration`, a
    /// tolerance outside `0.0..=1.0`, a zero sample step, or an empty region.
    pub fn validate(&self) -> Result<(), StabilityError> {
        if !self.enabled {
            return Ok(());
        }
        if self.stable_duration.is_zero() {
            return Err(StabilityError::InvalidConfig {
                detail: "stability stable_duration must be greater than zero".to_string(),
            });
        }
        if self.max_wait < self.stable_duration {
            return Err(StabilityError::InvalidConfig {
                detail: "stability max_wait must be at least stable_duration".to_string(),
            });
        }
        if self.poll_interval.is_zero() {
            return Err(StabilityError::InvalidConfig {
                detail: "stability poll_interval must be greater than zero".to_string(),
            });
        }
        if !(0.0..=1.0).contains(&self.changed_fraction_tolerance) {
            return Err(StabilityError::InvalidConfig {
                detail: format!(
                    "stability changed_fraction_tolerance {} must be within 0.0..=1.0",
                    self.changed_fraction_tolerance
                ),
            });
        }
        if self.sample_step == 0 {
            return Err(StabilityError::InvalidConfig {
                detail: "stability sample_step must be at least 1".to_string(),
            });
        }
        if let Some(region) = self.region {
            if region.is_empty() {
                return Err(StabilityError::InvalidConfig {
                    detail: "stability region must have a non-zero width and height".to_string(),
                });
            }
        }
        Ok(())
    }
}

/// Result of comparing two frames over a region.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct PixelDiff {
    /// Number of sampled pixels.
    pub sampled_pixels: u64,
    /// Number of sampled pixels that differ.
    pub changed_pixels: u64,
    /// Whether the frames differ in size, origin, or pixel format. A layout
    /// change is always treated as a visual change.
    pub geometry_changed: bool,
}

impl PixelDiff {
    /// Returns the fraction of sampled pixels that differ.
    ///
    /// A geometry change reports `1.0`. An empty comparison reports `0.0`.
    pub fn changed_fraction(&self) -> f64 {
        if self.geometry_changed {
            return 1.0;
        }
        if self.sampled_pixels == 0 {
            0.0
        } else {
            self.changed_pixels as f64 / self.sampled_pixels as f64
        }
    }
}

/// Outcome of stability detection.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StabilityReport {
    /// Whether the region stayed within tolerance for `stable_duration`.
    pub stable: bool,
    /// Whether `max_wait` expired before the region stabilized.
    pub timed_out: bool,
    /// Time spent in stability detection after the first new frame.
    pub elapsed: Duration,
    /// How long the region has been unchanged.
    pub stable_for: Duration,
    /// Number of frame comparisons performed.
    pub comparisons: u64,
    /// Changed fraction observed by the most recent comparison.
    pub last_changed_fraction: f64,
    /// Region that was inspected, if one was configured.
    pub region: Option<Rect>,
}

/// Errors from stability configuration or pixel comparison.
#[derive(Debug, Clone, PartialEq, Eq)]
#[non_exhaustive]
pub enum StabilityError {
    /// The stability configuration is invalid.
    InvalidConfig {
        /// Human-readable explanation.
        detail: String,
    },
    /// The stability region is expressed in a different coordinate space than
    /// the frame.
    CoordinateSpaceMismatch {
        /// Region supplied by the caller.
        region: Rect,
        /// Frame area in virtual-desktop physical pixels.
        frame: Rect,
    },
    /// The stability region does not intersect the frame.
    RegionOutsideFrame {
        /// Region supplied by the caller.
        region: Rect,
        /// Frame area in virtual-desktop physical pixels.
        frame: Rect,
    },
}

impl fmt::Display for StabilityError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidConfig { detail } => write!(f, "invalid stability config: {detail}"),
            Self::CoordinateSpaceMismatch { region, frame } => write!(
                f,
                "stability region uses {} coordinates but the frame is in {}",
                region.space, frame.space
            ),
            Self::RegionOutsideFrame { region, frame } => write!(
                f,
                "stability region {region:?} does not intersect the frame {frame:?}"
            ),
        }
    }
}

impl std::error::Error for StabilityError {}

/// Compares two frames over `region`, sampling every `sample_step`-th pixel in
/// both axes.
///
/// The region is in virtual-desktop physical pixels and is clipped to the
/// frame. Frames with different dimensions, origins, or pixel formats report
/// [`PixelDiff::geometry_changed`]. No pixels outside the region are compared.
///
/// # Errors
///
/// Returns [`StabilityError::CoordinateSpaceMismatch`] when the region is not
/// in the frame's coordinate space, [`StabilityError::RegionOutsideFrame`]
/// when it does not intersect the frame, and
/// [`StabilityError::InvalidConfig`] when `sample_step` is zero.
pub fn compare_frames(
    previous: &Frame,
    current: &Frame,
    region: Option<Rect>,
    sample_step: usize,
) -> Result<PixelDiff, StabilityError> {
    if sample_step == 0 {
        return Err(StabilityError::InvalidConfig {
            detail: "sample_step must be at least 1".to_string(),
        });
    }

    if previous.width() != current.width()
        || previous.height() != current.height()
        || previous.origin_x() != current.origin_x()
        || previous.origin_y() != current.origin_y()
        || previous.pixel_format() != current.pixel_format()
    {
        return Ok(PixelDiff {
            sampled_pixels: 1,
            changed_pixels: 1,
            geometry_changed: true,
        });
    }

    let frame_rect = previous.origin_rect();
    let (x0, y0, x1, y1) = match region {
        Some(region) => {
            if region.space != frame_rect.space {
                return Err(StabilityError::CoordinateSpaceMismatch {
                    region,
                    frame: frame_rect,
                });
            }
            if region.is_empty() {
                return Err(StabilityError::InvalidConfig {
                    detail: "stability region must not be empty".to_string(),
                });
            }
            let overlap = region.intersection(&frame_rect).ok_or(
                StabilityError::RegionOutsideFrame {
                    region,
                    frame: frame_rect,
                },
            )?;
            (
                (overlap.x - frame_rect.x) as u32,
                (overlap.y - frame_rect.y) as u32,
                (overlap.right() - i64::from(frame_rect.x)) as u32,
                (overlap.bottom() - i64::from(frame_rect.y)) as u32,
            )
        }
        None => (0, 0, previous.width(), previous.height()),
    };

    let bytes_per_pixel = previous.pixel_format().bytes_per_pixel() as usize;
    let mut sampled_pixels = 0u64;
    let mut changed_pixels = 0u64;

    let mut y = y0 as usize;
    while y < y1 as usize {
        let Some(previous_row) = previous.row(y as u32) else {
            break;
        };
        let Some(current_row) = current.row(y as u32) else {
            break;
        };
        let mut x = x0 as usize;
        while x < x1 as usize {
            let offset = x * bytes_per_pixel;
            let end = offset + bytes_per_pixel;
            sampled_pixels += 1;
            if previous_row[offset..end] != current_row[offset..end] {
                changed_pixels += 1;
            }
            x += sample_step;
        }
        y += sample_step;
    }

    Ok(PixelDiff {
        sampled_pixels,
        changed_pixels,
        geometry_changed: false,
    })
}

/// Waits until the newest verified frame has been unchanged for the configured
/// stable duration, or returns the newest verified frame when `max_wait`
/// expires.
///
/// `initial` must already pass `baseline`. Every subsequently considered
/// record is checked against `baseline` again under `policy`; a record that
/// fails is ignored instead of being returned.
pub(crate) fn wait_for_stability(
    mailbox: &LatestFrameMailbox,
    initial: FrameRecord,
    baseline: &FrameBaseline,
    policy: FreshnessPolicy,
    config: &StabilityConfig,
) -> Result<(FrameRecord, StabilityReport), StabilityError> {
    let start = Instant::now();
    let mut candidate = initial;
    let mut previous = std::sync::Arc::clone(&candidate.frame);
    let mut last_sequence = candidate.sequence;
    let mut stable_since = start;
    let mut comparisons = 0u64;
    let mut last_changed_fraction = 0.0;

    loop {
        let now = Instant::now();
        if let Some(record) = mailbox.latest() {
            if record.sequence > last_sequence {
                last_sequence = record.sequence;
                if baseline.validate_with(policy, &record).is_ok() {
                    let diff = compare_frames(
                        &previous,
                        &record.frame,
                        config.region,
                        config.sample_step,
                    )?;
                    comparisons += 1;
                    last_changed_fraction = diff.changed_fraction();
                    if last_changed_fraction > config.changed_fraction_tolerance {
                        stable_since = now;
                    }
                    previous = std::sync::Arc::clone(&record.frame);
                    candidate = record;
                }
            }
        }

        let now = Instant::now();
        let stable_for = now.duration_since(stable_since);
        if stable_for >= config.stable_duration {
            return Ok((
                candidate,
                StabilityReport {
                    stable: true,
                    timed_out: false,
                    elapsed: now.duration_since(start),
                    stable_for,
                    comparisons,
                    last_changed_fraction,
                    region: config.region,
                },
            ));
        }

        let elapsed = now.duration_since(start);
        if elapsed >= config.max_wait {
            return Ok((
                candidate,
                StabilityReport {
                    stable: false,
                    timed_out: true,
                    elapsed,
                    stable_for,
                    comparisons,
                    last_changed_fraction,
                    region: config.region,
                },
            ));
        }

        let remaining = config.max_wait - elapsed;
        thread::sleep(config.poll_interval.min(remaining));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use screenshot_core::{
        CaptureSource, FrameBuffer, FrameParams, MonitorId, PixelFormat, Rect,
    };
    use std::sync::Arc;

    fn frame_with(width: u32, height: u32, origin_x: i32, origin_y: i32, fill: u8) -> Frame {
        let stride = width * 4;
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("layout");
        Frame::new(
            FrameParams {
                frame_id: 1,
                width,
                height,
                stride,
                pixel_format: PixelFormat::Bgra8,
                timestamp_ns: 1,
                monitor_id: MonitorId::new(1),
                origin_x,
                origin_y,
                capture_source: CaptureSource::MonitorOutput,
                window: None,
            },
            FrameBuffer::new(vec![fill; len]),
        )
        .expect("frame")
    }

    fn frame_with_pixel(
        width: u32,
        height: u32,
        x: u32,
        y: u32,
        fill: u8,
        pixel: [u8; 4],
    ) -> Frame {
        let stride = width * 4;
        let len = Frame::required_buffer_len(width, height, stride, PixelFormat::Bgra8)
            .expect("layout");
        let mut bytes = vec![fill; len];
        let offset = y as usize * stride as usize + x as usize * 4;
        bytes[offset..offset + 4].copy_from_slice(&pixel);
        Frame::new(
            FrameParams {
                frame_id: 1,
                width,
                height,
                stride,
                pixel_format: PixelFormat::Bgra8,
                timestamp_ns: 1,
                monitor_id: MonitorId::new(1),
                origin_x: 0,
                origin_y: 0,
                capture_source: CaptureSource::MonitorOutput,
                window: None,
            },
            FrameBuffer::new(bytes),
        )
        .expect("frame")
    }

    #[test]
    fn identical_frames_report_no_change() {
        let a = frame_with(8, 8, 0, 0, 5);
        let b = frame_with(8, 8, 0, 0, 5);
        let diff = compare_frames(&a, &b, None, 1).expect("compare");
        assert_eq!(diff.sampled_pixels, 64);
        assert_eq!(diff.changed_pixels, 0);
        assert_eq!(diff.changed_fraction(), 0.0);
    }

    #[test]
    fn any_difference_counts_as_change_with_zero_tolerance() {
        let a = frame_with_pixel(8, 8, 3, 4, 5, [1, 2, 3, 4]);
        let b = frame_with(8, 8, 0, 0, 5);
        let diff = compare_frames(&a, &b, None, 1).expect("compare");
        assert_eq!(diff.changed_pixels, 1);
        assert_eq!(diff.changed_fraction(), 1.0 / 64.0);
    }

    #[test]
    fn region_limits_the_comparison_to_its_pixels() {
        // Change at (0,0), compare the disjoint region (4,4)-(8,8).
        let a = frame_with_pixel(8, 8, 0, 0, 2, [9, 9, 9, 9]);
        let b = frame_with(8, 8, 0, 0, 2);
        let region = Rect::virtual_desktop(4, 4, 4, 4);
        let diff = compare_frames(&a, &b, Some(region), 1).expect("compare");
        assert_eq!(diff.sampled_pixels, 16);
        assert_eq!(diff.changed_pixels, 0);

        // The same change is detected when the region contains it.
        let region = Rect::virtual_desktop(0, 0, 4, 4);
        let diff = compare_frames(&a, &b, Some(region), 1).expect("compare");
        assert_eq!(diff.changed_pixels, 1);
    }

    #[test]
    fn sampling_visits_every_step_pixel_in_both_axes() {
        let a = frame_with(8, 8, 0, 0, 1);
        let b = frame_with(8, 8, 0, 0, 1);
        let diff = compare_frames(&a, &b, None, 4).expect("compare");
        assert_eq!(diff.sampled_pixels, 4);
    }

    #[test]
    fn offsets_and_sizes_are_respected_for_offset_frames() {
        let a = frame_with(4, 4, 100, 50, 3);
        let b = frame_with(4, 4, 100, 50, 3);
        let region = Rect::virtual_desktop(100, 50, 4, 4);
        let diff = compare_frames(&a, &b, Some(region), 1).expect("compare");
        assert_eq!(diff.sampled_pixels, 16);
        assert_eq!(diff.changed_pixels, 0);
    }

    #[test]
    fn geometry_changes_are_reported_as_changes() {
        let a = frame_with(4, 4, 0, 0, 1);
        let b = frame_with(8, 8, 0, 0, 1);
        let diff = compare_frames(&a, &b, None, 1).expect("compare");
        assert!(diff.geometry_changed);
        assert_eq!(diff.changed_fraction(), 1.0);
    }

    #[test]
    fn invalid_regions_are_clear_errors() {
        let a = frame_with(4, 4, 0, 0, 1);
        let b = frame_with(4, 4, 0, 0, 1);

        let error = compare_frames(&a, &b, Some(Rect::virtual_desktop(50, 50, 4, 4)), 1)
            .expect_err("outside region");
        assert!(matches!(error, StabilityError::RegionOutsideFrame { .. }));

        let error = compare_frames(&a, &b, None, 0).expect_err("zero step");
        assert!(matches!(error, StabilityError::InvalidConfig { .. }));

        let client = Rect::window_client(
            screenshot_core::WindowId::new(1),
            0,
            0,
            2,
            2,
        );
        let error = compare_frames(&a, &b, Some(client), 1).expect_err("space mismatch");
        assert!(matches!(
            error,
            StabilityError::CoordinateSpaceMismatch { .. }
        ));
    }

    #[test]
    fn disabled_stability_accepts_any_fields() {
        let config = StabilityConfig {
            enabled: false,
            poll_interval: Duration::ZERO,
            sample_step: 0,
            ..StabilityConfig::default()
        };
        config.validate().expect("disabled stability is not validated");
    }

    #[test]
    fn invalid_enabled_configurations_are_rejected() {
        let base = StabilityConfig {
            enabled: true,
            ..StabilityConfig::default()
        };
        assert!(base.validate().is_ok());

        let mut invalid = base;
        invalid.stable_duration = Duration::ZERO;
        assert!(invalid.validate().is_err());

        let mut invalid = base;
        invalid.max_wait = Duration::from_millis(1);
        assert!(invalid.validate().is_err());

        let mut invalid = base;
        invalid.poll_interval = Duration::ZERO;
        assert!(invalid.validate().is_err());

        let mut invalid = base;
        invalid.changed_fraction_tolerance = 1.5;
        assert!(invalid.validate().is_err());

        let mut invalid = base;
        invalid.sample_step = 0;
        assert!(invalid.validate().is_err());

        let mut invalid = base;
        invalid.region = Some(Rect::virtual_desktop(0, 0, 0, 4));
        assert!(invalid.validate().is_err());
    }

    #[test]
    fn stability_waits_for_the_configured_unchanged_duration() {
        let mailbox = Arc::new(
            LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox"),
        );
        let region = Rect::virtual_desktop(0, 0, 8, 8);
        let frame = Arc::new(frame_with(8, 8, 0, 0, 1));
        let candidate = mailbox.publish(Arc::clone(&frame), region, true);
        let record = mailbox.latest().expect("record");
        let baseline = FrameBaseline::from_record(Some(&record));

        // A thread publishes one changed frame after 35 ms, then only repeats
        // of that content. Stability must restart at the change.
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(35));
                let mut changed = frame_with(8, 8, 0, 0, 90);
                changed = Frame::new(
                    FrameParams {
                        frame_id: 2,
                        ..changed.params()
                    },
                    changed.into_data(),
                )
                .expect("changed frame");
                mailbox.publish(Arc::new(changed), region, true);
                for id in 3..=30 {
                    let repeat = frame_with(8, 8, 0, 0, 90);
                    let repeat = Frame::new(
                        FrameParams {
                            frame_id: id,
                            ..repeat.params()
                        },
                        repeat.into_data(),
                    )
                    .expect("repeat");
                    mailbox.publish(Arc::new(repeat), region, false);
                    std::thread::sleep(Duration::from_millis(5));
                }
            })
        };
        let _ = candidate;

        let config = StabilityConfig {
            enabled: true,
            stable_duration: Duration::from_millis(80),
            max_wait: Duration::from_secs(2),
            poll_interval: Duration::from_millis(2),
            region: Some(region),
            changed_fraction_tolerance: 0.0,
            sample_step: 1,
        };
        let (final_record, report) =
            wait_for_stability(
                &mailbox,
                record,
                &baseline,
                FreshnessPolicy::NewContent,
                &config,
            ).expect("stability");

        assert!(report.stable);
        assert!(!report.timed_out);
        assert!(report.stable_for >= config.stable_duration);
        assert!(report.elapsed >= Duration::from_millis(100));
        assert!(report.comparisons >= 1);
        assert_eq!(report.last_changed_fraction, 0.0);
        assert!(final_record.frame_id() > 1);
        publisher.join().expect("publisher");
    }

    #[test]
    fn stability_max_wait_returns_latest_verified_frame_without_claiming_success() {
        let mailbox = Arc::new(
            LatestFrameMailbox::new(crate::MailboxConfig::default()).expect("mailbox"),
        );
        let region = Rect::virtual_desktop(0, 0, 8, 8);
        let initial = Arc::new(frame_with(8, 8, 0, 0, 1));
        mailbox.publish(Arc::clone(&initial), region, true);
        let record = mailbox.latest().expect("record");
        let baseline = FrameBaseline::from_record(Some(&record));

        // Never-stable content: every publish changes one pixel.
        let publisher = {
            let mailbox = Arc::clone(&mailbox);
            std::thread::spawn(move || {
                for id in 2..=200u64 {
                    let value = (id % 200) as u8;
                    let changed = frame_with(8, 8, 0, 0, value);
                    let changed = Frame::new(
                        FrameParams {
                            frame_id: id,
                            ..changed.params()
                        },
                        changed.into_data(),
                    )
                    .expect("changed");
                    mailbox.publish(Arc::new(changed), region, true);
                    std::thread::sleep(Duration::from_millis(2));
                }
            })
        };

        let config = StabilityConfig {
            enabled: true,
            stable_duration: Duration::from_millis(50),
            max_wait: Duration::from_millis(60),
            poll_interval: Duration::from_millis(2),
            region: Some(region),
            changed_fraction_tolerance: 0.0,
            sample_step: 1,
        };
        let (final_record, report) =
            wait_for_stability(
                &mailbox,
                record,
                &baseline,
                FreshnessPolicy::NewContent,
                &config,
            ).expect("stability");

        assert!(!report.stable);
        assert!(report.timed_out);
        assert!(report.elapsed >= config.max_wait);
        assert!(final_record.frame_id() > 1);
        assert!(baseline.validate(&final_record).is_ok());
        assert!(report.last_changed_fraction > 0.0);
        publisher.join().expect("publisher");
    }
}
