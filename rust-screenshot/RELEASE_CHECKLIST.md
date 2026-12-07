# Release Checklist — 0.1.0

Scope: Windows 10/11 x64. This checklist records the procedure and the
verification performed for the 0.1.0 release.

## 1. Preconditions

- [x] All six phases implemented: core, Windows backends, DPI/coordinates,
  persistent capture, ActionFeedback, CLI/diagnostics/release.
- [x] Workspace version is `0.1.0` (`[workspace.package]`).
- [x] `CHANGELOG.md` contains the 0.1.0 entry.
- [x] `DEPENDENCIES.md` lists every resolved third-party crate and license.
- [x] Documentation present: `README.md`, `docs/USER_GUIDE.md`,
  `docs/API_REFERENCE.md`, `docs/api.md`, `docs/architecture.md`.
- [x] Phase reports present: `PHASE_0_REPORT.md` … `PHASE_6_REPORT.md`.
- [x] No mock capture path, no empty function, no swallowed capture error.

## 2. Build and test (offline-capable)

```powershell
cd C:\Users\weiyi\Temp\rust-screenshot
cargo test --workspace --offline
cargo build --workspace --offline
cargo test --workspace --release --offline
cargo build --release --workspace --offline
```

Acceptance gates:

- [x] Debug workspace tests pass (all suites; real-desktop tests remain
  `#[ignore]`).
- [x] Debug workspace build has 0 warnings.
- [x] Release workspace tests pass.
- [x] Release workspace build has 0 warnings.
- [x] Release test binaries and both release executables exist in
  `target\release\`.

## 3. Real-desktop verification (interactive token)

```powershell
$id = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument `
  '-NoProfile -ExecutionPolicy Bypass -File "C:\Users\weiyi\Temp\rust-screenshot\run_phase6_real_tests.ps1"'
$principal = New-ScheduledTaskPrincipal -UserId $id -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName "ScreenshotPhase6Tests" -Action $action -Principal $principal -Force
Start-ScheduledTask -TaskName "ScreenshotPhase6Tests"
Get-Content results\phase6\PHASE6_EXIT.txt    # expected: PHASE6_TEST_FAILURES=0
```

Acceptance gates:

- [x] `screenshot-cli info` and `info --json` succeed.
- [x] `screenshot-cli monitors` and `monitors --json` succeed.
- [x] `screenshot-cli windows --visible --json` succeeds.
- [x] `capture` succeeds for primary monitor, explicit monitor, virtual
  desktop, virtual-desktop region, window full frame, window client area, and
  window-client region.
- [x] Captured files exist with plausible sizes and reported dimensions.
- [x] `screenshot-cli doctor` and `doctor --json` succeed with a real capture
  on every backend that is available.
- [x] `screenshot-cli benchmark` completes at least one backend and writes
  JSON.
- [x] `screenshot-benchmark` standalone completes and writes JSON.
- [x] `results\phase6\PHASE6_EXIT.txt` is `PHASE6_TEST_FAILURES=0`.

If a backend is unavailable, the result must say so. Do not mark a failed
backend as passed.

## 4. Assemble the release package

```powershell
$dist = "dist\screenshot-engine-0.1.0-windows-x64"
New-Item -ItemType Directory -Force -Path $dist | Out-Null
Copy-Item target\release\screenshot-cli.exe $dist
Copy-Item target\release\screenshot-benchmark.exe $dist
Copy-Item README.md, CHANGELOG.md, DEPENDENCIES.md, RELEASE_CHECKLIST.md $dist
Copy-Item docs $dist -Recurse
Get-FileHash "$dist\*.exe" -Algorithm SHA256 | Format-List
Compress-Archive -Path $dist -DestinationPath "dist\screenshot-engine-0.1.0-windows-x64.zip" -Force
```

- [x] `dist\screenshot-engine-0.1.0-windows-x64\` contains both executables,
  documentation, phase reports, the specification, and the dependency
  inventory.
- [x] SHA-256 checksums recorded in `dist\SHA256SUMS.txt`.
- [x] ZIP archive created.
- [x] Package contents match the binaries that passed `doctor` and the real
  verification script.

## 5. Smoke test the package (interactive session)

```powershell
& "dist\screenshot-engine-0.1.0-windows-x64\screenshot-cli.exe" doctor
& "dist\screenshot-engine-0.1.0-windows-x64\screenshot-cli.exe" capture --output package-smoke.png
```

- [x] `doctor` runs from the package directory and reports the same
  environment/backends as the build tree.
- [x] `capture` writes a valid image from the package directory.

## 6. Release notes / handoff

- [x] `PHASE_6_REPORT.md` records files created, test results, benchmark
  numbers, release binary paths, and NOT VERIFIED items.
- [x] `README.md` states the release status and links the documentation.
- [x] Unverified items are marked NOT VERIFIED, not claimed as working.
- [x] Known limitations and the interactive-token requirement are documented.

## 7. Rollback

This release is a set of standalone executables and documentation; it does not
install services, drivers, registry keys, or scheduled tasks. Rollback is
deleting the package directory. The verification scheduled tasks
(`ScreenshotPhase6Tests`, and the Phase 3–5 task names) are test harnesses, not
part of the product; unregister them if no longer needed:

```powershell
Unregister-ScheduledTask -TaskName "ScreenshotPhase6Tests" -Confirm:$false
```

## Verification record

See `PHASE_6_REPORT.md` for the exact commands, test counts, benchmark tables,
capture dimensions, checksums, and evidence paths produced on 2026-12-06.
