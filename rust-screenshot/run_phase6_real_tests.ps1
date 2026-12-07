# Phase 6 real-desktop verification runner.
# Launched by a per-user scheduled task with LogonType=Interactive so that the
# process holds the console user's interactive logon token (required by WGC,
# DXGI, and GDI; see PHASE_0_REPORT.md).
#
# Exercises the release CLI in a real desktop session:
#   info, monitors, windows
#   capture: primary monitor, explicit monitor, region, virtual desktop,
#            window (full and client area)
#   doctor (environment + one real capture per backend)
#   benchmark (CLI default all-backend run)
#   screenshot-benchmark (standalone binary)
#
# Every command's stdout/stderr and exit code is recorded under results\phase6.

$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase6"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Get-ChildItem -Path $results -File -ErrorAction SilentlyContinue | Remove-Item -Force

$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root
$cli = Join-Path $root "target\release\screenshot-cli.exe"
$benchmark = Join-Path $root "target\release\screenshot-benchmark.exe"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$summary = New-Object System.Collections.Generic.List[string]
$failures = 0

function Invoke-Tool {
    param(
        [string]$Name,
        [string]$Exe,
        [string[]]$Arguments
    )
    # Start-Process avoids PowerShell 5.1's NativeCommandError noise when a
    # native tool writes progress to stderr. Capture stdout and stderr
    # separately, then store one merged UTF-8 log.
    $stdoutFile = Join-Path $results "$Name.stdout.tmp"
    $stderrFile = Join-Path $results "$Name.stderr.tmp"
    # Start-Process joins the array with spaces without quoting, so quote each
    # argument that contains whitespace (for example a window title).
    $argumentLine = ($Arguments | ForEach-Object {
        if ($_ -match '\s') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
    $process = Start-Process -FilePath $Exe -ArgumentList $argumentLine -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $stdoutFile -RedirectStandardError $stderrFile
    $code = $process.ExitCode
    $stdout = [System.IO.File]::ReadAllText($stdoutFile)
    $stderr = [System.IO.File]::ReadAllText($stderrFile)
    Remove-Item $stdoutFile, $stderrFile -Force -ErrorAction SilentlyContinue
    $output = if ([string]::IsNullOrEmpty($stderr)) { $stdout } else { $stdout + $stderr }
    [System.IO.File]::WriteAllText((Join-Path $results "$Name.log"), $output, $utf8)
    $line = "$Name exit=$code"
    $summary.Add($line)
    Write-Host $line
    return [int]$code
}

$failures += if ((Invoke-Tool -Name "info-json" -Exe $cli -Arguments @("info", "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "info" -Exe $cli -Arguments @("info")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "monitors-json" -Exe $cli -Arguments @("monitors", "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "monitors" -Exe $cli -Arguments @("monitors")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "windows-json" -Exe $cli -Arguments @("windows", "--visible", "--json")) -ne 0) { 1 } else { 0 }

# Full-screen (primary monitor), explicit monitor, region, virtual desktop.
$failures += if ((Invoke-Tool -Name "capture-primary-png" -Exe $cli -Arguments @("capture", "--output", (Join-Path $results "capture-primary.png"), "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-monitor-bmp" -Exe $cli -Arguments @("capture", "--monitor", "primary", "--format", "bmp", "--output", (Join-Path $results "capture-monitor.bmp"), "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-region" -Exe $cli -Arguments @("capture", "--region", "0,0,640,480", "--output", (Join-Path $results "capture-region.png"), "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-virtual-desktop" -Exe $cli -Arguments @("capture", "--monitor", "all", "--output", (Join-Path $results "capture-virtual-desktop.png"), "--json")) -ne 0) { 1 } else { 0 }

# Window capture against a real WinForms window owned by a child process.
$windowScript = Join-Path $results "window_target.ps1"
$windowSource = @'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$form = New-Object System.Windows.Forms.Form
$form.Text = "Phase6 Window Target"
$form.Width = 640
$form.Height = 480
$form.StartPosition = "CenterScreen"
$form.BackColor = [System.Drawing.Color]::FromArgb(30, 70, 90)
$label = New-Object System.Windows.Forms.Label
$label.Text = "Phase 6 capture target"
$label.AutoSize = $true
$label.ForeColor = [System.Drawing.Color]::White
$label.Location = New-Object System.Drawing.Point(40, 40)
$form.Controls.Add($label)
[System.Windows.Forms.Application]::Run($form)
'@
[System.IO.File]::WriteAllText($windowScript, $windowSource, $utf8)
$formProcess = Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $windowScript) -PassThru
Start-Sleep -Seconds 3

$failures += if ((Invoke-Tool -Name "windows-with-target" -Exe $cli -Arguments @("windows", "--visible", "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-window-full" -Exe $cli -Arguments @("capture", "--window", "Phase6 Window Target", "--output", (Join-Path $results "capture-window-full.png"), "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-window-client" -Exe $cli -Arguments @("capture", "--window", "Phase6 Window Target", "--window-mode", "client", "--output", (Join-Path $results "capture-window-client.png"), "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture-window-region" -Exe $cli -Arguments @("capture", "--window", "Phase6 Window Target", "--region", "20,20,200,150", "--output", (Join-Path $results "capture-window-region.png"), "--json")) -ne 0) { 1 } else { 0 }

Stop-Process -Id $formProcess.Id -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

$failures += if ((Invoke-Tool -Name "doctor-json" -Exe $cli -Arguments @("doctor", "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "doctor" -Exe $cli -Arguments @("doctor")) -ne 0) { 1 } else { 0 }

# Benchmark every backend through the CLI, then through the standalone binary.
$failures += if ((Invoke-Tool -Name "benchmark-cli" -Exe $cli -Arguments @("benchmark", "--duration", "5", "--json", (Join-Path $results "benchmark-cli.json"))) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "benchmark-standalone" -Exe $benchmark -Arguments @("--duration", "5", "--no-table", "--json", (Join-Path $results "benchmark-standalone.json"))) -ne 0) { 1 } else { 0 }

# Record artifact sizes and the overall verdict.
Get-ChildItem -Path $results -File |
    Sort-Object Name |
    ForEach-Object { "{0} {1}" -f $_.Name, $_.Length } |
    Set-Content -Path (Join-Path $results "artifacts.txt") -Encoding UTF8
$summary | Set-Content -Path (Join-Path $results "summary.txt") -Encoding UTF8
"PHASE6_TEST_FAILURES=$failures" | Set-Content -Path (Join-Path $results "PHASE6_EXIT.txt") -Encoding ascii
Write-Host "PHASE6_TEST_FAILURES=$failures"
exit $failures
