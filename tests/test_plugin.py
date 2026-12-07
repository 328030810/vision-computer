#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 4 unit tests for the Plugin System.

Everything here uses real files, real imports and real filesystem copies:

* manifests are written to temporary directories and parsed by the production
  validator;
* plugins are loaded by the production ``importlib``-based loader;
* install/enable/disable/uninstall move real directories and register/unregister
  real tools;
* dependency checks/resolution use the production resolver;
* the Excel example plugin reads a real ``.xlsx`` file with openpyxl.

Browser and WeChat *live* automation remains **NOT VERIFIED** (no application
environment); only their manifests, lifecycle and tool contracts are tested.

Run from the repository root:

    python -m unittest tests.test_plugin -v
"""
from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_computer.core.errors import DependencyError, PluginError, RegistryError  # noqa: E402
from vision_computer.interfaces.plugin import PluginContext, PluginManifest  # noqa: E402
from vision_computer.plugins.base import BasePlugin, PluginTool, PluginToolRegistry  # noqa: E402
from vision_computer.plugins.manifest import CORE_VERSION, Manifest, load_manifest  # noqa: E402
from vision_computer.runtime.dependency_resolver import (  # noqa: E402
    check_plugin_dependencies,
    check_version_conflict,
    resolve_dependencies,
)
from vision_computer.runtime.plugin_registry import PluginRegistry, PluginState  # noqa: E402

EXAMPLES = ROOT / "vision_computer" / "plugins" / "examples"

_PLUGIN_TEMPLATE = '''\
from vision_computer.plugins.base import BasePlugin, PluginTool


class TestPlugin(BasePlugin):
    def __init__(self, manifest=None):
        super().__init__(manifest)
        self.add_tool(PluginTool(
            "{tool_name}",
            "Echo the supplied text",
            {{"type": "object",
              "properties": {{"text": {{"type": "string"}}}},
              "required": ["text"]}},
            self.echo,
        ))

    def echo(self, text):
        return {{"echo": text}}
'''


def make_plugin_source(base: Path, name: str, *, version: str = "1.0.0",
                       dependencies: dict | None = None,
                       description: str = "test plugin",
                       min_core_version: str = "1.0.0",
                       tool_name: str = "echo",
                       entrypoint: str = "plugin.py:TestPlugin") -> Path:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps({
        "name": name,
        "version": version,
        "description": description,
        "entrypoint": entrypoint,
        "dependencies": dependencies or {},
        "min_core_version": min_core_version,
    }), encoding="utf-8")
    (directory / "plugin.py").write_text(
        _PLUGIN_TEMPLATE.format(tool_name=tool_name), encoding="utf-8"
    )
    return directory


def _manifest_dict(**overrides) -> dict:
    data = {
        "name": "test_plugin",
        "version": "1.0.0",
        "description": "A test plugin",
        "entrypoint": "plugin.py:TestPlugin",
        "dependencies": {},
        "min_core_version": "1.0.0",
    }
    data.update(overrides)
    return data


class TempPluginCase(unittest.TestCase):
    """Base class with a temporary plugin root and registry."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.source_root = self.root / "src"
        self.source_root.mkdir()
        self.registry = PluginRegistry(plugins_dir=self.root / "installed")


# ---------------------------------------------------------------------------
# Manifest validation
# ---------------------------------------------------------------------------

