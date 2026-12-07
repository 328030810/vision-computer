//! Display enumeration, topology snapshots, and monitor lookup.

use screenshot_core::{Error, MonitorId, MonitorInfo, Rect};
use windows::core::BOOL;
use windows::Win32::Foundation::{LPARAM, RECT, TRUE};
use windows::Win32::Graphics::Gdi::{
    EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITORINFO, MONITORINFOEXW,
};
use windows::Win32::UI::HiDpi::MDT_EFFECTIVE_DPI;
use windows::Win32::UI::WindowsAndMessaging::MONITORINFOF_PRIMARY;

/// A monitor description together with the native handle used for capture.
#[derive(Debug, Clone)]
pub(crate) struct MonitorRecord {
    pub info: MonitorInfo,
    pub hmonitor: HMONITOR,
}

/// A snapshot of the active display topology.
///
/// Capture methods take a snapshot before acquiring pixels and compare it with
/// the topology afterwards. A changed topology invalidates the frame metadata:
/// the frame is discarded and [`Error::DisplayTopologyChanged`] is returned
/// instead of reporting pixels under a stale monitor origin or size.
#[derive(Debug, Clone)]
pub(crate) struct TopologySnapshot {
    monitors: Vec<MonitorInfo>,
}

impl TopologySnapshot {
    /// Captures the current topology.
    pub(crate) fn capture() -> Result<Self, Error> {
        Ok(Self {
            monitors: enumerate_monitors()?,
        })
    }

    /// Builds a snapshot from monitors that were just enumerated.
    pub(crate) fn from_monitors(monitors: Vec<MonitorInfo>) -> Self {
        Self { monitors }
    }

    /// Re-enumerates the topology and returns an error if it differs from this
    /// snapshot.
    pub(crate) fn ensure_unchanged(&self, operation: &'static str) -> Result<(), Error> {
        let current = enumerate_monitors()?;
        if same_topology(&self.monitors, &current) {
            Ok(())
        } else {
            Err(Error::display_topology_changed(format!(
                "{operation}: {}; the captured frame was discarded",
                describe_difference(&self.monitors, &current)
            )))
        }
    }
}

fn monitor_not_found(id: MonitorId) -> Error {
    Error::monitor_not_found(format!(
        "monitor {} is not present in the current display topology; re-enumerate monitors \
         and retry",
        id.raw()
    ))
}

/// Returns the raw backend identifier of a native monitor handle.
pub fn monitor_id_from_hmonitor(hmonitor: isize) -> MonitorId {
    MonitorId::new(hmonitor as usize as u64)
}

/// Reconstructs a native monitor handle from a backend monitor id.
pub fn hmonitor_from_monitor_id(id: MonitorId) -> HMONITOR {
    HMONITOR(id.raw() as usize as *mut core::ffi::c_void)
}

/// Enumerates all active monitors.
///
/// The returned metadata is in physical pixels. Monitor ids are the native
/// `HMONITOR` bit patterns, stable while the display topology does not change.
/// The calling process must be Per-Monitor-V2 DPI aware; this function
/// enforces that requirement and returns an error instead of reporting
/// virtualized logical coordinates.
///
/// # Errors
///
/// Returns [`Error::OperationFailed`] when the display enumeration fails, a
/// monitor's effective DPI cannot be queried, or no monitors are reported.
/// Failing to enumerate normally means the process cannot access the
/// interactive desktop.
pub fn enumerate_monitors() -> Result<Vec<MonitorInfo>, Error> {
    Ok(monitor_records()?
        .into_iter()
        .map(|record| record.info)
        .collect())
}

struct EnumState {
    records: Vec<MonitorRecord>,
    error: Option<Error>,
}

/// Enumerates monitors with their native handles.
pub(crate) fn monitor_records() -> Result<Vec<MonitorRecord>, Error> {
    crate::dpi::ensure_per_monitor_v2()?;

    unsafe extern "system" fn enum_proc(
        hmonitor: HMONITOR,
        _hdc: HDC,
        _rect: *mut RECT,
        lparam: LPARAM,
    ) -> BOOL {
        // SAFETY: `lparam` points to the `EnumState` owned by the caller for
        // the duration of the synchronous EnumDisplayMonitors call.
        let state = unsafe { &mut *(lparam.0 as *mut EnumState) };
        match record_for(hmonitor) {
            Ok(Some(record)) => state.records.push(record),
            Ok(None) => {}
            Err(error) => {
                if state.error.is_none() {
                    state.error = Some(error);
                }
            }
        }
        TRUE
    }

    let mut state = EnumState {
        records: Vec::new(),
        error: None,
    };
    let ok = unsafe {
        EnumDisplayMonitors(
            None,
            None,
            Some(enum_proc),
            LPARAM(&mut state as *mut _ as isize),
        )
    };
    if !ok.as_bool() {
        return Err(Error::operation_failed(
            "windows",
            "enumerate_monitors",
            format!(
                "EnumDisplayMonitors failed (GetLastError={})",
                unsafe { windows::Win32::Foundation::GetLastError().0 }
            ),
        ));
    }
    if let Some(error) = state.error {
        return Err(error);
    }
    if state.records.is_empty() {
        return Err(Error::operation_failed(
            "windows",
            "enumerate_monitors",
            "EnumDisplayMonitors reported no monitors",
        ));
    }
    Ok(state.records)
}

