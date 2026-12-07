# Restore the interactive session to the primary display only and re-probe.
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase3"
New-Item -ItemType Directory -Force -Path $results | Out-Null

& "$env:SystemRoot\System32\DisplaySwitch.exe" /internal
Start-Sleep -Seconds 6
& (Join-Path $root "target\debug\display_probe.exe") *> (Join-Path $results "topology_after_restore.log")
"restore_exit=$LASTEXITCODE" | Out-File -FilePath (Join-Path $results "RESTORE_EXIT.txt") -Encoding ascii
