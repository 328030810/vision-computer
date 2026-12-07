# Vision Computer — Plugin Guide

**Version:** 0.1.0
**Plugin API:** 1.0
**Core protocol:** 1.0.0

This guide explains how to write, package, install and test a third-party
Vision Computer plugin. A complete runnable reference lives in
[`../examples/plugin_example/`](../examples/plugin_example/).

Plugins bundle tools and/or integrations. Application-specific automation
(browsers, WeChat, Excel, internal apps) belongs in plugins — never in
`core/`.

---

## 1. Architecture and dependency rules

```text
core/         standard-library domain models, errors, events, lifecycle
interfaces/   PluginInterface, PluginContext, PluginManifest
plugins/      BasePlugin, PluginTool, manifest validation (authoring layer)
runtime/      PluginRegistry manager, dependency resolver, tool registry
automation/   MacroEngine / RuleEngine (ports only)
```

A plugin may import:

- `core` (models/errors),
- `interfaces.plugin` (the contract),
- `plugins.base` / `plugins.manifest` (authoring helpers),
- its own modules and lazily imported application dependencies.

A plugin must **not** import `computer/` or `locator/` implementations
directly. It receives a `ComputerInterface` and `LocatorInterface` through
`PluginContext.extra`. This keeps plugins portable and testable.

---

## 2. Directory layout

```text
my_plugin/
├── manifest.json        # required
├── plugin.py            # entrypoint (name is arbitrary but must match)
└── ...                  # templates, assets, helper modules
```

`__pycache__`, `*.pyc` and `.git` are skipped when the manager copies the
directory. The whole directory is copied into `<plugins_dir>/<name>`.

---

## 3. `manifest.json`

```json
{
  "name": "example_plugin",
  "version": "0.1.0",
  "description": "Reference plugin: text statistics and screen sampling.",
  "author": "Vision Computer contributors",
  "entrypoint": "plugin.py:ExamplePlugin",
  "dependencies": {},
  "min_core_version": "1.0.0",
  "api_version": "1.0",
  "capabilities": ["text", "screen_sampling"],
  "metadata": {
    "homepage": "https://example.invalid",
    "verification": "PARTIALLY VERIFIED"
  }
}
```

| Field | Required | Validation |
|---|---|---|
| `name` | yes | Starts alphanumeric; letters, digits, `_`, `-`, `.`; ≤ 128 chars |
| `version` | yes | Numeric (`1`, `1.2`, `1.2.3`, optional `-suffix`) |
| `description` | yes | Non-empty string, ≤ 2000 chars |
| `entrypoint` | no (default `plugin.py`) | Relative `.py` path with optional `:ClassName`; must exist and stay inside the plugin directory |
| `dependencies` | no (`{}`) | Map of plugin name → version specifier; no self-dependency |
| `min_core_version` | no (`1.0.0`) | Must be ≤ `CORE_VERSION` (`1.0.0`) |
| `api_version` | no (`1.0`) | Major must match `PLUGIN_API_VERSION` |
| `author` | no | String |
| `capabilities` | no | List of strings |
| `metadata` | no | Free-form object; unknown top-level keys are preserved under `metadata.manifest_extras` |

Validation helpers:

```python
from plugins.manifest import load_manifest, validate_manifest, Manifest

manifest = load_manifest("path/to/my_plugin")   # raises PluginError
problems = validate_manifest("path/to/my_plugin")  # list[str], empty = valid
manifest = Manifest.from_file("path/to/manifest.json")
```

The registry validates the manifest **before** copying any files, so a
malformed plugin cannot leave a half-installed directory.

### 3.1 Entrypoint rules

| Entrypoint | Loader behaviour |
|---|---|
| `plugin.py:MyPlugin` | Import the file, take the class, instantiate it |
| `plugin.py` | Look for module attributes `PLUGIN`, `plugin`, then `create_plugin` |
| `sub/mod.py:MyPlugin` | Nested path inside the plugin directory |

For a class, the loader passes the validated `Manifest` when the constructor
accepts a `manifest` parameter (or a positional argument); otherwise it calls
the class with no arguments. Factories are called with the manifest, then
without if that raises `TypeError`.