fn record_for(hmonitor: HMONITOR) -> Result<Option<MonitorRecord>, Error> {
    unsafe {
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
        let ok = GetMonitorInfoW(hmonitor, &mut info as *mut _ as *mut MONITORINFO);
        if !ok.as_bool() {
            // The monitor disappeared between the enumeration callback and the
            // query. Skip it; the post-capture topology check reports the
            // change to the caller.
            return Ok(None);
        }
        let rc = info.monitorInfo.rcMonitor;
        let width = i64::from(rc.right) - i64::from(rc.left);
        let height = i64::from(rc.bottom) - i64::from(rc.top);
        if width <= 0 || height <= 0 {
            return Ok(None);
        }
        let name_len = info
            .szDevice
            .iter()
            .position(|&c| c == 0)
            .unwrap_or(info.szDevice.len());
        let mut name = String::from_utf16_lossy(&info.szDevice[..name_len]);
        if name.is_empty() {
            name = format!("display-{}", hmonitor.0 as usize);
        }
        let mut dpi_x = 0u32;
        let mut dpi_y = 0u32;
        let dpi_result = windows::Win32::UI::HiDpi::GetDpiForMonitor(
            hmonitor,
            MDT_EFFECTIVE_DPI,
            &mut dpi_x,
            &mut dpi_y,
        );
        if dpi_result.is_err() || dpi_x == 0 || dpi_y == 0 {
            return Err(Error::operation_failed(
                "windows",
                "enumerate_monitors",
                format!(
                    "GetDpiForMonitor failed for monitor {name:?} (HRESULT=0x{:08X}); \
                     DPI metadata would be wrong, so the monitor is not reported",
                    dpi_result
                        .err()
                        .map(|error| error.code().0 as u32)
                        .unwrap_or(0)
                ),
            ));
        }
        Ok(Some(MonitorRecord {
            info: MonitorInfo {
                id: monitor_id_from_hmonitor(hmonitor.0 as usize as isize),
                name,
                width: width as u32,
                height: height as u32,
                origin_x: rc.left,
                origin_y: rc.top,
                dpi_x,
                dpi_y,
                is_primary: info.monitorInfo.dwFlags & MONITORINFOF_PRIMARY != 0,
            },
            hmonitor,
        }))
    }
}

/// Finds a monitor by backend id in the current topology.
pub(crate) fn monitor_by_id(id: MonitorId) -> Result<MonitorRecord, Error> {
    monitor_records()?
        .into_iter()
        .find(|record| record.info.id == id)
        .ok_or_else(|| monitor_not_found(id))
}

/// Finds the single monitor that fully contains `rect`.
///
/// The rectangle must be in virtual-desktop or monitor-local physical pixels.
/// Regions spanning more than one monitor are rejected: callers must use
/// [`screenshot_core::CaptureBackend::capture_virtual_desktop`] for a
/// multi-monitor frame.
pub(crate) fn monitor_containing(rect: Rect) -> Result<MonitorRecord, Error> {
    let records = monitor_records()?;
    let (x, y) = match rect.space {
        screenshot_core::CoordinateSpace::VirtualDesktop => (rect.x, rect.y),
        screenshot_core::CoordinateSpace::Monitor(id) => {
            let record = records
                .iter()
                .find(|record| record.info.id == id)
                .ok_or_else(|| monitor_not_found(id))?;
            (
                record.info.origin_x + rect.x,
                record.info.origin_y + rect.y,
            )
        }
        screenshot_core::CoordinateSpace::WindowClient(_) => {
            return Err(Error::invalid_argument(
                "monitor_containing does not accept window-client coordinates",
            ));
        }
    };
    let right = i64::from(x) + i64::from(rect.width);
    let bottom = i64::from(y) + i64::from(rect.height);
    records
        .into_iter()
        .find(|record| {
            let m = &record.info;
            i64::from(x) >= i64::from(m.origin_x)
                && i64::from(y) >= i64::from(m.origin_y)
                && right <= i64::from(m.origin_x) + i64::from(m.width)
                && bottom <= i64::from(m.origin_y) + i64::from(m.height)
        })
        .ok_or_else(|| {
            Error::invalid_argument(format!(
                "region ({x},{y},{}x{}) is not fully contained in a single monitor; \
                 multi-monitor regions require capture_virtual_desktop",
                rect.width, rect.height
            ))
        })
}

