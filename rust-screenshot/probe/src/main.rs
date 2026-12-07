// Phase 0 screenshot backend probe: GDI BitBlt, DXGI Desktop Duplication, WGC.
// Minimal single-file test program. Run one backend per process:
//   probe.exe gdi  --out <dir>
//   probe.exe dxgi --out <dir>
//   probe.exe wgc  --out <dir>
//   probe.exe ctx  --out <dir>
use std::fmt::Display;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use windows::core::{factory, Interface, Result as WinResult};
use windows::Foundation::TypedEventHandler;
use windows::Graphics::Capture::{Direct3D11CaptureFrame, Direct3D11CaptureFramePool, GraphicsCaptureItem};
use windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
use windows::Graphics::DirectX::DirectXPixelFormat;
use windows::Win32::Foundation::{GetLastError, HANDLE, HMODULE, POINT};
use windows::Win32::Graphics::Direct3D::{
    D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL_10_0, D3D_FEATURE_LEVEL_10_1,
    D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_11_1,
};
use windows::Win32::Graphics::Direct3D11::{
    D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D, D3D11_CPU_ACCESS_READ,
    D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE, D3D11_SDK_VERSION,
    D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
};
use windows::Win32::Graphics::Dxgi::Common::{DXGI_FORMAT, DXGI_SAMPLE_DESC};
use windows::Win32::Graphics::Dxgi::{
    CreateDXGIFactory1, IDXGIAdapter, IDXGIAdapter1, IDXGIDevice, IDXGIFactory1, IDXGIOutput, IDXGIOutput1,
    IDXGIResource, DXGI_OUTDUPL_FRAME_INFO,
};
use windows::Win32::Graphics::Gdi::{
    BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC, GetDIBits, MonitorFromPoint,
    ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, CAPTUREBLT, DIB_RGB_COLORS, HBITMAP, HGDIOBJ,
    MONITOR_DEFAULTTOPRIMARY, ROP_CODE, SRCCOPY,
};
use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};
use windows::Win32::System::RemoteDesktop::ProcessIdToSessionId;
use windows::Win32::System::StationsAndDesktops::{
    CloseDesktop, GetProcessWindowStation, GetThreadDesktop, GetUserObjectInformationW, OpenInputDesktop, UOI_NAME,
    DESKTOP_CONTROL_FLAGS, DESKTOP_READOBJECTS,
};
use windows::Win32::System::Threading::{GetCurrentProcessId, GetCurrentThreadId};
use windows::Win32::System::WinRT::Direct3D11::{CreateDirect3D11DeviceFromDXGIDevice, IDirect3DDxgiInterfaceAccess};
use windows::Win32::System::WinRT::Graphics::Capture::IGraphicsCaptureItemInterop;
use windows::Win32::UI::HiDpi::{SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN};

// ---------------------------------------------------------------- reporting

struct Report {
    file: File,
    out_dir: PathBuf,
    name: String,
    has_error: bool,
}

impl Report {
    fn new(out_dir: PathBuf, name: &str) -> Self {
        fs::create_dir_all(&out_dir).ok();
        let path = out_dir.join(format!("{name}.log"));
        let file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&path)
            .expect("open report log");
        Self {
            file,
            out_dir,
            name: name.to_string(),
            has_error: false,
        }
    }
    fn kv(&mut self, key: &str, value: impl Display) {
        let line = format!("{key}: {value}");
        println!("{line}");
        let _ = writeln!(self.file, "{line}");
        let _ = self.file.flush();
    }
    fn error(&mut self, key: &str, e: &windows::core::Error) {
        self.has_error = true;
        let hr = e.code().0 as u32;
        let win32 = if hr & 0xFFFF_0000 == 0x8007_0000 {
            format!("{}", hr & 0xFFFF)
        } else {
            "-".to_string()
        };
        self.kv(
            key,
            format!("HRESULT=0x{hr:08X} win32_code={win32} message={e}"),
        );
    }
    fn finish(&mut self) {
        let verdict = if self.has_error { "FAIL" } else { "PASS" };
        let line = format!("RESULT: {verdict}");
        println!("{line}");
        let _ = writeln!(self.file, "{line}");
        let _ = self.file.flush();
        println!("report: {}", self.out_dir.join(format!("{}.log", self.name)).display());
    }
}

