# Releasing VisionComputer

Releases are built by GitHub Actions (`.github/workflows/release.yml`).
No local Rust build is needed to cut a release; CI builds both wheels.

## What CI does

| Event | What happens |
|---|---|
| Push to `main`, or any pull request | Builds both wheels on `windows-latest` (Python 3.12), runs the test suites, uploads the wheels as CI artifacts. Nothing is published. |
| Tag `v*` (for example `v0.2.0`) | Everything above, plus: creates a GitHub Release with both wheels attached, and publishes to PyPI **only if** trusted publishing is configured (see below). |

## The two wheels

- `vc_screenshot-0.1.0-cp312-abi3-win_amd64.whl` - the Rust screenshot engine
  (PyO3). **Windows only** (WGC/DXGI/GDI). There is no macOS/Linux Rust
  backend, so no Rust wheel is built for those platforms.
- `vision_computer-0.1.0-py3-none-any.whl` - the framework, pure Python.
  It declares `vc-screenshot` as a dependency, but only on Windows with
  Python 3.12+ (environment markers). On macOS/Linux the dependency is
  skipped and screenshots use the Python `mss` backend. On Windows the
  Rust engine is the only screenshot backend: there is no Python capture
  fallback, so a missing extension (including Windows with Python below
  3.12) makes the first capture raise a clear error - for an older Python
  that error is "Python 3.12 or newer is required".

## How to cut a release

1. Bump the version in all three places (they must agree):
   - `vision_computer/core/version.py` (`__version__`)
   - `rust-screenshot/pyproject.toml` (`version`)
   - `rust-screenshot/Cargo.toml` (`[workspace.package] version`)
2. Add a CHANGELOG.md entry for the new version.
3. Commit and push to `main`. Wait for the build-and-test run to go green.
4. Tag and push the tag:
   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```
   CI checks that the tag matches the three version files above and
   fails the run if they disagree.
5. The GitHub Release appears with both wheels attached. Users can install
   with `pip install vision-computer` (once PyPI is configured) or by
   downloading the wheels from the release page:
   ```bash
   pip install vision_computer-0.2.0-py3-none-any.whl vc_screenshot-0.2.0-cp312-abi3-win_amd64.whl
   ```

## Enabling PyPI publishing (one-time setup, done by the maintainer)

PyPI publishing uses trusted publishing (OIDC): no API token is stored in
GitHub. Until this is set up, the publish step skips cleanly with a
message and the GitHub Release is still created.

1. Create an account at https://pypi.org/account/register/ (the user has
   no PyPI account yet).
2. Register both project names (or reserve them): `vision-computer` and
   `vc-screenshot`. The names must match the `name` fields in the two
   `pyproject.toml` files. (A project is created on PyPI the first time a
   release is uploaded; for trusted publishing, add the publisher before
   the first upload.)
3. For each project, go to **Settings > Publishing > Add a new publisher**,
   choose **GitHub**, and enter:
   - Owner: `328030810`
   - Repository: `vision-computer`
   - Workflow name: `release.yml`
   - Environment name: leave empty (the workflow does not use an
     environment)
4. In the GitHub repository, go to **Settings > Secrets and variables >
   Actions > Variables** and add a repository variable:
   - Name: `PYPI_ENABLED`
   - Value: `true`
5. Push a tag. The release job will now publish both wheels to PyPI.
   If the variable is missing or not `true`, the publish step is skipped
   and the run still succeeds.

## Local build (for development, not for releases)

```powershell
powershell -ExecutionPolicy Bypass -File build_windows.ps1
pip install vision-computer --find-links dist
```

This builds both wheels into `dist/` next to the checkout. It needs
Python 3.12, the Rust toolchain with the MSVC target, and network access
for crates.io and PyPI.

## Notes

- Real screen-capture tests (`rust-screenshot/python_tests/test_real_capture.py`)
  need an interactive desktop session. They run as best-effort on hosted
  CI runners and do not block the build; real capture is verified on the
  maintainer machine.
- The Rust workspace tests (`cargo test --workspace`) are also best-effort
  in CI for the same reason.
- The VisionComputer pytest suite runs from the repository root, as the
  project does locally: several tests insert the repo root into `sys.path`
  and read source files, so the suite tests the source tree. The installed
  wheels are verified separately by the import checks in the workflow.
