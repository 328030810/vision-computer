param([string]$OutDir = "C:\Users\weiyi\Temp\rust-screenshot\results")
$ErrorActionPreference = "Continue"
New-Item -ItemType Directory -Force $OutDir | Out-Null
$log = Join-Path $OutDir "gdi_probe.log"
$out = New-Object System.Collections.Generic.List[string]

$out.Add("=== GDI probe ===")
$out.Add("time_utc: " + [DateTime]::UtcNow.ToString("o"))
$out.Add("pid: " + $PID)
$out.Add("session_id: " + (Get-Process -Id $PID).SessionId)
$out.Add("user: " + [Security.Principal.WindowsIdentity]::GetCurrent().Name)
$out.Add("integrity: " + ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class Winsta {
  [DllImport("user32.dll")] public static extern IntPtr GetProcessWindowStation();
  [DllImport("user32.dll")] public static extern IntPtr GetThreadDesktop(uint tid);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern bool GetUserObjectInformationW(IntPtr h, int idx, StringBuilder buf, int len, out int needed);
  [DllImport("user32.dll", SetLastError=true)] public static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
  [DllImport("user32.dll", SetLastError=true)] public static extern bool CloseDesktop(IntPtr h);
  public static string Name(IntPtr h) {
    if (h == IntPtr.Zero) return "(null)";
    var sb = new StringBuilder(256); int needed;
    if (GetUserObjectInformationW(h, 2, sb, 512, out needed)) return sb.ToString();
    return "(err " + Marshal.GetLastWin32Error() + ")";
  }
}
"@

$ws = [Winsta]::GetProcessWindowStation()
$dk = [Winsta]::GetThreadDesktop([Winsta]::GetCurrentThreadId())
$out.Add("window_station: " + [Winsta]::Name($ws))
$out.Add("desktop: " + [Winsta]::Name($dk))
$inp = [Winsta]::OpenInputDesktop(0, $false, 0x0100)  # DESKTOP_READOBJECTS
$out.Add("OpenInputDesktop: " + ($(if ($inp -ne [IntPtr]::Zero) { [Winsta]::Name($inp) } else { "FAILED err=" + [Runtime.InteropServices.Marshal]::GetLastWin32Error() })))
if ($inp -ne [IntPtr]::Zero) { [void][Winsta]::CloseDesktop($inp) }

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class Gdi {
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
  [DllImport("user32.dll", SetLastError=true)] public static extern IntPtr GetDC(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hwnd, IntPtr dc);
  [DllImport("gdi32.dll", SetLastError=true)] public static extern IntPtr CreateCompatibleDC(IntPtr dc);
  [DllImport("gdi32.dll", SetLastError=true)] public static extern IntPtr CreateCompatibleBitmap(IntPtr dc, int w, int h);
  [DllImport("gdi32.dll", SetLastError=true)] public static extern IntPtr SelectObject(IntPtr dc, IntPtr obj);
  [DllImport("gdi32.dll", SetLastError=true)] public static extern bool BitBlt(IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, uint rop);
  [DllImport("gdi32.dll", SetLastError=true)] public static extern int GetDIBits(IntPtr dc, IntPtr bmp, uint start, uint lines, byte[] bits, ref BITMAPINFO bi, uint usage);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr o);
  [DllImport("gdi32.dll")] public static extern bool DeleteDC(IntPtr dc);
  [StructLayout(LayoutKind.Sequential)] public struct BITMAPINFOHEADER { public uint biSize; public int biWidth; public int biHeight; public ushort biPlanes; public ushort biBitCount; public uint biCompression; public uint biSizeImage; public int biXPelsPerMeter; public int biYPelsPerMeter; public uint biClrUsed; public uint biClrImportant; }
  [StructLayout(LayoutKind.Sequential)] public struct BITMAPINFO { public BITMAPINFOHEADER bmiHeader; public uint bmiColors; }
}
"@

$w = [Gdi]::GetSystemMetrics(0); $h = [Gdi]::GetSystemMetrics(1)
$out.Add("screen_metrics: ${w}x${h}")
$src = [Gdi]::GetDC([IntPtr]::Zero)
$out.Add("GetDC(NULL): " + $src + " err=" + [Runtime.InteropServices.Marshal]::GetLastWin32Error())
if ($src -ne [IntPtr]::Zero) {
  $mem = [Gdi]::CreateCompatibleDC($src)
  $bmp = [Gdi]::CreateCompatibleBitmap($src, $w, $h)
  $old = [Gdi]::SelectObject($mem, $bmp)
  $ok = [Gdi]::BitBlt($mem, 0, 0, $w, $h, $src, 0, 0, 0x00CC0020)
  $err = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
  $out.Add("BitBlt: " + $ok + " GetLastError=" + $err)
  if ($ok) {
    $bi = New-Object Gdi+BITMAPINFO
    $bi.bmiHeader.biSize = [Runtime.InteropServices.Marshal]::SizeOf([type][Gdi+BITMAPINFOHEADER])
    $bi.bmiHeader.biWidth = $w; $bi.bmiHeader.biHeight = -$h; $bi.bmiHeader.biPlanes = 1; $bi.bmiHeader.biBitCount = 32; $bi.bmiHeader.biCompression = 0
    $stride = $w * 4; $buf = New-Object byte[] ($stride * $h)
    $lines = [Gdi]::GetDIBits($mem, $bmp, 0, $h, $buf, [ref]$bi, 0)
    $out.Add("GetDIBits lines: $lines err=" + [Runtime.InteropServices.Marshal]::GetLastWin32Error())
    $min = [byte]255; $max = [byte]0; $sum = [double]0; $n = 0
    for ($i = 0; $i -lt $buf.Length; $i += 4096) { $v = $buf[$i]; if ($v -lt $min) { $min = $v }; if ($v -gt $max) { $max = $v }; $sum += $v; $n++ }
    $out.Add("pixel_sample: stride=$stride bytes=$($buf.Length) min=$min max=$max avg=" + [math]::Round($sum/$n,2))
    # write BMP (bottom-up 32bpp, height positive)
    $bf = New-Object byte[] 54
    $bf[0] = 0x42; $bf[1] = 0x4D
    [BitConverter]::GetBytes([int](54 + $buf.Length)).CopyTo($bf, 2)
    [BitConverter]::GetBytes([int]54).CopyTo($bf, 10)
    [BitConverter]::GetBytes([int]40).CopyTo($bf, 14)
    [BitConverter]::GetBytes([int]$w).CopyTo($bf, 18)
    [BitConverter]::GetBytes([int]$h).CopyTo($bf, 22)
    [BitConverter]::GetBytes([int16]1).CopyTo($bf, 26)
    [BitConverter]::GetBytes([int16]32).CopyTo($bf, 28)
    [BitConverter]::GetBytes([int]($buf.Length)).CopyTo($bf, 34)
    $bmpPath = Join-Path $OutDir "gdi_capture.bmp"
    [IO.File]::WriteAllBytes($bmpPath, ($bf + $buf))
    $out.Add("saved: $bmpPath ($((Get-Item $bmpPath).Length) bytes)")
  }
  [void][Gdi]::SelectObject($mem, $old); [void][Gdi]::DeleteObject($bmp); [void][Gdi]::DeleteDC($mem); [void][Gdi]::ReleaseDC([IntPtr]::Zero, $src)
}

$out.Add("=== done ===")
$out | Set-Content -Path $log -Encoding UTF8
$out | ForEach-Object { Write-Host $_ }
