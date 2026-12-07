# Phase 3 real-desktop test runner.
# Launched by a per-user scheduled task with LogonType=Interactive so that the
# process holds the console user's interactive logon token. Screen-capture
# APIs return E_ACCESSDENIED under a network/NTLM logon token (Phase 0).
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase3"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "REAL_TESTS_EXIT.txt") -ErrorAction SilentlyContinue

$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root

$log = Join-Path $results "real_test_run.log"
& cargo test -p screenshot-windows --tests --offline -- --ignored --nocapture --test-threads=1 *> $log
$code = $LASTEXITCODE

$code | Out-File -FilePath (Join-Path $results "REAL_TESTS_EXIT.txt") -Encoding ascii
exit $code
