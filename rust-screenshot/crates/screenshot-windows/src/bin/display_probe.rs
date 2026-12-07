//! Real display-topology diagnostic.
//!
//! Prints the monitor topology seen by a Per-Monitor-V2 process in the current
//! desktop session, plus the Win32 virtual-screen metrics, so that multi-monitor
//! and DPI test results can be compared against an independent source.
//!
//! Run it with the console user's interactive logon token (a per-user
//! scheduled task with `LogonType=Interactive`); a network logon token cannot
//! access the interactive display.

use screenshot_windows::dpi;
use screenshot_windows::enumerate_monitors;
use windows::Win32::UI::HiDpi::{
    AreDpiAwarenessContextsEqual, GetThreadDpiAwarenessContext,
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_CMONITORS, SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
};

fn main() {
    println!("process_id={}", std::process::id());
    println!(
        "session_name={:?}",
        std::env::var("SESSIONNAME").unwrap_or_default()
    );
    println!(
        "interactive_token={}",
        screenshot_windows::winerror::has_interactive_token()
    );

    match dpi::ensure_per_monitor_v2() {
        Ok(()) => println!("ensure_per_monitor_v2=ok"),
        Err(error) => println!("ensure_per_monitor_v2=ERROR {error}"),
    }
    let context = unsafe { GetThreadDpiAwarenessContext() };
    println!(
        "awareness_is_per_monitor_v2={}",
        unsafe { AreDpiAwarenessContextsEqual(context, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) }
            .as_bool()
    );
    println!("dpi_awareness={:?}", dpi::dpi_awareness());

    match enumerate_monitors() {
        Ok(monitors) => {
            println!("monitor_count={}", monitors.len());
            for monitor in &monitors {
                println!(
                    "monitor id={} name={:?} bounds=({},{} {}x{}) dpi={}x{} scale={:.3}x{:.3} primary={}",
                    monitor.id,
                    monitor.name,
                    monitor.origin_x,
                    monitor.origin_y,
                    monitor.width,
                    monitor.height,
                    monitor.dpi_x,
                    monitor.dpi_y,
                    monitor.scale_x(),
                    monitor.scale_y(),
                    monitor.is_primary
                );
            }
        }
        Err(error) => println!("monitor_enumeration=ERROR {error}"),
    }

    unsafe {
        println!(
            "sm_monitors={} virtual_screen=({},{} {}x{})",
            GetSystemMetrics(SM_CMONITORS),
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        );
    }
}
