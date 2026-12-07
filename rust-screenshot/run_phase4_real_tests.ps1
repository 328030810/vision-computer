# Phase 4 real-desktop test runner.
# Launched by a per-user scheduled task with LogonType=Interactive so that the
# process holds the console user's interactive logon token. Screen-capture
# APIs return E_ACCESSDENIED under a network/NTLM logon token (Phase 0).
#
# Quick tests run first (p4t1..p4t4), then the continuous run
# (p4_continuous_capture_30min). The continuous duration is controlled by
# -ContinuousSeconds; the official run uses 1800 (30 minutes).
param(
    [int]$ContinuousSeconds = 1800
)

$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase4"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "REAL_TESTS_EXIT.txt") -ErrorAction SilentlyContinue

$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
$env:PHASE4_CONTINUOUS_SECONDS = "$ContinuousSeconds"
Set-Location $root

$quickLog = Join-Path $results "quick_tests.log"
& cargo test -p screenshot-windows --test phase4_desktop --offline -- --ignored --nocapture --test-threads=1 p4t *> $quickLog
$quickCode = $LASTEXITCODE

$continuousLog = Join-Path $results "continuous_run.log"
& cargo test -p screenshot-windows --test phase4_desktop --offline -- --ignored --nocapture --test-threads=1 p4_continuous *> $continuousLog
$continuousCode = $LASTEXITCODE

$code = if ($quickCode -ne 0) { $quickCode } else { $continuousCode }
$code | Out-File -FilePath (Join-Path $results "REAL_TESTS_EXIT.txt") -Encoding ascii
exit $code
