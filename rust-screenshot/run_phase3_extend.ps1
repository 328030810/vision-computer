# Temporarily extend the interactive session's desktop to all attached displays,
# then probe the topology. Must run in Session 1 via the interactive scheduled
# task. Restore with run_phase3_restore.ps1.
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase3"
New-Item -ItemType Directory -Force -Path $results | Out-Null

& "$env:SystemRoot\System32\DisplaySwitch.exe" /extend
Start-Sleep -Seconds 6
& (Join-Path $root "target\debug\display_probe.exe") *> (Join-Path $results "topology_after_extend.log")
"extend_exit=$LASTEXITCODE" | Out-File -FilePath (Join-Path $results "EXTEND_EXIT.txt") -Encoding ascii