fn report_resources(r: &mut Report) {
    use windows::Win32::Foundation::FILETIME;
    use windows::Win32::System::ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
    use windows::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes};
    unsafe {
        let h = GetCurrentProcess();
        let mut pmc = PROCESS_MEMORY_COUNTERS::default();
        if GetProcessMemoryInfo(h, &mut pmc, std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32).is_ok() {
            r.kv("working_set_mb", format!("{:.1}", pmc.WorkingSetSize as f64 / 1_048_576.0));
            r.kv("peak_working_set_mb", format!("{:.1}", pmc.PeakWorkingSetSize as f64 / 1_048_576.0));
        }
        let (mut c, mut e, mut k, mut u) = (
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
        );
        if GetProcessTimes(h, &mut c, &mut e, &mut k, &mut u).is_ok() {
            let ft = |f: FILETIME| ((f.dwHighDateTime as u64) << 32) | f.dwLowDateTime as u64;
            r.kv("cpu_user_ms", format!("{:.1}", ft(u) as f64 / 10_000.0));
            r.kv("cpu_kernel_ms", format!("{:.1}", ft(k) as f64 / 10_000.0));
        }
    }
}

fn is_hr_timeout(e: &windows::core::Error) -> bool {
    e.code().0 as u32 == 0x887A0027 // DXGI_ERROR_WAIT_TIMEOUT
}

// ---------------------------------------------------------------- helpers

struct PixelStats {
    min: u8,
    max: u8,
    mean: f64,
    nonzero: f64,
    distinct: usize,
    fnv: u64,
}

fn pixel_stats(data: &[u8], stride: usize, height: usize) -> PixelStats {
    let mut min = 255u8;
    let mut max = 0u8;
    let mut sum = 0u64;
    let mut nonzero = 0u64;
    let mut distinct = [false; 256];
    let mut fnv: u64 = 0xcbf29ce484222325;
    let mut total = 0u64;
    for y in 0..height {
        let row = &data[y * stride..y * stride + stride];
        for &b in row {
            if b < min { min = b; }
            if b > max { max = b; }
            sum += b as u64;
            if b != 0 { nonzero += 1; }
            distinct[b as usize] = true;
            fnv ^= b as u64;
            fnv = fnv.wrapping_mul(0x100000001b3);
            total += 1;
        }
    }
    PixelStats {
        min,
        max,
        mean: if total > 0 { sum as f64 / total as f64 } else { 0.0 },
        nonzero: if total > 0 { nonzero as f64 * 100.0 / total as f64 } else { 0.0 },
        distinct: distinct.iter().filter(|v| **v).count(),
        fnv,
    }
}

