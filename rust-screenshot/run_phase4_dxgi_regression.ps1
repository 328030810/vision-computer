# Diagnostic: rerun the Phase 2 DXGI capture test under the current session.
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase4"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "DXGI_REGRESSION_EXIT.txt") -ErrorAction SilentlyContinue
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root
& cargo test -p screenshot-windows --test real_desktop --offline -- --ignored --nocapture --test-threads=1 t2_dxgi_capture_screen *> (Join-Path $results "dxgi_regression.log")
$LASTEXITCODE | Out-File -FilePath (Join-Path $results "DXGI_REGRESSION_EXIT.txt") -Encoding ascii
exit $LASTEXITCODE
