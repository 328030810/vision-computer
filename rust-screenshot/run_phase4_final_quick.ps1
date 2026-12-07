# Final quick-test regression against the final source (no continuous run).
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase4"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "FINAL_QUICK_EXIT.txt") -ErrorAction SilentlyContinue
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location $root
& cargo test -p screenshot-windows --test phase4_desktop --offline -- --ignored --nocapture --test-threads=1 p4t *> (Join-Path $results "final_quick_tests.log")
$LASTEXITCODE | Out-File -FilePath (Join-Path $results "FINAL_QUICK_EXIT.txt") -Encoding ascii
exit $LASTEXITCODE
