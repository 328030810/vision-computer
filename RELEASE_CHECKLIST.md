# Vision Computer — Release Checklist

**Target release:** 0.1.0
**Checklist version:** 1.0 (2026-12-06)

Use this checklist for every release. Commands assume the repository root and
an activated virtual environment with `[dev]` installed.

---

## 0. Release metadata

- [ ] Version bumped in `core/version.py` (`__version__`).
- [ ] `pyproject.toml` still reads `version` dynamically from
      `core.version.__version__` (no duplicate hard-coded version).
- [ ] `CHANGELOG.md` has an entry for the new version with date.
- [ ] Plugin API/core protocol versions checked:
      `interfaces.plugin.PLUGIN_API_VERSION` (`1.0`) and
      `plugins.manifest.CORE_VERSION` (`1.0.0`).
- [ ] Release notes mention platform verification status and known issues.
- [ ] No secrets, tokens, API keys, customer data or private URLs in the
      package, docs, examples, tests or git history.

## 1. Pre-release checks

### 1.1 Imports and frozen contracts

```bash
python -c "import computer_core; import computer_tools; import computer_server; import vision_agent; import macro_runner; import rule_runner"
python -m computer_server --list-tools mcp        # must list 18 tools
python verify_phase1.py                          # must print 22/22
```

- [ ] Legacy import command exits 0.
- [ ] 18 tools present; names/schemas unchanged.
- [ ] `verify_phase1.py` 22/22.

### 1.2 Tests

```bash
python -m unittest tests.test_computer
python -m unittest tests.test_locator
python -m unittest tests.test_automation
python -m unittest tests.test_plugin
python -m unittest tests.test_cross_platform
python -m unittest discover -s tests
```

- [ ] `tests.test_computer` 35 tests OK.
- [ ] `tests.test_locator` 51 tests OK (1 NOT VERIFIED).
- [ ] `tests.test_automation` 24 pass, 0 fail, 1 NOT VERIFIED.
- [ ] `tests.test_plugin` 34 pass, 0 fail, 3 NOT VERIFIED.
- [ ] `tests.test_cross_platform` 17 tests OK.
- [ ] Full discovery: 0 failures; every skip is justified as NOT VERIFIED and
      lists a real environment reason.
- [ ] No new test was marked NOT VERIFIED merely to make the suite green.

### 1.3 Examples and docs

```bash
python -m py_compile examples/basic_screenshot.py examples/find_and_click.py examples/plugin_example/plugin.py
python -c "import json; json.load(open('examples/macro_example.json', encoding='utf-8')); json.load(open('examples/rule_example.json', encoding='utf-8'))"
python -m json.tool examples/plugin_example/manifest.json > /dev/null
```

- [ ] Example scripts compile.
- [ ] Example JSON parses.
- [ ] Macro example loads with `MacroEngine.load_macro` (5 steps).
- [ ] Rule example builds with `build_rules` (3 rules).
- [ ] Example plugin installs and `text_stats` returns the expected data.
- [ ] README quick start matches the actual API.
- [ ] `docs/USER_GUIDE.md`, `API_REFERENCE.md`, `PLUGIN_GUIDE.md`,
      `DEPLOYMENT.md` reviewed for accuracy.
- [ ] Every command/flag mentioned in docs exists (`--help` spot checks).
- [ ] Platform support statements are honest (no unverified claim of support).

### 1.4 Version and packaging metadata

```bash
python -c "from core.version import __version__; print(__version__)"
python -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['name'])"
```

- [ ] `vision-computer` is the distribution name.
- [ ] `requires-python = ">=3.9"`.
- [ ] Base dependencies installed successfully on a clean environment.
- [ ] Optional extras resolve: `opencv`, `anthropic`, `openai`, `gemini`,
      `dev`, `all`.
- [ ] `LICENSE` is present and matches the `license = "MIT"` metadata.
- [ ] `MANIFEST.in` includes README, LICENSE, docs, examples, demo, tests.
- [ ] `README.md` renders correctly (no broken relative links).
- [ ] `vision-computer` console script is declared.

## 2. Build the package

```bash
python -m pip install --upgrade build twine
rm -rf dist build *.egg-info
python -m build
```

- [ ] `python -m build` exits 0.
- [ ] `dist/vision_computer-0.1.0-py3-none-any.whl` exists.
- [ ] `dist/vision_computer-0.1.0.tar.gz` exists.
- [ ] Wheel contains `core/version.py`, all seven packages and the 12 root
      modules, including `vision_computer_cli.py`.
- [ ] Wheel contains `LICENSE` and the metadata `METADATA`/`entry_points.txt`.
- [ ] sdist contains `README.md`, `LICENSE`, `CHANGELOG.md`, `docs/`,
      `examples/`, `demo/`.
- [ ] `python -m twine check dist/*` passes.
- [ ] No `__pycache__`, `.pyc`, venv, test output or secret files in either
      artifact.

Inspect:

```bash
python -m zipfile -l dist/vision_computer-0.1.0-py3-none-any.whl
tar -tzf dist/vision_computer-0.1.0.tar.gz | head -50
python -m twine check dist/*
```

## 3. Test the built artifacts

### 3.1 Clean virtual environment — wheel with dependencies