fn save_bmp(path: &PathBuf, width: u32, height: u32, topdown: &[u8], stride: usize) -> std::io::Result<()> {
    let row_bytes = (width * 4) as usize;
    let file_size = 54 + row_bytes * height as usize;
    let mut out = Vec::with_capacity(file_size);
    out.extend_from_slice(b"BM");
    out.extend_from_slice(&(file_size as u32).to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&54u32.to_le_bytes());
    out.extend_from_slice(&40u32.to_le_bytes());
    out.extend_from_slice(&(width as i32).to_le_bytes());
    out.extend_from_slice(&(height as i32).to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // planes
    out.extend_from_slice(&32u16.to_le_bytes()); // bpp
    out.extend_from_slice(&0u32.to_le_bytes()); // BI_RGB
    out.extend_from_slice(&((row_bytes * height as usize) as u32).to_le_bytes());
    out.extend_from_slice(&2835i32.to_le_bytes());
    out.extend_from_slice(&2835i32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes());
    for y in (0..height as usize).rev() {
        out.extend_from_slice(&topdown[y * stride..y * stride + row_bytes]);
    }
    fs::write(path, out)
}

fn save_capture(
    r: &mut Report,
    width: u32,
    height: u32,
    stride: usize,
    topdown: &[u8],
    tag: &str,
) {
    let st = pixel_stats(topdown, stride, height as usize);
    r.kv("capture_width", width);
    r.kv("capture_height", height);
    r.kv("capture_stride", stride);
    r.kv("pixel_format", "BGRA8 (B8G8R8A8_UNORM)");
    r.kv(
        "pixel_stats",
        format!(
            "min={} max={} mean={:.2} nonzero={:.2}% distinct_bytes={} fnv64=0x{:016X}",
            st.min, st.max, st.mean, st.nonzero, st.distinct, st.fnv
        ),
    );
    if st.distinct <= 2 && st.max == st.min {
        r.kv("blank_frame_suspected", "YES (single solid byte value)");
    } else {
        r.kv("blank_frame_suspected", "no");
    }
    let bmp = r.out_dir.join(format!("{}_{}x{}.bmp", tag, width, height));
    match save_bmp(&bmp, width, height, topdown, stride) {
        Ok(()) => r.kv("saved_bmp", format!("{} ({} bytes)", bmp.display(), fs::metadata(&bmp).map(|m| m.len()).unwrap_or(0))),
        Err(e) => r.kv("saved_bmp", format!("ERROR {e}")),
    }
    let raw = r.out_dir.join(format!("{}_{}x{}.bgra", tag, width, height));
    match fs::write(&raw, &topdown[..stride * height as usize]) {
        Ok(()) => r.kv("saved_raw", format!("{} ({} bytes)", raw.display(), fs::metadata(&raw).map(|m| m.len()).unwrap_or(0))),
        Err(e) => r.kv("saved_raw", format!("ERROR {e}")),
    }
}

fn create_device_on(adapter: Option<&IDXGIAdapter>) -> WinResult<(ID3D11Device, ID3D11DeviceContext)> {
    let mut device: Option<ID3D11Device> = None;
    let mut context: Option<ID3D11DeviceContext> = None;
    let driver = if adapter.is_some() { D3D_DRIVER_TYPE_UNKNOWN } else { D3D_DRIVER_TYPE_HARDWARE };
    unsafe {
        D3D11CreateDevice(
            adapter,
            driver,
            HMODULE::default(),
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            Some(&[
                D3D_FEATURE_LEVEL_11_1,
                D3D_FEATURE_LEVEL_11_0,
                D3D_FEATURE_LEVEL_10_1,
                D3D_FEATURE_LEVEL_10_0,
            ]),
            D3D11_SDK_VERSION,
            Some(&mut device),
            None,
            Some(&mut context),
        )?;
    }
    Ok((device.unwrap(), context.unwrap()))
}

fn texture_to_bgra(
    device: &ID3D11Device,
    context: &ID3D11DeviceContext,
    texture: &ID3D11Texture2D,
) -> WinResult<(Vec<u8>, u32, u32, u32, DXGI_FORMAT)> {
    unsafe {
        let mut desc = D3D11_TEXTURE2D_DESC::default();
        texture.GetDesc(&mut desc);
        let staging_desc = D3D11_TEXTURE2D_DESC {
            Width: desc.Width,
            Height: desc.Height,
            MipLevels: 1,
            ArraySize: 1,
            Format: desc.Format,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_STAGING,
            BindFlags: 0,
            CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
            MiscFlags: 0,
        };
        let mut staging: Option<ID3D11Texture2D> = None;
        device.CreateTexture2D(&staging_desc, None, Some(&mut staging))?;
        let staging = staging.unwrap();
        context.CopyResource(&staging, texture);
        let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
        context.Map(&staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))?;
        let row_bytes = (desc.Width * 4) as usize;
        let mut out = vec![0u8; row_bytes * desc.Height as usize];
        let src = mapped.pData as *const u8;
        for y in 0..desc.Height as usize {
            std::ptr::copy_nonoverlapping(
                src.add(y * mapped.RowPitch as usize),
                out.as_mut_ptr().add(y * row_bytes),
                row_bytes,
            );
        }
        context.Unmap(&staging, 0);
        Ok((out, desc.Width, desc.Height, mapped.RowPitch, desc.Format))
    }
}

// ---------------------------------------------------------------- context