class ManifestValidationTests(unittest.TestCase):
    def test_valid_manifest_passes(self):
        manifest = Manifest.from_dict(_manifest_dict())
        self.assertEqual(manifest.validate(), [])
        self.assertTrue(manifest.valid)

    def test_missing_name_fails(self):
        data = _manifest_dict()
        data.pop("name")
        problems = Manifest.from_dict(data).validate()
        self.assertTrue(any("name" in problem for problem in problems), problems)

    def test_invalid_version_fails(self):
        problems = Manifest.from_dict(_manifest_dict(version="not-a-version")).validate()
        self.assertTrue(any("invalid plugin version" in p for p in problems), problems)

    def test_missing_description_fails(self):
        problems = Manifest.from_dict(_manifest_dict(description="  ")).validate()
        self.assertTrue(any("description" in p for p in problems), problems)

    def test_min_core_version_too_new_fails(self):
        problems = Manifest.from_dict(_manifest_dict(min_core_version="99.0.0")).validate()
        self.assertTrue(any("requires core" in p for p in problems), problems)

    def test_invalid_dependency_spec_fails(self):
        problems = Manifest.from_dict(_manifest_dict(
            dependencies={"other": ">>1.0"}
        )).validate()
        self.assertTrue(any("version spec" in p for p in problems), problems)

    def test_entrypoint_traversal_fails(self):
        problems = Manifest.from_dict(_manifest_dict(entrypoint="../evil.py:P")).validate()
        self.assertTrue(any("inside the plugin directory" in p for p in problems), problems)

    def test_entrypoint_file_must_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = Manifest.from_dict(_manifest_dict()).validate(source_dir=tmp)
        self.assertTrue(any("entrypoint file not found" in p for p in problems), problems)

    def test_strict_manifest_raises(self):
        data = _manifest_dict(version="bad")
        with self.assertRaises(PluginError):
            Manifest.from_dict(data, strict=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(PluginError):
                load_manifest(Path(tmp))

    def test_example_manifests_are_valid(self):
        expected = {
            "browser_plugin": {"open_url", "click_link", "fill_form"},
            "wechat_plugin": {"find_contact", "send_message"},
            "excel_plugin": {"open_workbook", "read_cell"},
        }
        for name, tools in expected.items():
            directory = EXAMPLES / name
            manifest = load_manifest(directory)
            self.assertEqual(manifest.validate(source_dir=directory), [], name)
            self.assertEqual(manifest.name, name)
            self.assertTrue(tools, name)
            self.assertTrue(manifest.version)
            self.assertGreaterEqual(int(manifest.version.split(".")[0]), 1)

    def test_core_version_constant(self):
        self.assertEqual(CORE_VERSION, "1.0.0")


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------

class PluginInstallTests(TempPluginCase):
    def test_install_copies_files_and_validates_manifest(self):
        source = make_plugin_source(self.source_root, "alpha_plugin")
        info = self.registry.install_plugin(source)
        self.assertEqual(info.name, "alpha_plugin")
        self.assertEqual(info.version, "1.0.0")
        self.assertEqual(info.state, PluginState.INSTALLED.value)
        target = self.root / "installed" / "alpha_plugin"
        self.assertTrue((target / "manifest.json").is_file())
        self.assertTrue((target / "plugin.py").is_file())
        self.assertTrue(source.is_dir(), "the source directory must not be moved")
        self.assertEqual(len(self.registry.list_plugins()), 1)
        self.assertEqual(self.registry.get_plugin_info("alpha_plugin").state,
                         PluginState.INSTALLED.value)
        self.assertEqual(self.registry.tool_registry.names(), [])

    def test_install_enable_registers_tools(self):
        source = make_plugin_source(self.source_root, "enabled_plugin")
        info = self.registry.install_plugin(source, enable=True)
        self.assertEqual(info.state, PluginState.ENABLED.value)
        self.assertEqual(info.tools, ["echo"])
        result = self.registry.tool_registry.call("echo", {"text": "hi"})
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.data, {"echo": "hi"})

    def test_invalid_manifest_does_not_copy(self):
        source = make_plugin_source(self.source_root, "broken_plugin")
        data = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        data["name"] = ""
        (source / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(PluginError):
            self.registry.install_plugin(source)
        self.assertFalse((self.root / "installed" / "broken_plugin").exists())

    def test_missing_dependency_detected(self):
        source = make_plugin_source(
            self.source_root, "app_plugin",
            dependencies={"base_plugin": ">=1.0,<2.0"},
        )
        with self.assertRaises(DependencyError) as caught:
            self.registry.install_plugin(source)
        self.assertIn("base_plugin", str(caught.exception))
        self.assertFalse((self.root / "installed" / "app_plugin").exists())

    def test_auto_install_dependency_from_source(self):
        base_source = make_plugin_source(self.source_root, "base_plugin",
                                         version="1.5.0", tool_name="base_echo")
        app_source = make_plugin_source(
            self.source_root, "app_plugin",
            dependencies={"base_plugin": ">=1.0,<2.0"},
            tool_name="app_echo",
        )
        info = self.registry.install_plugin(
            app_source, enable=True, auto_install_dependencies=True,
            dependency_sources={"base_plugin": base_source},
        )
        self.assertEqual(info.state, PluginState.ENABLED.value)
        self.assertEqual(self.registry.get_plugin_info("base_plugin").version, "1.5.0")
        self.assertEqual(self.registry.installed_versions(),
                         {"base_plugin": "1.5.0", "app_plugin": "1.0.0"})

    def test_incompatible_dependency_detected(self):
        base_source = make_plugin_source(self.source_root, "base_plugin",
                                         version="1.5.0")
        self.registry.install_plugin(base_source, enable=True)
        app_source = make_plugin_source(
            self.source_root, "app_plugin",
            dependencies={"base_plugin": ">=2.0"},
        )
        with self.assertRaises(DependencyError):
            self.registry.install_plugin(app_source)
        self.assertFalse((self.root / "installed" / "app_plugin").exists())

    def test_duplicate_install_requires_replace(self):
        source = make_plugin_source(self.source_root, "dupe_plugin")
        self.registry.install_plugin(source)
        with self.assertRaises(PluginError):
            self.registry.install_plugin(source)
        info = self.registry.install_plugin(source, replace=True, enable=True)
        self.assertEqual(info.state, PluginState.ENABLED.value)


# ---------------------------------------------------------------------------
# Enable / disable
# ---------------------------------------------------------------------------

class PluginEnableDisableTests(TempPluginCase):
    def test_enable_registers_and_disable_unregisters_tools(self):
        source = make_plugin_source(self.source_root, "toggle_plugin")
        info = self.registry.install_plugin(source, enable=False)
        self.assertEqual(info.state, PluginState.INSTALLED.value)
        self.assertEqual(info.tools, [])
        self.assertEqual(len(self.registry.tool_registry), 0)

        info = self.registry.enable_plugin("toggle_plugin")
        self.assertEqual(info.state, PluginState.ENABLED.value)
        self.assertEqual(info.tools, ["echo"])
        self.assertTrue(self.registry.tool_registry.contains("echo"))

        info = self.registry.disable_plugin("toggle_plugin")
        self.assertEqual(info.state, PluginState.DISABLED.value)
        self.assertEqual(info.tools, [])
        self.assertFalse(self.registry.tool_registry.contains("echo"))
        # disabling keeps the plugin files
        self.assertTrue((self.root / "installed" / "toggle_plugin" / "plugin.py").exists())

        info = self.registry.enable_plugin("toggle_plugin")
        self.assertEqual(info.state, PluginState.ENABLED.value)
        self.assertTrue(self.registry.tool_registry.contains("echo"))

    def test_enable_and_disable_are_idempotent(self):
        source = make_plugin_source(self.source_root, "idem_plugin")
        self.registry.install_plugin(source, enable=True)
        self.registry.enable_plugin("idem_plugin")
        self.assertEqual(self.registry.tool_registry.names(), ["echo"])
        self.registry.disable_plugin("idem_plugin")
        self.registry.disable_plugin("idem_plugin")
        self.assertEqual(self.registry.tool_registry.names(), [])

    def test_tool_argument_validation(self):
        source = make_plugin_source(self.source_root, "validation_plugin")
        self.registry.install_plugin(source, enable=True)
        bad = self.registry.tool_registry.call("echo", {})
        self.assertTrue(bad.is_error)
        self.assertIn("text", bad.text)
        good = self.registry.tool_registry.call("echo", {"text": 123})
        self.assertTrue(good.is_error)  # integer is not a string


# ---------------------------------------------------------------------------
# Dependency resolver
# ---------------------------------------------------------------------------

class DependencyTests(unittest.TestCase):
    def test_missing_dependency(self):
        manifest = PluginManifest("app", "1.0.0",
                                  dependencies={"base": ">=1.0"})
        check = check_plugin_dependencies(manifest, {})
        self.assertFalse(check.ok)
        self.assertEqual(check.missing, ["base"])
        self.assertTrue(check.issues)

    def test_incompatible_version(self):
        manifest = PluginManifest("app", "1.0.0",
                                  dependencies={"base": ">=2.0"})
        check = check_plugin_dependencies(manifest, {"base": "1.5.0"})
        self.assertFalse(check.ok)
        self.assertEqual(check.incompatible, ["base"])
        self.assertIn("1.5.0", check.issues[0])

    def test_version_conflict_between_plugins(self):
        first = PluginManifest("first", "1.0.0",
                               dependencies={"shared": ">=2.0"})
        second = PluginManifest("second", "1.0.0",
                                dependencies={"shared": "<2.0"})
        shared = PluginManifest("shared", "1.5.0")
        conflicts = check_version_conflict([first, second, shared])
        self.assertTrue(conflicts)
        self.assertIn("version conflict", conflicts[0].lower())

    def test_version_conflict_without_installed_dependency(self):
        first = PluginManifest("first", "1.0.0",
                               dependencies={"shared": ">=2.0"})
        second = PluginManifest("second", "1.0.0",
                                dependencies={"shared": "<2.0"})
        conflicts = check_version_conflict([first, second])
        self.assertTrue(conflicts)
        self.assertIn("shared", conflicts[0])

        compatible = PluginManifest("third", "1.0.0",
                                    dependencies={"shared": ">=1.0,<3.0"})
        fourth = PluginManifest("fourth", "1.0.0",
                                dependencies={"shared": ">=2.0,<2.5"})
        self.assertEqual(check_version_conflict([compatible, fourth]), [])

    def test_resolve_with_installer(self):
        manifest = PluginManifest("app", "1.0.0",
                                  dependencies={"base": ">=1.0,<2.0"})
        calls: list[tuple[str, str]] = []

        def installer(name: str, spec: str) -> str:
            calls.append((name, spec))
            return "1.5.0"

        resolution = resolve_dependencies(manifest, {}, auto_install=True,
                                          installer=installer)
        self.assertTrue(resolution.ok)
        self.assertEqual(calls, [("base", ">=1.0,<2.0")])
        self.assertEqual(resolution.installed, {"base": "1.5.0"})
        self.assertTrue(resolution.actions)

    def test_resolve_without_installer_reports(self):
        manifest = PluginManifest("app", "1.0.0",
                                  dependencies={"base": ">=1.0"})
        resolution = resolve_dependencies(manifest, {}, auto_install=True,
                                          installer=None)
        self.assertFalse(resolution.ok)
        self.assertTrue(any("installer" in issue for issue in resolution.issues))
        quiet = resolve_dependencies(manifest, {}, auto_install=False)
        self.assertFalse(quiet.ok)
        self.assertEqual(quiet.check.missing, ["base"])


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------

class PluginUninstallTests(TempPluginCase):
    def test_uninstall_removes_files_tools_and_record(self):
        source = make_plugin_source(self.source_root, "remove_plugin")
        self.registry.install_plugin(source, enable=True)
        record = self.registry.get_record("remove_plugin")
        module_name = record.module_name
        target = self.root / "installed" / "remove_plugin"
        self.assertTrue(target.exists())

        info = self.registry.uninstall_plugin("remove_plugin")
        self.assertEqual(info.state, PluginState.UNINSTALLED.value)
        self.assertEqual(info.tools, [])
        self.assertFalse(target.exists())
        self.assertFalse(self.registry.contains("remove_plugin"))
        self.assertEqual(len(self.registry.tool_registry), 0)
        self.assertNotIn(module_name, sys.modules)
        with self.assertRaises(RegistryError):
            self.registry.get_plugin_info("remove_plugin")
        self.assertEqual(self.registry.list_plugins(), [])

    def test_uninstall_keeps_plugin_dependency(self):
        base_source = make_plugin_source(self.source_root, "base_plugin",
                                         tool_name="base_echo")
        app_source = make_plugin_source(
            self.source_root, "app_plugin",
            dependencies={"base_plugin": ">=1.0"},
            tool_name="app_echo",
        )
        self.registry.install_plugin(
            app_source, enable=True, auto_install_dependencies=True,
            dependency_sources={"base_plugin": base_source},
        )
        self.registry.uninstall_plugin("app_plugin")
        self.assertTrue(self.registry.contains("base_plugin"))
        self.assertEqual(self.registry.get_plugin_info("base_plugin").state,
                         PluginState.ENABLED.value)


# ---------------------------------------------------------------------------
# BasePlugin / tool registry directly
# ---------------------------------------------------------------------------

class BasePluginTests(unittest.TestCase):
    def test_lifecycle_with_own_registry(self):
        class Demo(BasePlugin):
            def __init__(self):
                super().__init__(Manifest(
                    name="demo", version="1.0.0", description="demo",
                    entrypoint="plugin.py:Demo",
                ))
                self.add_tool(PluginTool(
                    "ping", "ping", {"type": "object"}, lambda: "pong"
                ))
                self.events: list[str] = []

            def on_install(self, context):
                self.events.append("install")

            def on_enable(self):
                self.events.append("enable")

            def on_disable(self):
                self.events.append("disable")

            def on_uninstall(self):
                self.events.append("uninstall")

        plugin = Demo()
        self.assertEqual(plugin.get_version(), "1.0.0")
        self.assertEqual(plugin.get_name(), "demo")
        plugin.install(PluginContext())
        plugin.enable()
        self.assertEqual(plugin.state, "enabled")
        self.assertTrue(plugin.enabled)
        self.assertEqual(plugin.call_tool("ping").text, "pong")
        plugin.disable()
        self.assertEqual(plugin.state, "disabled")
        self.assertFalse(plugin.enabled)
        plugin.enable()
        plugin.uninstall()
        self.assertEqual(plugin.state, "uninstalled")
        self.assertEqual(plugin.events, ["install", "enable", "disable",
                                         "enable", "disable", "uninstall"])

    def test_registry_duplicate_tool_names_rejected(self):
        registry = PluginToolRegistry()
        registry.register(PluginTool("same", "a", {}, lambda: 1), plugin_name="a")
        with self.assertRaises(PluginError):
            registry.register(PluginTool("same", "b", {}, lambda: 2), plugin_name="b")
        self.assertEqual(registry.names(), ["same"])


# ---------------------------------------------------------------------------
# Example plugins
# ---------------------------------------------------------------------------

class ExamplePluginTests(TempPluginCase):
    def test_example_plugin_tool_contracts(self):
        expected = {
            "browser_plugin": {"open_url", "click_link", "fill_form"},
            "wechat_plugin": {"find_contact", "send_message"},
            "excel_plugin": {"open_workbook", "read_cell"},
        }
        for index, (name, tools) in enumerate(expected.items()):
            registry = PluginRegistry(plugins_dir=self.root / f"installed_{index}")
            info = registry.install_plugin(EXAMPLES / name, enable=True)
            self.assertEqual(info.state, PluginState.ENABLED.value, name)
            self.assertEqual(set(info.tools), tools, name)
            specs = registry.tool_registry.specs()
            self.assertEqual({spec.name for spec in specs}, tools)
            for spec in specs:
                self.assertTrue(spec.description, spec.name)
                self.assertIn("properties", spec.parameters, spec.name)
            registry.uninstall_plugin(name)

    def test_excel_read_cell_against_real_workbook(self):
        try:
            import openpyxl
        except ImportError:  # pragma: no cover - environment-dependent
            self.skipTest("NOT VERIFIED: openpyxl is not installed")
        workbook_path = self.root / "book.xlsx"
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet["A1"] = "Hello"
        sheet["B2"] = 42
        workbook.save(workbook_path)

        registry = PluginRegistry(plugins_dir=self.root / "installed_excel")
        registry.install_plugin(EXAMPLES / "excel_plugin", enable=True)
        result = registry.tool_registry.call("read_cell", {
            "path": str(workbook_path), "sheet": "Data", "cell": "A1",
        })
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.data["value"], "Hello")
        result = registry.tool_registry.call("read_cell", {
            "path": str(workbook_path), "sheet": "Data", "cell": "B2",
        })
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.data["value"], 42)
        # open_workbook/Excel UI is intentionally NOT VERIFIED; it is not called.
        registry.uninstall_plugin("excel_plugin")

    @unittest.skip(
        "NOT VERIFIED: no live desktop browser environment; BrowserPlugin "
        "handlers were not executed against a real browser."
    )
    def test_browser_live_environment_not_verified(self):
        """Placeholder documenting the unverified live-browser path."""

    @unittest.skip(
        "NOT VERIFIED: WeChat desktop was not running in this environment; "
        "WeChatPlugin handlers were not executed against the real client."
    )
    def test_wechat_live_environment_not_verified(self):
        """Placeholder documenting the unverified live-WeChat path."""

    @unittest.skip(
        "NOT VERIFIED: no live Excel UI test; ExcelPlugin.open_workbook was "
        "not executed against a real Excel instance (read_cell is verified "
        "against a real .xlsx via openpyxl)."
    )
    def test_excel_ui_not_verified(self):
        """Placeholder documenting the unverified Excel-UI path."""

    def test_example_plugins_do_not_import_ai_sdks(self):
        forbidden = {"anthropic", "openai", "google", "mcp", "httpx"}
        for name in ("browser_plugin", "wechat_plugin", "excel_plugin"):
            path = EXAMPLES / name / "plugin.py"
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            roots: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    roots.add(node.module.split(".")[0])
            self.assertFalse(roots & forbidden, f"{name} imports {roots & forbidden}")


if __name__ == "__main__":
    unittest.main()
