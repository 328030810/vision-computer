# Phase 5 real-desktop test runner.
# Launched by a per-user scheduled task with LogonType=Interactive so that the
# process holds the console user's interactive logon token. Screen capture and
# SendInput both require that token/desktop (Phase 0).
#
# Runs the four p5t tests with real WGC capture and real injected input:
#   p5t1 click/type/drag/scroll feedback
#   p5t2 old-frame rejection, static timeout, action failure
#   p5t3 region feedback + stability detection
#   p5t4 deferred mailbox-mode feedback
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase5"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "REAL_TESTS_EXIT.txt") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $results "real_test_notes.log") -ErrorAction SilentlyContinue

$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root

$log = Join-Path $results "real_tests.log"
& cargo test -p screenshot-windows --test phase5_desktop --offline -- --ignored --nocapture --test-threads=1 p5t *> $log
$code = $LASTEXITCODE

$code | Out-File -FilePath (Join-Path $results "REAL_TESTS_EXIT.txt") -Encoding ascii
exit $code