unsafe fn run_ctx(r: &mut Report) {
    let mut session_id = 0u32;
    match ProcessIdToSessionId(GetCurrentProcessId(), &mut session_id) {
        Ok(()) => r.kv("session_id", session_id),
        Err(e) => r.error("session_id", &e),
    }
    r.kv("pid", GetCurrentProcessId());
    r.kv("sessionname_env", std::env::var("SESSIONNAME").unwrap_or_default());

    let mut buf = [0u16; 256];
    let mut needed = 0u32;
    match GetProcessWindowStation() {
        Ok(ws) => {
            let ok = GetUserObjectInformationW(
                HANDLE(ws.0),
                UOI_NAME,
                Some(buf.as_mut_ptr() as *mut _),
                512,
                Some(&mut needed),
            );
            let name = if ok.is_ok() {
                let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
                String::from_utf16_lossy(&buf[..len])
            } else {
                format!("<error {}>", GetLastError().0)
            };
            r.kv("window_station", name);
        }
        Err(e) => r.error("window_station", &e),
    }
    match GetThreadDesktop(GetCurrentThreadId()) {
        Ok(dk) => {
            let mut needed2 = 0u32;
            let ok = GetUserObjectInformationW(
                HANDLE(dk.0),
                UOI_NAME,
                Some(buf.as_mut_ptr() as *mut _),
                512,
                Some(&mut needed2),
            );
            let name = if ok.is_ok() {
                let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
                String::from_utf16_lossy(&buf[..len])
            } else {
                format!("<error {}>", GetLastError().0)
            };
            r.kv("desktop", name);
        }
        Err(e) => r.error("desktop", &e),
    }
    match OpenInputDesktop(DESKTOP_CONTROL_FLAGS(0), false, DESKTOP_READOBJECTS) {
        Ok(h) => {
            let mut needed3 = 0u32;
            let ok = GetUserObjectInformationW(
                HANDLE(h.0),
                UOI_NAME,
                Some(buf.as_mut_ptr() as *mut _),
                512,
                Some(&mut needed3),
            );
            let name = if ok.is_ok() {
                let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
                String::from_utf16_lossy(&buf[..len])
            } else {
                format!("<error {}>", GetLastError().0)
            };
            r.kv("open_input_desktop", format!("OK name={name}"));
            let _ = CloseDesktop(h);
        }
        Err(e) => r.error("open_input_desktop", &e),
    }
    r.kv(
        "screen_metrics",
        format!("{}x{}", GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)),
    );
}

// ---------------------------------------------------------------- token

unsafe fn run_token(r: &mut Report) {
    let mut session_id = 0u32;
    let _ = ProcessIdToSessionId(GetCurrentProcessId(), &mut session_id);
    r.kv("session_id", session_id);
    r.kv("pid", GetCurrentProcessId());
    match std::process::Command::new("whoami").output() {
        Ok(o) => r.kv("whoami", String::from_utf8_lossy(&o.stdout).trim()),
        Err(e) => r.kv("whoami_error", e),
    }
    match std::process::Command::new("whoami").arg("/groups").output() {
        Ok(o) => {
            let text = String::from_utf8_lossy(&o.stdout).to_string();
            let _ = fs::write(r.out_dir.join("whoami_groups.txt"), &o.stdout);
            let interesting = [
                "S-1-5-2", "S-1-5-3", "S-1-5-4", "S-1-5-6", "S-1-5-18",
                "S-1-2-1", "S-1-5-64-10", "S-1-5-64-36", "S-1-5-64-14",
                "S-1-16-8192", "S-1-16-12288", "S-1-16-16384", "S-1-16-4096",
            ];
            for line in text.lines() {
                if let Some(sid) = line.split_whitespace().find(|t| t.starts_with("S-1-")) {
                    if interesting.contains(&sid) {
                        r.kv("group_sid", format!("{sid} :: {}", line.trim()));
                    }
                }
            }
        }
        Err(e) => r.kv("whoami_groups_error", e),
    }
}

// ---------------------------------------------------------------- GDI

