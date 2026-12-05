# Plugin Development Guide — Vision Computer (Phase 4)

This guide explains how to write, package, install and test a third-party
Vision Computer plugin.

A **plugin** bundles one or more tools and/or backends. Application-specific
automation (browsers, WeChat, Excel, ...) must live in plugins, never in
`core/`.

---

## 1. How plugins fit into the architecture

```
core/           stdlib-only domain models, errors, events, lifecycle
interfaces/     PluginInterface, PluginContext, plugin manifest model
plugins/        BasePlugin, tools, manifests, example plugins
runtime/        PluginRegistry manager + dependency resolver
```

Plugin code depends on:

* `core` (models/errors),
* `interfaces.plugin` (the contract),
* `plugins.base` / `plugins.manifest` (convenience authoring layer),
* optionally the Computer/Locator ports handed to it through `PluginContext`.

A plugin must **not** import `computer/` or `locator/` implementations
directly; it receives them through the context. This keeps plugins portable and
testable.

---

## 2. Directory layout

```
my_plugin/
├── manifest.json      # required
├── plugin.py          # entrypoint module (name is arbitrary)
└── ...                # templates, assets, helper modules
```

The whole directory is copied into the manager's `plugins_dir` on install.
`__pycache__`, `*.pyc` and `.git` are skipped.

---

## 3. `manifest.json`

```json
{
  "name": "my_plugin",
  "version": "1.0.0",
  "description": "What the plugin does in one sentence.",
  "entrypoint": "plugin.py:MyPlugin",
  "dependencies": {"other_plugin": ">=1.0,<2.0"},
  "min_core_version": "1.0.0",
  "api_version": "1.0",
  "author": "Your Name",
  "capabilities": ["my_capability"],
  "metadata": {"homepage": "https://example.invalid"}
}
```

| Field | Required | Validation |
|---|---|---|
| `name` | yes | non-empty; letters/digits/`_`/`-`/`.` only; max 128 chars |
| `version` | yes | numeric version (`1`, `1.2`, `1.2.3`, optional `-suffix`) |
| `description` | yes | non-empty string, ≤ 2000 chars |
| `entrypoint` | no (default `plugin.py`) | relative `.py` path, optional `:ClassName`; must exist and stay inside the plugin dir |
| `dependencies` | no (`{}`) | object of plugin name → version spec; no self-dependency |
| `min_core_version` | no (`1.0.0`) | valid version ≤ `CORE_VERSION` (`1.0.0` in Phase 4) |
| `api_version` | no (`1.0`) | major must match the framework's plugin API |
| `author` | no | string |
| `capabilities` | no | list of strings |
| `metadata` | no | object (free-form; unknown manifest keys are preserved under `metadata.manifest_extras`) |

`plugins.manifest.Manifest.validate(source_dir=...)` returns a list of problems;
`load_manifest(dir)` raises `PluginError` when invalid. The registry validates
the manifest **before** copying any files.

### 3.1 Entrypoints

| Entrypoint | Loader behaviour |
|---|---|
| `plugin.py:MyPlugin` | import file, take the class, instantiate |
| `plugin.py` | look for module attributes `PLUGIN`, `plugin`, then `create_plugin` |
| `sub/mod.py:MyPlugin` | nested path inside the plugin directory |

For classes, the loader passes the validated `Manifest` when the constructor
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
    verification_status = "VERIFIED: unit-tested with port doubles"

    def __init__(self, manifest=None):
        super().__init__(
            manifest or Manifest.from_file(Path(__file__).with_name("manifest.json"))
        )
        self.add_tool(PluginTool(
            name="greet",
            description="Return a greeting for a name.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "minLength": 1}},
                "required": ["name"],
            },
            handler=self.greet,
            read_only=True,
        ))

    def greet(self, name: str) -> str:
        return f"Hello, {name}!"