`get_manifest()` must return an `interfaces.plugin.PluginManifest` whose name
and version match `manifest.json`.

---

## 4. Writing a plugin

### 4.1 Minimal plugin

```python
# plugin.py
from pathlib import Path

from plugins.base import BasePlugin, PluginTool
from plugins.manifest import Manifest


class MyPlugin(BasePlugin):
    verification_status = "VERIFIED: tool logic unit-tested with real objects"

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self.add_tool(PluginTool(
            name="greet",
            description="Return a greeting for a name.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1},
                },
                "required": ["name"],
            },
            handler=self.greet,
            read_only=True,
        ))

    def greet(self, name: str) -> str:
        return f"Hello, {name}!"


PLUGIN = MyPlugin
```

### 4.2 Decorator form

```python
class MyPlugin(BasePlugin):
    def __init__(self, manifest=None):
        super().__init__(manifest)

        @self.tool(
            "greet",
            "Return a greeting",
            {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            read_only=True,
        )
        def greet(name: str) -> str:
            return f"Hello, {name}!"
```

### 4.3 Handler return values

| Handler returns | Converted to |
|---|---|
| `core.models.ToolResult` | Used as-is |
| `dict` | JSON text + `ToolResult.data` |
| `list` / `tuple` | JSON text + `data={"items": ...}` |
| `str` | `ToolResult.text` |
| `None` | Empty result |
| Exception | `ToolResult(text="Type: message", is_error=True)` by default |

`read_only=True` means the tool never moves the mouse or keyboard. It is
advisory metadata used by read-only servers and allowlists; it is not a
security boundary.

### 4.4 Argument validation

`PluginTool.invoke` validates a JSON-schema subset before calling the handler:

- `type`: `object`, `array`, `string`, `number`, `integer`, `boolean`, `null`
- `properties`, `required`, `additionalProperties: false`
- `items`, `enum`, `minimum`, `maximum`, `minLength`, `maxLength`

Invalid arguments produce a structured `ToolResult(is_error=True)` unless
`raise_errors=True` is passed. Unknown schema keywords are ignored.

### 4.5 Lifecycle hooks

```python
class MyPlugin(BasePlugin):
    def on_install(self, context):
        """Allocate resources; tools are NOT registered yet."""

    def on_enable(self):
        """Start behaviour; tools are already registered."""

    def on_disable(self):
        """Stop behaviour; tools have already been unregistered."""

    def on_uninstall(self):
        """Release resources; tools are unregistered before this call."""
```

| Call | Manager behaviour |
|---|---|
| `install(context)` | Store `PluginContext`, call `on_install`; tools not registered |
| `enable()` | Register all tools, then `on_enable`; failure rolls back registrations |
| `disable()` | Unregister tools, then `on_disable`; files stay |
| `uninstall()` | Disable if needed, unregister, then `on_uninstall` |

`BasePlugin` also exposes `installed`, `enabled`, `state`, `get_name()`,
`get_version()`, `list_tools()`, `tool_names()`, `get_tool(name)`,
`call_tool(name, arguments, *, raise_errors=False)`, `require_computer()` and
`require_locator()`.

### 4.6 Accessing the Computer and Locator

The composition root supplies services through `PluginContext.extra`:

```python
from interfaces.plugin import PluginContext

context = PluginContext(extra={
    "computer": computer,   # ComputerInterface
    "locator": locator,     # LocatorInterface
})
```

Inside the plugin:

```python
computer = self.require_computer()   # raises PluginError with a clear message
locator = self.require_locator()

shot = computer.get_screenshot()
computer.click(100, 200)
computer.type_text("hello")
computer.press_key("enter")
result = locator.locate(shot, "submit_button")
```

`self.computer` / `self.locator` are `None` when not supplied. The manager
also fills `self.context.extra["tool_registry"]` and
`["plugins_dir"]`.

---

## 5. Installing and using a plugin