unsafe fn run_gdi(r: &mut Report) {
    let w = GetSystemMetrics(SM_CXSCREEN);
    let h = GetSystemMetrics(SM_CYSCREEN);
    r.kv("screen_metrics", format!("{w}x{h}"));
    if w <= 0 || h <= 0 {
        r.kv("gdi_error", "invalid screen metrics");
        return;
    }
    let screen = GetDC(None);
    if screen.0.is_null() {
        r.kv("GetDC(NULL)", format!("NULL GetLastError={}", GetLastError().0));
        r.has_error = true;
        return;
    }
    r.kv("GetDC(NULL)", format!("OK hdc=0x{:X}", screen.0 as usize));
    let mem = CreateCompatibleDC(Some(screen));
    if mem.0.is_null() {
        r.kv("CreateCompatibleDC", format!("NULL GetLastError={}", GetLastError().0));
        r.has_error = true;
        let _ = ReleaseDC(None, screen);
        return;
    }
    let bmp: HBITMAP = CreateCompatibleBitmap(screen, w, h);
    if bmp.0.is_null() {
        r.kv("CreateCompatibleBitmap", format!("NULL GetLastError={}", GetLastError().0));
        r.has_error = true;
        let _ = DeleteDC(mem);
        let _ = ReleaseDC(None, screen);
        return;
    }
    r.kv("CreateCompatibleBitmap", format!("OK hbitmap=0x{:X}", bmp.0 as usize));
    let old = SelectObject(mem, HGDIOBJ(bmp.0));

    let t0 = Instant::now();
    let rop = ROP_CODE(SRCCOPY.0 | CAPTUREBLT.0);
    let blt = BitBlt(mem, 0, 0, w, h, Some(screen), 0, 0, rop);
    let blt_ms = t0.elapsed().as_secs_f64() * 1000.0;
    r.kv("BitBlt_ms", format!("{blt_ms:.3}"));
    match blt {
        Ok(()) => {
            r.kv("BitBlt", "OK (returned TRUE)");
            let mut bi = BITMAPINFO::default();
            bi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
            bi.bmiHeader.biWidth = w;
            bi.bmiHeader.biHeight = -h; // top-down
            bi.bmiHeader.biPlanes = 1;
            bi.bmiHeader.biBitCount = 32;
            bi.bmiHeader.biCompression = 0; // BI_RGB
            let stride = (w * 4) as usize;
            let mut pixels = vec![0u8; stride * h as usize];
            let lines = GetDIBits(
                mem,
                bmp,
                0,
                h as u32,
                Some(pixels.as_mut_ptr() as *mut _),
                &mut bi,
                DIB_RGB_COLORS,
            );
            r.kv("GetDIBits_lines", lines);
            if lines == h {
                save_capture(r, w as u32, h as u32, stride, &pixels, "gdi");
            } else {
                r.kv("GetDIBits", format!("FAILED lines={lines} GetLastError={}", GetLastError().0));
                r.has_error = true;
            }
        }
        Err(e) => {
            r.error("BitBlt", &e);
        }
    }

    let _ = SelectObject(mem, old);
    let _ = DeleteObject(HGDIOBJ(bmp.0));
    let _ = DeleteDC(mem);
    let _ = ReleaseDC(None, screen);
}

// ---------------------------------------------------------------- DXGI