PLUGIN = MyPlugin
```

Handlers may return:

| Return value | Converted to |
|---|---|
| `core.models.ToolResult` | used as-is |
| `dict` | JSON text + `ToolResult.data` |
| `list`/`tuple` | JSON text + `data={"items": ...}` |
| `str` | `ToolResult.text` |
| `None` | empty result |
| exception | `ToolResult(text="Type: message", is_error=True)` by default |

Use `read_only=True` for tools that do not move the mouse/keyboard.

### 4.2 Decorator form

Inside `__init__`, after `super().__init__(...)`, `self.tool(...)` can decorate
a local handler:

```python
class MyPlugin(BasePlugin):
    def __init__(self, manifest=None):
        super().__init__(manifest)

        @self.tool("greet", "Return a greeting", {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        }, read_only=True)
        def greet(name: str) -> str:
            return f"Hello, {name}!"
```

### 4.3 Argument validation

`PluginTool.invoke` validates the JSON-schema subset:

* `type`: `object`, `array`, `string`, `number`, `integer`, `boolean`, `null`
* `properties`, `required`, `additionalProperties: false`
* `items`, `enum`, `minimum`, `maximum`, `minLength`, `maxLength`

Invalid arguments produce a structured `ToolResult(is_error=True)` unless
`raise_errors=True` is passed.

### 4.4 Lifecycle hooks

Override any of:

```python
class MyPlugin(BasePlugin):
    def on_install(self, context):  # allocate resources
        ...
    def on_enable(self):            # tools are already registered
        ...
    def on_disable(self):           # tools are already unregistered
        ...
    def on_uninstall(self):         # release resources
        ...
```

Lifecycle contract (enforced by the manager):

| Call | What happens |
|---|---|
| `install(context)` | store `PluginContext`, call `on_install`; **tools not registered** |
| `enable()` | register all tools, then `on_enable`; failure rolls back registrations |
| `disable()` | unregister all tools, then `on_disable`; files stay |
| `uninstall()` | disable if needed, unregister, then `on_uninstall` |

### 4.5 Accessing the Computer and Locator

The composition root supplies services through
`PluginContext.extra`:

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
result = locator.locate(shot, "text or template")
```

`self.computer` / `self.locator` return `None` when not supplied.
`self.context.extra["tool_registry"]` and `["plugins_dir"]` are filled by the
manager.

---

## 5. Installing and using a plugin

```python
from interfaces.plugin import PluginContext
from runtime.plugin_registry import PluginRegistry

registry = PluginRegistry(plugins_dir="plugins_installed")

context = PluginContext(extra={"computer": computer, "locator": locator})

info = registry.install_plugin(
    "plugins/examples/browser_plugin",
    context=context,
    enable=True,              # register tools now
)
print(info.state, info.tools)  # "enabled" ["click_link", "fill_form", "open_url"]

# Call a tool directly through the shared registry:
result = registry.tool_registry.call("open_url", {"url": "https://example.com"})

# List / inspect:
for item in registry.list_plugins():
    print(item.name, item.version, item.state, item.tools)

info = registry.get_plugin_info("browser_plugin")

# Disable (tools removed, files kept):
registry.disable_plugin("browser_plugin")

# Enable again:
registry.enable_plugin("browser_plugin")

# Uninstall (tools removed, directory deleted):
registry.uninstall_plugin("browser_plugin")
```

`install_plugin` performs:

1. `manifest.json` load + full validation (including the entrypoint file);
2. dependency check (missing/incompatible → `DependencyError`);
3. atomic-ish copy to `<plugins_dir>/<name>` (staging directory + rename);
4. `importlib` load of the entrypoint;
5. manifest/plugin name and version consistency check;
6. registry registration + `install(context)`;
7. optional `enable()` (tools registered);
8. rollback (files, tools, record, module) on any failure.

