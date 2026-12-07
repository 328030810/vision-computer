# Build the bundled Rust screenshot engine (vc-screenshot) and the
# vision-computer wheel into .\dist so one command installs both:
#
#     pip install vision-computer --find-links dist
#
# Requirements (Windows only):
#   - Python 3.12 or newer on PATH
#   - Rust toolchain (cargo) with the MSVC target, plus Visual Studio Build Tools
#   - network access for crates.io and PyPI (build tools)
#
# Usage:
#     powershell -ExecutionPolicy Bypass -File build_windows.ps1
#     powershell -ExecutionPolicy Bypass -File build_windows.ps1 -Smoke
#
# -Smoke installs both wheels into a fresh temporary venv and checks imports.
#
# Note: this script is ASCII only on purpose (PowerShell mangles other characters).

param([switch]$Smoke)

# Native commands are checked explicitly through $LASTEXITCODE.
$ErrorActionPreference = "Continue"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$dist = Join-Path $root "dist"
$rustDir = Join-Path $root "rust-screenshot"

function Invoke-Checked {
    param([string]$What, [scriptblock]$Block)
    & $Block
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed with exit code $LASTEXITCODE"
    }
}

Set-Location $root

# 1. Preconditions -----------------------------------------------------------
& python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "Python 3.12 or newer is required on PATH (the screenshot engine is built for abi3-py312)."
}
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    throw "cargo was not found. Install the Rust toolchain from https://rustup.rs and the MSVC build tools."
}
if (-not (Test-Path (Join-Path $rustDir "Cargo.toml"))) {
    throw "rust-screenshot\Cargo.toml was not found. Run this script from the VisionComputer checkout."
}

# 2. Build tools -------------------------------------------------------------
& python -m maturin --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    Invoke-Checked "pip install maturin" { python -m pip install "maturin>=1.9,<2.0" }
}
Invoke-Checked "pip install build" { python -m pip install --upgrade build }

# 3. Clean old wheels so dist never mixes versions ---------------------------
New-Item -ItemType Directory -Force -Path $dist | Out-Null
Get-ChildItem -Path $dist -Filter "vc_screenshot-*.whl" -ErrorAction SilentlyContinue | Remove-Item -Force
Get-ChildItem -Path $dist -Filter "vision_computer-*.whl" -ErrorAction SilentlyContinue | Remove-Item -Force

# 4. Rust extension wheel ----------------------------------------------------
Push-Location $rustDir
try {
    Invoke-Checked "maturin build" { python -m maturin build --release --locked --out $dist }
}
finally {
    Pop-Location
}

# 5. vision-computer wheel ---------------------------------------------------
Invoke-Checked "python -m build" { python -m build --wheel --outdir $dist }

# 6. Verify both wheels exist -------------------------------------------------
$rustWheel = Get-ChildItem -Path $dist -Filter "vc_screenshot-*.whl" | Select-Object -First 1
$vcWheel = Get-ChildItem -Path $dist -Filter "vision_computer-*.whl" | Select-Object -First 1
if (-not $rustWheel) { throw "vc_screenshot wheel was not produced in $dist" }
if (-not $vcWheel) { throw "vision_computer wheel was not produced in $dist" }

Write-Host ""
Write-Host "Built:"
Write-Host "  $($rustWheel.FullName)"
Write-Host "  $($vcWheel.FullName)"
Write-Host ""
Write-Host "Install both with one command:"
Write-Host "  pip install vision-computer --find-links dist"

# 7. Optional smoke install in a fresh venv ----------------------------------
if ($Smoke) {
    $venv = Join-Path $env:TEMP "vc_smoke_venv"
    if (Test-Path $venv) { Remove-Item -Recurse -Force $venv }
    Invoke-Checked "python -m venv" { python -m venv $venv }
    $py = Join-Path $venv "Scripts\python.exe"
    Invoke-Checked "smoke pip install" { & $py -m pip install vision-computer --find-links $dist }
    Invoke-Checked "pip show vc-screenshot" { & $py -m pip show vc-screenshot }
    Invoke-Checked "import vc_screenshot" { & $py -c "import vc_screenshot; print('vc_screenshot', vc_screenshot.__version__)" }
    Invoke-Checked "import vision_computer" { & $py -c "import vision_computer; print('vision_computer OK')" }
    Write-Host "Smoke install passed in $venv"
}
