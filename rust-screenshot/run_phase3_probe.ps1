# Phase 3 display-topology probe runner.
# Must be launched by a per-user scheduled task with LogonType=Interactive:
# the interactive desktop's topology is only visible to an interactive logon
# token (a network/NTLM token sees the Session 0 "WinDisc" display instead).
$ErrorActionPreference = "Continue"
$root = "C:\Users\weiyi\Temp\rust-screenshot"
$results = Join-Path $root "results\phase3"
New-Item -ItemType Directory -Force -Path $results | Out-Null
Remove-Item (Join-Path $results "PROBE_EXIT.txt") -ErrorAction SilentlyContinue

$exe = Join-Path $root "target\debug\display_probe.exe"
if (-not (Test-Path $exe)) {
    "display_probe.exe not found at $exe" | Out-File -FilePath (Join-Path $results "PROBE_EXIT.txt") -Encoding ascii
    exit 3
}

& $exe *> (Join-Path $results "topology_probe.log")
$code = $LASTEXITCODE
$code | Out-File -FilePath (Join-Path $results "PROBE_EXIT.txt") -Encoding ascii
exit $code