```bash
python -m venv .pkgtest-venv
# Windows: .pkgtest-venv\Scripts\activate
# POSIX:   source .pkgtest-venv/bin/activate
python -m pip install --upgrade pip
pip install dist/vision_computer-0.1.0-py3-none-any.whl
vision-computer --version
vision-computer tools mcp
python -c "import computer_core, computer_tools, computer_server, vision_agent, macro_runner, rule_runner; import core; print(core.__version__)"
```

- [ ] Wheel installs in a clean environment without building from source.
- [ ] `vision-computer --version` prints `0.1.0`.
- [ ] `vision-computer tools mcp` prints 18 tools.
- [ ] Legacy imports succeed (or the missing optional dependency is documented
      and expected).
- [ ] `vision-computer --help` lists all commands.

### 3.2 Clean virtual environment — sdist

```bash
pip install dist/vision_computer-0.1.0.tar.gz
```

- [ ] sdist builds a wheel through the PEP 517 backend and installs.
- [ ] Same smoke tests pass.

### 3.3 Runtime smoke test on a real desktop

Run on an interactive desktop, not session 0:

```bash
vision-computer serve --call screenshot --out smoke.png
vision-computer serve --call cursor_position
vision-computer serve --list-tools mcp
vision-computer macro examples/macro_example.json --dry-run --countdown 0
```

- [ ] Screenshot saved with non-zero dimensions (or documented NOT VERIFIED
      with the real OS error).
- [ ] `cursor_position` returns coordinates.
- [ ] 18 tools.
- [ ] Macro dry-run parses all 5 steps without input injection.
- [ ] Rule dry-run on a real desktop evaluates conditions (needs templates).

## 4. Release steps

### 4.1 Commit and tag

```bash
git status
git add pyproject.toml setup.py MANIFEST.in LICENSE README.md CHANGELOG.md RELEASE_CHECKLIST.md \
        core/version.py core/__init__.py vision_computer_cli.py \
        docs examples PHASE_6_REPORT.md
git commit -m "Release vision-computer 0.1.0"
git tag -a v0.1.0 -m "vision-computer 0.1.0"
git push origin main
git push origin v0.1.0
```

- [ ] Working tree clean except intended release files.
- [ ] Commit reviewed; no secrets.
- [ ] Annotated tag `v0.1.0` created and pushed.

### 4.2 Upload to TestPyPI first

```bash
python -m twine upload --repository testpypi dist/*
python -m venv .testpypi-venv
# activate, then:
pip install --index-url https://test.pypi.org/simple/ \
            --extra-index-url https://pypi.org/simple/ \
            vision-computer==0.1.0
vision-computer --version
vision-computer tools mcp
```

- [ ] TestPyPI upload succeeds.
- [ ] TestPyPI install succeeds and passes smoke tests.
- [ ] PyPI page content (README rendering, metadata) looks correct.

### 4.3 Upload to PyPI

```bash
python -m twine upload dist/*
```

- [ ] PyPI upload succeeds.
- [ ] `vision-computer==0.1.0` resolves from the public index.
- [ ] GitHub/GitLab release created from tag `v0.1.0` with release notes.

> **0.1.0 note:** PyPI/TestPyPI uploads were **NOT performed** in the build
> environment (no repository credentials). The build and clean-environment
> install were verified; publishing remains an operator step.

## 5. Post-release checks

- [ ] Open `https://pypi.org/project/vision-computer/0.1.0/` and verify:
      name, version, description, README rendering, license, classifiers,
      dependencies, extras.
- [ ] `pip index versions vision-computer` (or the PyPI JSON API) lists 0.1.0.
- [ ] Fresh machine / fresh venv:
      `pip install vision-computer==0.1.0` then `vision-computer --version`,
      `vision-computer tools mcp`, `vision-computer doctor`.
- [ ] `pip download vision-computer==0.1.0 --no-deps` succeeds.
- [ ] Install from the public index with each supported extra on a clean
      environment.
- [ ] Verify the sdist still installs on the oldest supported Python (3.9) if
      available.
- [ ] Tag and release notes visible; links in README resolve.
- [ ] Monitor issue tracker and download stats for install failures.
- [ ] Announce release with the exact platform support status and known
      issues (do not claim SUPPORTED platforms).

## 6. Rollback / yank

- [ ] If a release is broken, **yank** it on PyPI rather than deleting it:
      `python -m twine ...` does not support yank; use the PyPI web UI or API.
- [ ] Publish a patch release with the fix; never reuse the version number.
- [ ] Keep the previous wheel/sdist and tag available.
- [ ] Update `CHANGELOG.md` with the reason and the fixed version.

---

## 7. 0.1.0 sign-off

| Item | Status |
|---|---|
| Version/changelog/docs | Complete |
| Packaging metadata | Complete |
| `python -m build` | See `PHASE_6_REPORT.md` |
| Clean-venv wheel install | See `PHASE_6_REPORT.md` |
| Full test suite | See `PHASE_6_REPORT.md` |
| 18 tools / imports / Phase 1 | See `PHASE_6_REPORT.md` |
| Platform support claims | Windows PARTIALLY VERIFIED; macOS/Linux X11 NOT VERIFIED; Wayland/Android NOT IMPLEMENTED |
| PyPI upload | **Not performed — no credentials** |
