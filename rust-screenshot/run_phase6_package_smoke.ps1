# Package smoke test: verify the packaged executables and run them from the
# release directory in an interactive session (scheduled task, LogonType=Interactive).
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$dist = Join-Path $root "dist\screenshot-engine-0.1.0-windows-x64"
$results = Join-Path $root "results\phase6\package"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Get-ChildItem -Path $results -File -ErrorAction SilentlyContinue | Remove-Item -Force
$utf8 = New-Object System.Text.UTF8Encoding($false)
$failures = 0

# Verify the packaged executable hashes against SHA256SUMS.txt.
$hashLines = Get-Content (Join-Path $dist "SHA256SUMS.txt")
$hashOk = $true
foreach ($line in $hashLines) {
    if ($line -match '^([0-9a-f]{64})\s+(.+)$') {
        $expected = $Matches[1]
        $name = $Matches[2].Trim()
        $actual = (Get-FileHash -Path (Join-Path $dist $name) -Algorithm SHA256).Hash.ToLower()
        if ($actual -ne $expected) { $hashOk = $false; Write-Host "hash mismatch: $name" }
    }
}
"PACKAGE_HASHES_OK=$hashOk" | Set-Content -Path (Join-Path $results "hashes.txt") -Encoding ascii
if (-not $hashOk) { $failures += 1 }

function Invoke-Tool {
    param([string]$Name, [string]$Exe, [string[]]$Arguments)
    $stdoutFile = Join-Path $results "$Name.stdout.tmp"
    $stderrFile = Join-Path $results "$Name.stderr.tmp"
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
    Write-Host "$Name exit=$code"
    return [int]$code
}

$cli = Join-Path $dist "screenshot-cli.exe"
$failures += if ((Invoke-Tool -Name "doctor" -Exe $cli -Arguments @("doctor")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "info-json" -Exe $cli -Arguments @("info", "--json")) -ne 0) { 1 } else { 0 }
$failures += if ((Invoke-Tool -Name "capture" -Exe $cli -Arguments @("capture", "--region", "0,0,320,240", "--output", (Join-Path $results "package-capture.png"), "--json")) -ne 0) { 1 } else { 0 }
$benchmark = Join-Path $dist "screenshot-benchmark.exe"
$failures += if ((Invoke-Tool -Name "benchmark" -Exe $benchmark -Arguments @("--duration", "3", "--backend", "wgc", "--json", (Join-Path $results "package-benchmark.json"))) -ne 0) { 1 } else { 0 }

"PACKAGE_SMOKE_FAILURES=$failures" | Set-Content -Path (Join-Path $results "PACKAGE_EXIT.txt") -Encoding ascii
exit $failures