/// Returns whether two monitor lists describe the same topology.
///
/// Device names, ids, origins, sizes, and DPI all participate. The order of
/// monitors is irrelevant.
pub(crate) fn same_topology(a: &[MonitorInfo], b: &[MonitorInfo]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    a.iter().all(|monitor| b.iter().any(|other| monitor == other))
}

/// Describes how `current` differs from `previous` for an error message.
pub(crate) fn describe_difference(previous: &[MonitorInfo], current: &[MonitorInfo]) -> String {
    let mut parts = Vec::new();
    for monitor in previous {
        match current.iter().find(|other| other.id == monitor.id) {
            None => parts.push(format!("monitor {} ({}) was disconnected", monitor.id, monitor.name)),
            Some(other) if other != monitor => parts.push(format!(
                "monitor {} ({}) changed from ({},{} {}x{} @ {} DPI) to ({},{} {}x{} @ {} DPI)",
                monitor.id,
                monitor.name,
                monitor.origin_x,
                monitor.origin_y,
                monitor.width,
                monitor.height,
                monitor.dpi_x,
                other.origin_x,
                other.origin_y,
                other.width,
                other.height,
                other.dpi_x
            )),
            Some(_) => {}
        }
    }
    for monitor in current {
        if !previous.iter().any(|other| other.id == monitor.id) {
            parts.push(format!("monitor {} ({}) was connected", monitor.id, monitor.name));
        }
    }
    if parts.is_empty() {
        "the monitor set differs".to_string()
    } else {
        parts.join("; ")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn monitor_id_round_trips_through_a_handle() {
        let id = monitor_id_from_hmonitor(0x1234);
        assert_eq!(id.raw(), 0x1234);
        assert_eq!(hmonitor_from_monitor_id(id).0 as usize, 0x1234usize);
    }

    fn monitor(id: u64, x: i32, y: i32, w: u32, h: u32, dpi: u32) -> MonitorInfo {
        MonitorInfo {
            id: MonitorId::new(id),
            name: format!("\\\\.\\DISPLAY{id}"),
            width: w,
            height: h,
            origin_x: x,
            origin_y: y,
            dpi_x: dpi,
            dpi_y: dpi,
            is_primary: id == 1,
        }
    }

    #[test]
    fn topology_comparison_ignores_order_but_not_geometry() {
        let a = [monitor(1, 0, 0, 1920, 1080, 96), monitor(2, 1920, 0, 3840, 2160, 288)];
        let reordered = [monitor(2, 1920, 0, 3840, 2160, 288), monitor(1, 0, 0, 1920, 1080, 96)];
        assert!(same_topology(&a, &reordered));

        let moved = [monitor(1, 0, 0, 1920, 1080, 96), monitor(2, -3840, 0, 3840, 2160, 288)];
        assert!(!same_topology(&a, &moved));

        let rescaled = [monitor(1, 0, 0, 1920, 1080, 96), monitor(2, 1920, 0, 3840, 2160, 192)];
        assert!(!same_topology(&a, &rescaled));

        let removed = [monitor(1, 0, 0, 1920, 1080, 96)];
        assert!(!same_topology(&a, &removed));
        assert!(!same_topology(&a, &[]));
    }

    #[test]
    fn difference_description_names_disconnect_and_change() {
        let previous = [monitor(1, 0, 0, 1920, 1080, 96), monitor(2, 1920, 0, 3840, 2160, 288)];
        let current = [monitor(1, 0, 0, 1920, 1080, 120), monitor(3, 5760, 0, 1280, 720, 96)];
        let text = describe_difference(&previous, &current);
        assert!(text.contains("monitor 2"), "{text}");
        assert!(text.contains("disconnected"), "{text}");
        assert!(text.contains("monitor 1"), "{text}");
        assert!(text.contains("changed"), "{text}");
        assert!(text.contains("monitor 3"), "{text}");
        assert!(text.contains("connected"), "{text}");
    }
}
