//! DPI-awareness probe used by the Phase 3 real-desktop tests.
//!
//! Launches with a requested DPI awareness context and reports what Windows
//! actually exposes: the raw monitor rectangle (`GetMonitorInfo`), the display
//! mode (`EnumDisplaySettings`, always physical), and the effective DPI. By
//! comparing an unaware child with a Per-Monitor-V2 child, the tests verify the
//! real physical-to-logical virtualization factor of the attached display.
//!
//! Usage: `dpi_probe <unaware|system|per-monitor|per-monitor-v2>`

use screenshot_windows::dpi::dpi_awareness;
use windows::core::PCWSTR;
use windows::Win32::Foundation::{LPARAM, RECT, TRUE};
use windows::Win32::Graphics::Gdi::{
    EnumDisplayMonitors, EnumDisplaySettingsExW, GetMonitorInfoW, DEVMODEW, ENUM_CURRENT_SETTINGS,
    HDC, HMONITOR, MONITORINFO, MONITORINFOEXW,
};
use windows::Win32::UI::HiDpi::{
    GetDpiForMonitor, SetProcessDpiAwarenessContext, MDT_EFFECTIVE_DPI,
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    DPI_AWARENESS_CONTEXT_SYSTEM_AWARE, DPI_AWARENESS_CONTEXT_UNAWARE,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetSystemMetrics, MONITORINFOF_PRIMARY, SM_CMONITORS, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN,
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
};

struct Monitors(Vec<(String, RECT, bool, HMONITOR)>);

fn main() {
    let requested = std::env::args().nth(1).unwrap_or_else(|| "unaware".to_string());
    let context = match requested.as_str() {
        "unaware" => DPI_AWARENESS_CONTEXT_UNAWARE,
        "system" => DPI_AWARENESS_CONTEXT_SYSTEM_AWARE,
        "per-monitor" => DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE,
        "per-monitor-v2" => DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
        other => {
            eprintln!("unknown awareness mode {other:?}");
            std::process::exit(2);
        }
    };
    let set_result = unsafe { SetProcessDpiAwarenessContext(context) };
    println!("requested={requested}");
    println!("set_ok={}", set_result.is_ok());
    println!("actual={}", dpi_awareness());

    unsafe extern "system" fn enum_proc(
        hmonitor: HMONITOR,
        _hdc: HDC,
        _rect: *mut RECT,
        lparam: LPARAM,
    ) -> windows::core::BOOL {
        let monitors = unsafe { &mut *(lparam.0 as *mut Monitors) };
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = std::mem::size_of::<MONITORINFOEXW>() as u32;
        if unsafe { GetMonitorInfoW(hmonitor, &mut info as *mut _ as *mut MONITORINFO) }.as_bool() {
            let len = info
                .szDevice
                .iter()
                .position(|&c| c == 0)
                .unwrap_or(info.szDevice.len());
            let name = String::from_utf16_lossy(&info.szDevice[..len]);
            let primary = info.monitorInfo.dwFlags & MONITORINFOF_PRIMARY != 0;
            monitors
                .0
                .push((name, info.monitorInfo.rcMonitor, primary, hmonitor));
        }
        TRUE
    }

    let mut monitors = Monitors(Vec::new());
    unsafe {
        let _ = EnumDisplayMonitors(
            None,
            None,
            Some(enum_proc),
            LPARAM(&mut monitors as *mut _ as isize),
        );
    }
    println!("monitor_count={}", monitors.0.len());
    for (name, rect, primary, hmonitor) in &monitors.0 {
        let width = rect.right - rect.left;
        let height = rect.bottom - rect.top;
        let mut dpi_x = 0u32;
        let mut dpi_y = 0u32;
        let dpi_ok = unsafe { GetDpiForMonitor(*hmonitor, MDT_EFFECTIVE_DPI, &mut dpi_x, &mut dpi_y) }
            .is_ok();
        let mut devmode = DEVMODEW {
            dmSize: std::mem::size_of::<DEVMODEW>() as u16,
            ..Default::default()
        };
        let mut wide: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
        let mode_ok = unsafe {
            EnumDisplaySettingsExW(
                PCWSTR(wide.as_mut_ptr()),
                ENUM_CURRENT_SETTINGS,
                &mut devmode,
                windows::Win32::Graphics::Gdi::ENUM_DISPLAY_SETTINGS_FLAGS(0),
            )
        }
        .as_bool();
        println!(
            "monitor name={name} rect=({},{} {}x{}) primary={primary} \
             display_mode={}x{} dpi={}x{} dpi_query_ok={dpi_ok}",
            rect.left,
            rect.top,
            width,
            height,
            if mode_ok { devmode.dmPelsWidth } else { 0 },
            if mode_ok { devmode.dmPelsHeight } else { 0 },
            dpi_x,
            dpi_y
        );
    }
    unsafe {
        println!("sm_monitors={}", GetSystemMetrics(SM_CMONITORS));
        println!(
            "virtual_screen=({},{} {}x{})",
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        );
    }
}
