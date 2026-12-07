$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase2"
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
$env:SCREENSHOT_WINDOWS_DEBUG = "1"
Set-Location $root
Remove-Item (Join-Path $results "DXGI_DEBUG_EXIT.txt") -ErrorAction SilentlyContinue
$log = Join-Path $results "dxgi_debug.log"
& cargo test -p screenshot-windows --test real_desktop --offline -- --ignored --nocapture --test-threads=1 t2_dxgi_capture_screen *> $log
$LASTEXITCODE | Out-File -FilePath (Join-Path $results "DXGI_DEBUG_EXIT.txt") -Encoding ascii
exit $LASTEXITCODE
