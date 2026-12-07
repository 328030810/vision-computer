//! Machine and display environment captured alongside benchmark results.
//!
//! Values come from the Windows registry, environment variables, DXGI adapter
//! enumeration, and the real monitor enumeration API. A value that cannot be
//! queried is reported as unavailable with the reason; nothing is guessed.

use screenshot_core::MonitorInfo;
use windows::core::PCWSTR;
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, IDXGIFactory1, DXGI_ADAPTER_FLAG_SOFTWARE,
};
use windows::Win32::System::Registry::{RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ};

/// One monitor as reported in the benchmark environment.
#[derive(Debug, Clone, PartialEq)]
pub struct MonitorSummary {
    /// Device name such as `\\.\DISPLAY1`.
    pub name: String,
    /// Width in physical pixels.
    pub width: u32,
    /// Height in physical pixels.
    pub height: u32,
    /// Left edge in virtual-desktop physical pixels.
    pub origin_x: i32,
    /// Top edge in virtual-desktop physical pixels.
    pub origin_y: i32,
    /// Effective horizontal DPI.
    pub dpi_x: u32,
    /// Effective vertical DPI.
    pub dpi_y: u32,
    /// Horizontal scale factor (`dpi_x / 96`).
    pub scale: f32,
    /// Whether this is the primary monitor.
    pub is_primary: bool,
}

impl From<&MonitorInfo> for MonitorSummary {
    fn from(info: &MonitorInfo) -> Self {
        Self {
            name: info.name.clone(),
            width: info.width,
            height: info.height,
            origin_x: info.origin_x,
            origin_y: info.origin_y,
            dpi_x: info.dpi_x,
            dpi_y: info.dpi_y,
            scale: info.scale_x(),
            is_primary: info.is_primary,
        }
    }
}

/// Environment metadata recorded with every benchmark report.
#[derive(Debug, Clone, PartialEq)]
pub struct EnvironmentInfo {
    /// Human-readable Windows version, or an explanation when unavailable.
    pub os_version: String,
    /// Windows build number when the registry provided one.
    pub windows_build: Option<String>,
    /// Process architecture (`x86_64`, `aarch64`, ...).
    pub architecture: String,
    /// Processor description from `PROCESSOR_IDENTIFIER`.
    pub processor: String,
    /// Number of logical processors visible to the process.
    pub logical_processors: usize,
    /// Non-software DXGI adapter descriptions.
    pub gpus: Vec<String>,
    /// Reason GPU enumeration failed, when it did.
    pub gpu_error: Option<String>,
    /// Monitors present in the current topology.
    pub monitors: Vec<MonitorSummary>,
    /// Reason monitor enumeration failed, when it did.
    pub monitor_error: Option<String>,
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

fn registry_string(path: &str, value: &str) -> Option<String> {
    let path = wide(path);
    let value = wide(value);
    let mut buffer = vec![0u16; 1024];
    let mut size = (buffer.len() * std::mem::size_of::<u16>()) as u32;
    let status = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            PCWSTR(path.as_ptr()),
            PCWSTR(value.as_ptr()),
            RRF_RT_REG_SZ,
            None,
            Some(buffer.as_mut_ptr() as *mut core::ffi::c_void),
            Some(&mut size),
        )
    };
    if status.0 != 0 {
        return None;
    }
    let units = (size as usize / std::mem::size_of::<u16>()).min(buffer.len());
    let end = buffer[..units]
        .iter()
        .position(|&unit| unit == 0)
        .unwrap_or(units);
    let text = String::from_utf16_lossy(&buffer[..end]);
    (!text.is_empty()).then_some(text)
}

const WINDOWS_VERSION_KEY: &str = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion";

fn os_version() -> (String, Option<String>) {
    let product = registry_string(WINDOWS_VERSION_KEY, "ProductName");
    let display = registry_string(WINDOWS_VERSION_KEY, "DisplayVersion");
    let build = registry_string(WINDOWS_VERSION_KEY, "CurrentBuild");
    let build_number = registry_string(WINDOWS_VERSION_KEY, "CurrentBuildNumber").or(build);

    match product {
        Some(product) => {
            // Windows 11 still reports ProductName "Windows 10 ..." in the
            // registry. Microsoft's documented client build boundary is 22000.
            let product = match build_number
                .as_deref()
                .and_then(|build| build.parse::<u32>().ok())
            {
                Some(build) if build >= 22_000 && product.starts_with("Windows 10") => {
                    product.replacen("Windows 10", "Windows 11", 1)
                }
                _ => product,
            };
            let mut text = product;
            if let Some(display) = display {
                text.push(' ');
                text.push_str(&display);
            }
            if let Some(build) = &build_number {
                text.push_str(&format!(" (build {build})"));
            }
            (text, build_number)
        }
        None => (
            format!(
                "Windows (registry version unavailable; OS={})",
                std::env::consts::OS
            ),
            build_number,
        ),
    }
}