`install_plugin(..., replace=True)` reinstalls an existing plugin.
`uninstall_plugin` refuses to delete anything outside `plugins_dir`.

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
| `*`, `any`, empty | any version |
| `==1.2.3`, `=1.2.3` | exact |
| `!=1.2.3` | not equal |
| `>1.0`, `>=1.0`, `<2.0`, `<=2.0` | comparison |
| `~=1.4.2` | `>=1.4.2, <1.5.0` |
| `^1.2.3` | `>=1.2.3, <2.0.0` |
| `>=1.0,<2.0` | comma/space-separated conjunction |

Installed plugin versions and the resolver's `available` pool are checked.
Auto-install requires a local source map:

```python
registry.install_plugin(
    "path/to/app_plugin",
    enable=True,
    auto_install_dependencies=True,
    dependency_sources={"base_plugin": "path/to/base_plugin"},
)
```

There is no remote registry in Phase 4.

---

## 6. Testing your plugin

Use real files and the real manager. Example:

```python
import json, tempfile, unittest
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

* Do not use mocks that bypass the manager/importlib/lifecycle; use real
  temporary directories.
* Test tool schemas through `PluginTool.invoke` / `PluginToolRegistry.call`.
* Test arguments with a real `ComputerInterface` test adapter rather than a
  live desktop when possible.
* If a live application is unavailable, mark the test explicitly:

```python
@unittest.skip("NOT VERIFIED: no live WeChat environment")
def test_wechat_live(self): ...
```

Never report an unexecuted live path as PASS.

---

## 7. Example plugins

| Plugin | Tools | Status |
|---|---|---|
| `plugins/examples/browser_plugin` | `open_url`, `click_link`, `fill_form` | structure/tools tested; **live browser NOT VERIFIED** |
| `plugins/examples/wechat_plugin` | `find_contact`, `send_message` | structure/tools tested; **live WeChat NOT VERIFIED** |
| `plugins/examples/excel_plugin` | `open_workbook`, `read_cell` | `read_cell` verified with a real `.xlsx`; **Excel UI NOT VERIFIED** |

Run them:

```python
registry = PluginRegistry(plugins_dir="plugins_installed")
registry.install_plugin("plugins/examples/excel_plugin", enable=True)
print(registry.tool_registry.call(
    "read_cell", {"path": "book.xlsx", "sheet": "Data", "cell": "A1"}
).to_dict())
```

---

## 8. Security and operational notes

1. **Plugins are in-process Python.** There is no sandbox, signature check or
   permission model in Phase 4. Install only trusted code.
2. **Tool names are global.** Two enabled plugins cannot register the same tool
   name (`PluginError`); prefix your tools (`myplugin_action`).
3. **Plugin tools are not automatically exposed by the 18-tool MCP/REST
   server.** Phase 4 provides the manager and registry; wiring plugin tools to
   a server surface is future work to protect the frozen tool contract.
4. **Uninstall deletes files only under `plugins_dir`.**
5. **Manifest validation happens before copy**, so a malformed plugin cannot
   leave a half-installed directory.
6. **Optional application dependencies** (openpyxl, pywin32, browser drivers)
   should be imported lazily inside tool handlers and declared in the plugin's
   own documentation/metadata, not added to `core/`.
7. **Report verification honestly** in `verification_status` and manifest
   metadata; the manager exposes it through `PluginInfo.verification_status`.

---

## 9. Checklist

- [ ] `manifest.json` has valid name/version/description/entrypoint.
- [ ] `min_core_version` is compatible with `CORE_VERSION`.
- [ ] The plugin class implements `get_manifest`, `install`, `enable`,
      `disable`, `uninstall` (or subclasses `BasePlugin`).
- [ ] Tools have unique names, descriptions and JSON schemas.
- [ ] `on_uninstall` releases resources (windows, COM objects, threads).
- [ ] Live-app paths are marked NOT VERIFIED when not exercised.
- [ ] Tests use real temporary directories and the real `PluginRegistry`.