unsafe fn run_dxgi(r: &mut Report) {
    let factory: IDXGIFactory1 = match CreateDXGIFactory1() {
        Ok(f) => f,
        Err(e) => {
            r.error("CreateDXGIFactory1", &e);
            return;
        }
    };
    r.kv("CreateDXGIFactory1", "OK");
    let sw = GetSystemMetrics(SM_CXSCREEN);
    let sh = GetSystemMetrics(SM_CYSCREEN);
    r.kv("screen_metrics", format!("{sw}x{sh}"));

    let mut target: Option<(IDXGIAdapter, IDXGIOutput, String)> = None;
    let mut logged = 0u32;
    'outer: for ai in 0..8u32 {
        let adapter1: IDXGIAdapter1 = match factory.EnumAdapters1(ai) {
            Ok(a) => a,
            Err(_) => break,
        };
        let adapter: IDXGIAdapter = match adapter1.cast() {
            Ok(a) => a,
            Err(e) => {
                r.error(&format!("adapter{ai}.cast"), &e);
                continue;
            }
        };
        for oi in 0..8u32 {
            let output: IDXGIOutput = match adapter.EnumOutputs(oi) {
                Ok(o) => o,
                Err(_) => break,
            };
            match output.GetDesc() {
                Ok(desc) => {
                    let rc = desc.DesktopCoordinates;
                    let desc_str = format!(
                        "adapter={ai} output={oi} name={} rect=({},{},{},{}) attached={} rot={:?}",
                        String::from_utf16_lossy(
                            &desc.DeviceName[..desc.DeviceName.iter().position(|&c| c == 0).unwrap_or(desc.DeviceName.len())]
                        ),
                        rc.left, rc.top, rc.right, rc.bottom,
                        desc.AttachedToDesktop.as_bool(),
                        desc.Rotation,
                    );
                    if logged < 10 {
                        r.kv("dxgi_output", &desc_str);
                        logged += 1;
                    }
                    if desc.AttachedToDesktop.as_bool()
                        && rc.left == 0 && rc.top == 0 && (rc.right - rc.left) == sw && (rc.bottom - rc.top) == sh
                    {
                        target = Some((adapter.clone(), output, desc_str));
                        break 'outer;
                    }
                    if target.is_none() && desc.AttachedToDesktop.as_bool() {
                        target = Some((adapter.clone(), output, desc_str));
                    }
                }
                Err(e) => r.error("IDXGIOutput::GetDesc", &e),
            }
        }
    }
    let Some((adapter, output, desc_str)) = target else {
        r.kv("dxgi_error", "no attached DXGI output found");
        r.has_error = true;
        return;
    };
    r.kv("dxgi_target", &desc_str);

    let (device, context) = match create_device_on(Some(&adapter)) {
        Ok(v) => {
            r.kv("D3D11CreateDevice(adapter)", "OK");
            v
        }
        Err(e) => {
            r.error("D3D11CreateDevice(adapter)", &e);
            return;
        }
    };

    let output1: IDXGIOutput1 = match output.cast() {
        Ok(o) => o,
        Err(e) => {
            r.error("QueryInterface(IDXGIOutput1)", &e);
            return;
        }
    };

    let t_dup = Instant::now();
    let dup = match output1.DuplicateOutput(&device) {
        Ok(d) => {
            r.kv(
                "DuplicateOutput",
                format!("OK ({:.3} ms)", t_dup.elapsed().as_secs_f64() * 1000.0),
            );
            d
        }
        Err(e) => {
            r.error("DuplicateOutput", &e);
            return;
        }
    };

    let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
    let mut resource: Option<IDXGIResource> = None;
    let t0 = Instant::now();
    match dup.AcquireNextFrame(2000, &mut frame_info, &mut resource) {
        Ok(()) => {
            let acquire_ms = t0.elapsed().as_secs_f64() * 1000.0;
            r.kv("AcquireNextFrame", format!("OK ({acquire_ms:.3} ms)"));
            r.kv("accumulated_frames", frame_info.AccumulatedFrames);
            r.kv("protected_content_masked", frame_info.ProtectedContentMaskedOut.as_bool());
            let Some(res) = resource else {
                r.kv("IDXGIResource", "NULL");
                r.has_error = true;
                let _ = dup.ReleaseFrame();
                return;
            };
            match res.cast::<ID3D11Texture2D>() {
                Ok(tex) => match texture_to_bgra(&device, &context, &tex) {
                    Ok((pixels, w, h, pitch, fmt)) => {
                        r.kv("total_capture_ms", format!("{:.3}", t0.elapsed().as_secs_f64() * 1000.0));
                        r.kv("dxgi_texture_desc", format!("{w}x{h} rowpitch={pitch} format={fmt:?}"));
                        save_capture(r, w, h, (w * 4) as usize, &pixels, "dxgi");
                    }
                    Err(e) => r.error("texture_to_bgra", &e),
                },
                Err(e) => r.error("QueryInterface(ID3D11Texture2D)", &e),
            }
            let _ = dup.ReleaseFrame();

            // Inspect subsequent frames: some drivers return a black first frame.
            let mut extra = 0u32;
            let mut saved_late = false;
            let mut acq: Vec<f64> = Vec::new();
            for i in 0..20u32 {
                let mut fi = DXGI_OUTDUPL_FRAME_INFO::default();
                let mut res2: Option<IDXGIResource> = None;
                let t = Instant::now();
                match dup.AcquireNextFrame(500, &mut fi, &mut res2) {
                    Ok(()) => {
                        extra += 1;
                        let acquired_ms = t.elapsed().as_secs_f64() * 1000.0;
                        acq.push(acquired_ms);
                        if let Some(res2) = res2 {
                            if let Ok(tex2) = res2.cast::<ID3D11Texture2D>() {
                                match texture_to_bgra(&device, &context, &tex2) {
                                    Ok((px, w2, h2, pitch2, fmt2)) => {
                                        let st2 = pixel_stats(&px, (w2 * 4) as usize, h2 as usize);
                                        r.kv(
                                            &format!("dxgi_frame_{i}"),
                                            format!(
                                                "acquire_ms={acquired_ms:.3} accumulated={} {}x{} pitch={pitch2} fmt={fmt2:?} min={} max={} mean={:.2} distinct={} fnv=0x{:016X}",
                                                fi.AccumulatedFrames, w2, h2, st2.min, st2.max, st2.mean, st2.distinct, st2.fnv
                                            ),
                                        );
                                        if !saved_late && st2.distinct > 2 && st2.max > 0 {
                                            save_capture(r, w2, h2, (w2 * 4) as usize, &px, "dxgi_late");
                                            saved_late = true;
                                        }
                                    }
                                    Err(e) => r.error(&format!("dxgi_frame_{i}.to_bgra"), &e),
                                }
                            }
                        }
                        let _ = dup.ReleaseFrame();
                    }
                    Err(e) => {
                        if is_hr_timeout(&e) {
                            r.kv("extra_frames", format!("{extra} additional frame(s), then DXGI_ERROR_WAIT_TIMEOUT"));
                        } else {
                            r.error("AcquireNextFrame(extra)", &e);
                        }
                        break;
                    }
                }
            }
            if extra == 20 {
                r.kv("extra_frames", "20 additional frames (continuous updates)");
            }
            if !acq.is_empty() {
                let min = acq.iter().cloned().fold(f64::MAX, f64::min);
                let max = acq.iter().cloned().fold(0.0, f64::max);
                let avg = acq.iter().sum::<f64>() / acq.len() as f64;
                let mut sorted = acq.clone();
                sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
                let p95 = sorted[((sorted.len() as f64 * 0.95) as usize).min(sorted.len() - 1)];
                r.kv(
                    "dxgi_continuous",
                    format!(
                        "frames={} acquire_ms min={min:.3} avg={avg:.3} p95={p95:.3} max={max:.3}",
                        acq.len()
                    ),
                );
            }
        }
        Err(e) => {
            if is_hr_timeout(&e) {
                r.kv("AcquireNextFrame", "TIMEOUT (DXGI_ERROR_WAIT_TIMEOUT)");
            } else {
                r.error("AcquireNextFrame", &e);
            }
        }
    }
}