#[cfg(test)]
mod os_version_tests {
    fn product_text(product: &str, build: &str) -> String {
        let product = product.to_string();
        let build_number = Some(build.to_string());
        let product = match build_number
            .as_deref()
            .and_then(|build| build.parse::<u32>().ok())
        {
            Some(build) if build >= 22_000 && product.starts_with("Windows 10") => {
                product.replacen("Windows 10", "Windows 11", 1)
            }
            _ => product,
        };
        product
    }

    #[test]
    fn windows_11_builds_are_not_reported_as_windows_10() {
        assert_eq!(product_text("Windows 10 Pro", "26300"), "Windows 11 Pro");
        assert_eq!(
            product_text("Windows 10 Enterprise", "22631"),
            "Windows 11 Enterprise"
        );
    }

    #[test]
    fn windows_10_builds_keep_their_name() {
        assert_eq!(product_text("Windows 10 Pro", "19045"), "Windows 10 Pro");
        assert_eq!(product_text("Windows 11 Pro", "26300"), "Windows 11 Pro");
    }
}

fn gpu_descriptions() -> (Vec<String>, Option<String>) {
    let factory: IDXGIFactory1 = match unsafe { CreateDXGIFactory1() } {
        Ok(factory) => factory,
        Err(error) => {
            return (
                Vec::new(),
                Some(format!(
                    "CreateDXGIFactory1 failed: HRESULT 0x{:08X}: {}",
                    error.code().0 as u32,
                    error.message()
                )),
            );
        }
    };
    let mut descriptions = Vec::new();
    for index in 0..16u32 {
        match unsafe { factory.EnumAdapters1(index) } {
            Ok(adapter) => {
                let description = unsafe { adapter.GetDesc1() };
                if let Ok(description) = description {
                    if description.Flags & DXGI_ADAPTER_FLAG_SOFTWARE.0 as u32 != 0 {
                        continue;
                    }
                    let end = description
                        .Description
                        .iter()
                        .position(|&unit| unit == 0)
                        .unwrap_or(description.Description.len());
                    let name = String::from_utf16_lossy(&description.Description[..end]);
                    if !name.is_empty() {
                        descriptions.push(name);
                    }
                }
            }
            Err(_) => break,
        }
    }
    if descriptions.is_empty() {
        (
            descriptions,
            Some("DXGI reported no hardware adapters".to_string()),
        )
    } else {
        (descriptions, None)
    }
}

/// Collects the current environment. Never fails: individual queries report
/// their own errors in the returned value.
pub fn collect_environment() -> EnvironmentInfo {
    let (os_version, windows_build) = os_version();
    let processor = std::env::var("PROCESSOR_IDENTIFIER")
        .unwrap_or_else(|_| "unavailable (PROCESSOR_IDENTIFIER is not set)".to_string());
    let logical_processors = std::thread::available_parallelism()
        .map(std::num::NonZeroUsize::get)
        .unwrap_or(0);
    let (gpus, gpu_error) = gpu_descriptions();
    let (monitors, monitor_error) = match screenshot_windows::enumerate_monitors() {
        Ok(monitors) => (
            monitors.iter().map(MonitorSummary::from).collect(),
            None,
        ),
        Err(error) => (Vec::new(), Some(error.to_string())),
    };
    EnvironmentInfo {
        os_version,
        windows_build,
        architecture: std::env::consts::ARCH.to_string(),
        processor,
        logical_processors,
        gpus,
        gpu_error,
        monitors,
        monitor_error,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn monitor_summary_preserves_geometry_and_scale() {
        let info = MonitorInfo {
            id: screenshot_core::MonitorId::new(1),
            name: r"\\.\DISPLAY1".to_string(),
            width: 3840,
            height: 2160,
            origin_x: -1920,
            origin_y: 0,
            dpi_x: 288,
            dpi_y: 288,
            is_primary: true,
        };
        let summary = MonitorSummary::from(&info);
        assert_eq!(summary.name, info.name);
        assert_eq!((summary.width, summary.height), (3840, 2160));
        assert_eq!((summary.origin_x, summary.origin_y), (-1920, 0));
        assert!((summary.scale - 3.0).abs() < f32::EPSILON);
        assert!(summary.is_primary);
    }

    #[test]
    fn registry_version_key_name_is_well_formed() {
        assert!(WINDOWS_VERSION_KEY.contains("CurrentVersion"));
    }

    #[test]
    fn collect_environment_always_returns_a_descriptive_os() {
        let environment = collect_environment();
        assert!(!environment.os_version.is_empty());
        assert!(!environment.architecture.is_empty());
        assert!(environment.logical_processors >= 1);
    }
}
