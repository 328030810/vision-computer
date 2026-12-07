//! Windows process CPU/memory sampler for capture sessions.

use screenshot_core::Error;
use screenshot_feedback::{ProcessSample, ProcessSampler};
use std::time::Instant;
use windows::Win32::Foundation::FILETIME;
use windows::Win32::System::ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
use windows::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes};

/// Samples the current process with `GetProcessTimes` and
/// `GetProcessMemoryInfo`.
///
/// CPU is reported as a percentage of one logical CPU, measured between
/// consecutive samples. Memory is the process working set in bytes. The first
/// sample reports `cpu_percent = 0.0` because no previous timestamp exists.
pub struct WindowsProcessSampler {
    last_wall: Instant,
    last_cpu_100ns: Option<u64>,
}

impl WindowsProcessSampler {
    /// Creates a sampler anchored at the current time.
    pub fn new() -> Self {
        Self {
            last_wall: Instant::now(),
            last_cpu_100ns: None,
        }
    }
}

impl Default for WindowsProcessSampler {
    fn default() -> Self {
        Self::new()
    }
}

fn filetime_ticks(value: FILETIME) -> u64 {
    (u64::from(value.dwHighDateTime) << 32) | u64::from(value.dwLowDateTime)
}

fn process_cpu_100ns() -> Result<u64, Error> {
    let mut creation = FILETIME::default();
    let mut exit = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    unsafe {
        GetProcessTimes(
            GetCurrentProcess(),
            &mut creation,
            &mut exit,
            &mut kernel,
            &mut user,
        )
        .map_err(|error| {
            Error::operation_failed(
                "benchmark",
                "GetProcessTimes",
                format!("HRESULT 0x{:08X}: {}", error.code().0 as u32, error.message()),
            )
        })?;
    }
    Ok(filetime_ticks(kernel) + filetime_ticks(user))
}

fn working_set_bytes() -> Result<u64, Error> {
    let mut counters = PROCESS_MEMORY_COUNTERS {
        cb: std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32,
        ..Default::default()
    };
    unsafe {
        GetProcessMemoryInfo(
            GetCurrentProcess(),
            &mut counters,
            std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32,
        )
        .map_err(|error| {
            Error::operation_failed(
                "benchmark",
                "GetProcessMemoryInfo",
                format!("HRESULT 0x{:08X}: {}", error.code().0 as u32, error.message()),
            )
        })?;
    }
    Ok(counters.WorkingSetSize as u64)
}

impl ProcessSampler for WindowsProcessSampler {
    fn sample(&mut self) -> Result<ProcessSample, Error> {
        let wall = Instant::now();
        let cpu = process_cpu_100ns()?;
        let cpu_percent = match self.last_cpu_100ns {
            Some(previous) => {
                let wall_100ns = wall.duration_since(self.last_wall).as_nanos() as f64 / 100.0;
                if wall_100ns <= 0.0 {
                    0.0
                } else {
                    let delta = cpu.saturating_sub(previous) as f64;
                    (delta / wall_100ns * 100.0).max(0.0)
                }
            }
            None => 0.0,
        };
        self.last_wall = wall;
        self.last_cpu_100ns = Some(cpu);
        Ok(ProcessSample {
            cpu_percent,
            memory_bytes: working_set_bytes()?,
        })
    }
}