```python
from interfaces.plugin import PluginContext
from runtime.plugin_registry import PluginRegistry

registry = PluginRegistry(plugins_dir=".vision_computer/plugins")

context = PluginContext(extra={"computer": computer, "locator": locator})

info = registry.install_plugin(
    "examples/plugin_example",
    context=context,
    enable=True,          # register tools immediately
)
print(info.state, info.tools)

# Call a tool through the shared tool registry:
result = registry.tool_registry.call("text_stats", {"text": "hello world"})
print(result.data)

# Inspect:
for item in registry.list_plugins():
    print(item.name, item.version, item.state, item.tools)

info = registry.get_plugin_info("example_plugin")

# Disable (tools removed, files kept):
registry.disable_plugin("example_plugin")
# Enable again:
registry.enable_plugin("example_plugin")
# Uninstall (tools removed, directory deleted):
registry.uninstall_plugin("example_plugin", remove_files=True)
```

`install_plugin` performs, in order:

1. `manifest.json` load + full validation (including the entrypoint file);
2. dependency check (missing/incompatible → `DependencyError`);
3. atomic-ish copy to `<plugins_dir>/<name>` (staging directory + rename);
4. `importlib` load of the entrypoint;
5. manifest/plugin name and version consistency check;
6. registry registration + `install(context)`;
7. optional `enable()` (tools registered);
8. rollback (files, tools, record, module) on any failure.

`replace=True` reinstalls an existing plugin. `uninstall_plugin` refuses to
delete anything outside `plugins_dir`.

### 5.1 Dependency declarations

```json
"dependencies": {
  "base_plugin": ">=1.0,<2.0",
  "vision-computer-core": "~=1.0"
}
```

Supported specifiers:

| Spec | Meaning |
|---|---|
| `*`, `any`, empty | Any version |
| `==1.2.3`, `=1.2.3` | Exact |
| `!=1.2.3` | Not equal |
| `>1.0`, `>=1.0`, `<2.0`, `<=2.0` | Comparison |
| `~=1.4.2` | `>=1.4.2, <1.5.0` |
| `^1.2.3` | `>=1.2.3, <2.0.0` |
| `>=1.0,<2.0` | Conjunction |

Auto-install requires a local source map:

```python
registry.install_plugin(
    "path/to/app_plugin",
    enable=True,
    auto_install_dependencies=True,
    dependency_sources={"base_plugin": "path/to/base_plugin"},
)
```

There is no remote plugin registry in 0.1.0.

---

## 6. The reference plugin

[`../examples/plugin_example/`](../examples/plugin_example/) contains:

| File | Contents |
|---|---|
| `manifest.json` | Name `example_plugin`, version `0.1.0`, entrypoint `plugin.py:ExamplePlugin` |
| `plugin.py` | `text_stats` (pure, read-only) and `screen_region_mean_color` (uses the Computer port) |
| `README.md` | Install/run notes |

Run it from the source tree:

```python
from runtime.plugin_registry import PluginRegistry
from interfaces.plugin import PluginContext

registry = PluginRegistry(plugins_dir=".vision_computer/plugins")
registry.install_plugin("examples/plugin_example", enable=True)

print(registry.tool_registry.call(
    "text_stats", {"text": "one two\nthree"}
).to_dict())

# The screen tool needs a Computer in the context:
from computer import get_computer
computer = get_computer()
computer.connect()
registry2 = PluginRegistry(plugins_dir=".vision_computer/plugins2")
registry2.install_plugin(
    "examples/plugin_example",
    context=PluginContext(extra={"computer": computer}),
    enable=True,
)
print(registry2.tool_registry.call(
    "screen_region_mean_color", {"x0": 0, "y0": 0, "x1": 32, "y1": 32}
).to_dict())
computer.disconnect()
```

The screen tool is real code but was **NOT VERIFIED** against a live desktop
in the build environment (Windows session 0). `text_stats` is verified.

Other examples:

| Plugin | Tools | Status |
|---|---|---|
| `plugins/examples/browser_plugin` | `open_url`, `click_link`, `fill_form` | Structure/tools tested; live browser **NOT VERIFIED** |
| `plugins/examples/wechat_plugin` | `find_contact`, `send_message` | Structure/tools tested; live WeChat **NOT VERIFIED** |
| `plugins/examples/excel_plugin` | `open_workbook`, `read_cell` | `read_cell` verified with a real `.xlsx`; Excel UI **NOT VERIFIED** |

