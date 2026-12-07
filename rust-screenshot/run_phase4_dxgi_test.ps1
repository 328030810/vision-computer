# Phase 4 DXGI persistent-session check (separate from the main runner because
# this machine's DXGI duplication currently delivers no frames; see
# PHASE_4_REPORT.md).
# Must run with the console user's interactive logon token (scheduled task,
# LogonType=Interactive). Runs only p4_dxgi so the official 30-minute run is
# not repeated.
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase4"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "DXGI_TEST_EXIT.txt") -ErrorAction SilentlyContinue

$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root

$log = Join-Path $results "dxgi_test.log"
& cargo test -p screenshot-windows --test phase4_desktop --offline -- --ignored --nocapture --test-threads=1 p4_dxgi *> $log
$code = $LASTEXITCODE
$code | Out-File -FilePath (Join-Path $results "DXGI_TEST_EXIT.txt") -Encoding ascii
exit $code
