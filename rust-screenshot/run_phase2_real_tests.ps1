# Phase 2 Python 3.12 integration test runner.
# Launched by the per-user scheduled task "ScreenshotPhase2PythonTests" with
# LogonType=Interactive so the process holds the console user's interactive
# logon token. Under a Session-0 network token WGC/DXGI/GDI return
# E_ACCESSDENIED and the process DPI context cannot be upgraded to
# Per-Monitor-V2.
#
# Runs:
#   1. import/API tests (no capture backend)
#   2. the two Phase 2 done-when python one-liners
#   3. real desktop/window/action/GIL-release tests
#
# Every stdout/stderr stream and exit code is recorded under results\phase2.

$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase2"
$py = "C:\Users\weiyi\AppData\Local\Programs\Python\Python312\python.exe"
$windowTitle = "Phase2 Window Target"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Get-ChildItem -Path $results -File -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -match '\.(log|txt|tmp)$' -and
        $_.Name -notlike 'cargo_*' -and
        $_.Name -ne 'dpi_probe.txt' -and
        $_.Name -ne 'dpi_probe.ps1'
    } |
    Remove-Item -Force -ErrorAction SilentlyContinue

$env:Path = "C:\Users\weiyi\AppData\Local\Programs\Python\Python312;$env:USERPROFILE\.cargo\bin;$env:Path"
$env:VC_PHASE2_WINDOW_TITLE = $windowTitle
Set-Location $root
$utf8 = New-Object System.Text.UTF8Encoding($false)
$summary = New-Object System.Collections.Generic.List[string]
$failures = 0

function Save-Result {
    param([string]$Name, [int]$Code, [string]$Stdout, [string]$Stderr)
    $output = if ([string]::IsNullOrEmpty($Stderr)) { $Stdout } else { $Stdout + $Stderr }
    [System.IO.File]::WriteAllText((Join-Path $results "$Name.log"), $output, $utf8)
    $line = "$Name exit=$Code"
    $script:summary.Add($line)
    Write-Host $line
}

# Runs python.exe with raw stdout/stderr redirection. Start-Process -PassThru
# does not reliably expose ExitCode when both streams are redirected (it was
# observed to return $null, which coerced to a false success), so use
# System.Diagnostics.Process directly and read both streams asynchronously.
function Invoke-Native {
    param([string]$Name, [string[]]$Arguments)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $py
    $psi.Arguments = ($Arguments | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
    $psi.WorkingDirectory = $root
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::Start($psi)
    $stdoutTask = $process.StandardOutput.ReadToEndAsync()
    $stderrTask = $process.StandardError.ReadToEndAsync()
    $finished = $process.WaitForExit(180000)
    if (-not $finished) { try { $process.Kill() } catch {}; $code = 124 }
    else { $code = [int]$process.ExitCode }
    $out = $stdoutTask.Result
    $err = $stderrTask.Result
    $process.Dispose()
    Save-Result -Name $Name -Code $code -Stdout $out -Stderr $err
    return $code
}

function Invoke-PythonCode {
    param([string]$Name, [string]$Code)
    return Invoke-Native -Name $Name -Arguments @("-c", $Code)
}

function Invoke-PythonModule {
    param([string]$Name, [string]$Pattern)
    return Invoke-Native -Name $Name `
        -Arguments @("-m", "unittest", "discover", "-s", "python_tests", "-p", $Pattern, "-v")
}

# 1. Import and API tests.
$failures += if ((Invoke-PythonModule -Name "import_api_tests" -Pattern "test_import_api.py") -ne 0) { 1 } else { 0 }

# 2. Exact Phase 2 done-when commands.
$failures += if ((Invoke-PythonCode -Name "done_when_import" `
    -Code "import vc_screenshot; e = vc_screenshot.create_engine(); print('OK')") -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-PythonCode -Name "done_when_frame" `
    -Code "import vc_screenshot; e = vc_screenshot.create_engine(); s = e.start_desktop_capture(); f = s.get_latest_frame(); print(f.width, f.height)") -ne 0) { 1 } else { 0 }

# 3. Real-desktop tests with a live WinForms target window.
$windowScript = Join-Path $results "window_target.ps1"
$windowSource = @'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = "Phase2 Window Target"
$form.Width = 640
$form.Height = 480
$form.StartPosition = "CenterScreen"
$form.BackColor = [System.Drawing.Color]::FromArgb(24, 64, 96)
$label = New-Object System.Windows.Forms.Label
$label.Text = "Phase 2 PyO3 capture target"
$label.AutoSize = $true
$label.ForeColor = [System.Drawing.Color]::White
$label.Location = New-Object System.Drawing.Point(40, 40)
$form.Controls.Add($label)
[System.Windows.Forms.Application]::Run($form)
'@
[System.IO.File]::WriteAllText($windowScript, $windowSource, $utf8)
$formProcess = Start-Process -FilePath "powershell.exe" `
    -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $windowScript) -PassThru
Start-Sleep -Seconds 3

$failures += if ((Invoke-PythonModule -Name "real_capture_tests" -Pattern "test_real_capture.py") -ne 0) { 1 } else { 0 }

Stop-Process -Id $formProcess.Id -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

$summary | Set-Content -Path (Join-Path $results "summary.txt") -Encoding UTF8
"PHASE2_TEST_FAILURES=$failures" | Set-Content -Path (Join-Path $results "PHASE2_EXIT.txt") -Encoding ascii
Write-Host "PHASE2_TEST_FAILURES=$failures"
exit $failures
