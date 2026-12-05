# `example_plugin`

A complete reference plugin for Vision Computer 0.1.0.

| Tool | Type | Description |
|---|---|---|
| `text_stats` | read-only | Characters, words, lines and longest word |
| `screen_region_mean_color` | read-only | Mean RGB of a screenshot region, via the injected `ComputerInterface` |

## Install from source

```python
from runtime.plugin_registry import PluginRegistry

registry = PluginRegistry(plugins_dir=".vision_computer/plugins")
info = registry.install_plugin("examples/plugin_example", enable=True)
print(info.name, info.version, info.state, info.tools)

result = registry.tool_registry.call("text_stats", {"text": "one two\nthree"})
print(result.data)   # {'characters': 13, 'words': 3, ...}
```

## Use the screen tool

The screen tool needs a Computer supplied through `PluginContext.extra`:

```python
from computer import get_computer
from interfaces.plugin import PluginContext
from runtime.plugin_registry import PluginRegistry

computer = get_computer()
computer.connect()
try:
    registry = PluginRegistry(plugins_dir=".vision_computer/plugins2")
    registry.install_plugin(
        "examples/plugin_example",
        context=PluginContext(extra={"computer": computer}),
        enable=True,
    )
    print(registry.tool_registry.call(
        "screen_region_mean_color", {"x0": 0, "y0": 0, "x1": 32, "y1": 32}
    ).to_dict())
finally:
    computer.disconnect()
```

## Verification

- `text_stats`: **VERIFIED** by the Phase 6 example-plugin check.
- `screen_region_mean_color`: **NOT VERIFIED** — the build environment has no
  interactive desktop. The handler calls the real Computer port and returns
  the real error if capture fails.

See [`../../docs/PLUGIN_GUIDE.md`](../../docs/PLUGIN_GUIDE.md) for the full
contract.