---

## 7. Testing your plugin

Use real files, real imports and the real manager:

```python
import json
import tempfile
import unittest
from pathlib import Path

from runtime.plugin_registry import PluginRegistry


class PluginTest(unittest.TestCase):
    def test_install_and_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src" / "my_plugin"
            source.mkdir(parents=True)
            (source / "manifest.json").write_text(json.dumps({
                "name": "my_plugin",
                "version": "1.0.0",
                "description": "test",
                "entrypoint": "plugin.py:MyPlugin",
            }), encoding="utf-8")
            (source / "plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")

            registry = PluginRegistry(plugins_dir=root / "installed")
            info = registry.install_plugin(source, enable=True)
            self.assertEqual(info.tools, ["greet"])
            result = registry.tool_registry.call("greet", {"name": "Ada"})
            self.assertFalse(result.is_error)
```

Guidelines:

- Do not mock the manager, `importlib` or the lifecycle; use real temporary
  directories.
- Test tool schemas through `PluginTool.invoke` / `PluginToolRegistry.call`.
- Test port-dependent handlers with a real `ComputerInterface` adapter (see
  `tests/` for in-memory adapters) rather than a live desktop when possible.
- If a live application is unavailable, mark the test explicitly:

```python
@unittest.skip("NOT VERIFIED: no live WeChat environment")
def test_wechat_live(self): ...
```

Never report an unexecuted live path as PASS.

---

## 8. Packaging and distribution

A plugin is a directory, not necessarily a Python package. To distribute:

1. Zip the plugin directory (keep `manifest.json` at the top level).
2. Optionally publish it as a wheel that installs the directory under
   `site-packages/vision_computer_plugins/<name>/`.
3. Document the `plugins_dir` path and any extra dependencies.
4. Include the verification status and the exact environment you tested on.

A wheel wrapper needs no special entry point from Vision Computer; the
manager loads the directory from disk. Example `pyproject.toml` for a plugin
wheel:

```toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "vision-computer-example-plugin"
version = "0.1.0"
requires-python = ">=3.9"
dependencies = ["vision-computer>=0.1,<0.2"]

[tool.setuptools]
packages = ["vision_computer_example_plugin"]

[tool.setuptools.package-data]
vision_computer_example_plugin = ["manifest.json"]
```

In the plugin module, resolve `manifest.json` relative to
`Path(__file__).with_name("manifest.json")` — never relative to the current
working directory.

---

## 9. Security and operations

1. **Plugins are in-process Python.** There is no sandbox, signature check or
   permission model. Install only trusted code.
2. **Tool names are global.** Two enabled plugins cannot register the same
   tool name (`PluginError`); prefix your tools (`myplugin_action`).
3. **Plugin tools are not automatically exposed by the 21-tool MCP/REST
   server.** The frozen tool contract is intentional; wiring plugin tools into
   a server surface is application work.
4. **Uninstall deletes files only under `plugins_dir`.**
5. **Manifest validation happens before copy**, preventing half-installed
   directories.
6. **Application dependencies** (openpyxl, pywin32, browser drivers) should be
   imported lazily inside handlers and documented in the plugin's metadata.
7. **Report verification honestly** in `verification_status` and manifest
   metadata; the manager exposes it through `PluginInfo.verification_status`.
8. **Treat plugin input as untrusted.** Validate paths, URLs and shell
   arguments. Never pass plugin input to a shell.

---

## 10. Checklist

- [ ] `manifest.json` has a valid name, version, description and entrypoint.
- [ ] `min_core_version` is compatible with `CORE_VERSION` (`1.0.0`).
- [ ] The plugin implements `get_manifest`, `install`, `enable`, `disable`,
      `uninstall` (or subclasses `BasePlugin`).
- [ ] Tool names are unique and prefixed.
- [ ] Every tool has a description and a JSON schema.
- [ ] `on_uninstall` releases resources (windows, COM objects, threads).
- [ ] Live-app paths are marked NOT VERIFIED when not exercised.
- [ ] Tests use real temporary directories and the real `PluginRegistry`.
- [ ] The plugin directory contains no secrets, caches or `.git`.