// ---------------------------------------------------------------- WGC

unsafe fn run_wgc(r: &mut Report) {
    r.kv("wgc_monitor", format!("{}x{}", GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)));

    let hmon = MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY);
    if hmon.0.is_null() {
        r.kv("MonitorFromPoint", format!("NULL GetLastError={}", GetLastError().0));
        r.has_error = true;
        return;
    }
    let interop: IGraphicsCaptureItemInterop =
        match factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>() {
            Ok(f) => f,
            Err(e) => {
                r.error("factory(GraphicsCaptureItem interop)", &e);
                return;
            }
        };
    let item: GraphicsCaptureItem = match interop.CreateForMonitor(hmon) {
        Ok(i) => i,
        Err(e) => {
            r.error("IGraphicsCaptureItemInterop::CreateForMonitor", &e);
            return;
        }
    };
    let size = match item.Size() {
        Ok(s) => s,
        Err(e) => {
            r.error("GraphicsCaptureItem::Size", &e);
            return;
        }
    };
    r.kv("capture_item_size", format!("{}x{}", size.Width, size.Height));

    let (device, context) = match create_device_on(None) {
        Ok(v) => {
            r.kv("D3D11CreateDevice", "OK");
            v
        }
        Err(e) => {
            r.error("D3D11CreateDevice", &e);
            return;
        }
    };
    let dxgi_device: IDXGIDevice = match device.cast() {
        Ok(d) => d,
        Err(e) => {
            r.error("cast(IDXGIDevice)", &e);
            return;
        }
    };
    let rt_device: IDirect3DDevice = match CreateDirect3D11DeviceFromDXGIDevice(&dxgi_device)
        .and_then(|i| i.cast())
    {
        Ok(d) => d,
        Err(e) => {
            r.error("CreateDirect3D11DeviceFromDXGIDevice", &e);
            return;
        }
    };
    r.kv("IDirect3DDevice", "OK");

    let t_create = Instant::now();
    let pool = match Direct3D11CaptureFramePool::CreateFreeThreaded(
        &rt_device,
        DirectXPixelFormat::B8G8R8A8UIntNormalized,
        2,
        size,
    ) {
        Ok(p) => {
            r.kv("CreateFreeThreaded", format!("OK ({:.3} ms)", t_create.elapsed().as_secs_f64() * 1000.0));
            p
        }
        Err(e) => {
            r.error("CreateFreeThreaded", &e);
            return;
        }
    };
    let session = match pool.CreateCaptureSession(&item) {
        Ok(s) => {
            r.kv("CreateCaptureSession", "OK");
            s
        }
        Err(e) => {
            r.error("CreateCaptureSession", &e);
            return;
        }
    };

    let (tx, rx) = std::sync::mpsc::channel::<Direct3D11CaptureFrame>();
    let pool_cb = pool.clone();
    match pool.FrameArrived(&TypedEventHandler::<Direct3D11CaptureFramePool, windows::core::IInspectable>::new(
        move |_sender, _args| {
            if let Ok(frame) = pool_cb.TryGetNextFrame() {
                let _ = tx.send(frame);
            }
            Ok(())
        },
    )) {
        Ok(_token) => r.kv("FrameArrived", "handler registered"),
        Err(e) => {
            r.error("FrameArrived", &e);
            return;
        }
    }

    let t_start = Instant::now();
    match session.StartCapture() {
        Ok(()) => r.kv("StartCapture", "OK"),
        Err(e) => {
            r.error("StartCapture", &e);
            return;
        }
    }

    let frame = match rx.recv_timeout(Duration::from_secs(5)) {
        Ok(f) => {
            r.kv(
                "first_frame_latency_ms",
                format!("{:.3}", t_start.elapsed().as_secs_f64() * 1000.0),
            );
            f
        }
        Err(e) => {
            r.kv("first_frame", format!("TIMEOUT after 5s: {e}"));
            r.has_error = true;
            return;
        }
    };

    match frame.Surface() {
        Ok(surface) => match surface.cast::<IDirect3DDxgiInterfaceAccess>() {
            Ok(access) => match access.GetInterface::<ID3D11Texture2D>() {
                Ok(tex) => match texture_to_bgra(&device, &context, &tex) {
                    Ok((pixels, w, h, pitch, fmt)) => {
                        r.kv("total_capture_ms", format!("{:.3}", t_start.elapsed().as_secs_f64() * 1000.0));
                        r.kv("wgc_texture_desc", format!("{w}x{h} rowpitch={pitch} format={fmt:?}"));
                        save_capture(r, w, h, (w * 4) as usize, &pixels, "wgc");
                    }
                    Err(e) => r.error("texture_to_bgra", &e),
                },
                Err(e) => r.error("GetInterface(ID3D11Texture2D)", &e),
            },
            Err(e) => r.error("cast(IDirect3DDxgiInterfaceAccess)", &e),
        },
        Err(e) => r.error("Surface", &e),
    }
    let _ = frame.Close();

    let mut extra = 0u32;
    for _ in 0..4 {
        match rx.recv_timeout(Duration::from_millis(250)) {
            Ok(f) => {
                extra += 1;
                let _ = f.Close();
            }
            Err(_) => break,
        }
    }
    r.kv("extra_frames", format!("{extra} additional frame(s) within 1s"));
}

// ---------------------------------------------------------------- main

fn main() {
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }
    let args: Vec<String> = std::env::args().collect();
    let cmd = args.get(1).cloned().unwrap_or_else(|| "ctx".to_string());
    let mut out_dir = PathBuf::from(".");
    let mut i = 2;
    while i < args.len() {
        if args[i] == "--out" && i + 1 < args.len() {
            out_dir = PathBuf::from(&args[i + 1]);
            i += 2;
        } else {
            i += 1;
        }
    }
    if out_dir == PathBuf::from(".") {
        out_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|p| p.to_path_buf()))
            .unwrap_or_else(|| PathBuf::from("."))
            .join("out");
    }
    let mut report = Report::new(out_dir, &cmd);
    report.kv("probe", format!("Phase 0 backend probe, command={cmd}"));
    report.kv("exe", std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_default());
    unsafe {
        match cmd.as_str() {
            "ctx" => run_ctx(&mut report),
            "token" => run_token(&mut report),
            "gdi" => run_gdi(&mut report),
            "dxgi" => run_dxgi(&mut report),
            "wgc" => run_wgc(&mut report),
            other => report.kv("error", format!("unknown command '{other}' (use ctx|gdi|dxgi|wgc)")),
        }
    }
    report_resources(&mut report);
    report.finish();
}
