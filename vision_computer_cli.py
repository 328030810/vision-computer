#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified ``vision-computer`` command-line interface.

The project historically shipped several scripts (``computer_server.py``,
``vision_agent.py``, ``macro_runner.py``, ``rule_runner.py``).  They remain the
canonical CLIs and keep every flag.  This module is a thin, lazily-importing
dispatcher so ``pip install vision-computer`` provides one obvious entry point:

``vision-computer serve``   MCP stdio / HTTP server (``computer_server``)
``vision-computer agent``   Claude vision agent (``vision_agent``)
``vision-computer macro``   Local macro replay (``macro_runner``)
``vision-computer rule``    Local rule loop (``rule_runner``)
``vision-computer tools``   Print the 18 tool definitions as JSON
``vision-computer doctor``  Print environment/dependency diagnostics
``vision-computer version`` Print the distribution version

Every subcommand forwards the remaining arguments unchanged, so
``vision-computer serve --help`` is exactly ``python computer_server.py --help``.
"""
from __future__ import annotations

import argparse
import importlib
import json
import platform
import sys
from typing import Any, Sequence

PROG = "vision-computer"

#: command -> (module, function, human description)
_DELEGATED = {
    "serve": ("computer_server", "main", "Run the MCP stdio or HTTP/REST server"),
    "agent": ("vision_agent", "main", "Run the Claude vision agent (needs ANTHROPIC_API_KEY)"),
    "macro": ("macro_runner", "main", "Replay a recorded JSON macro locally"),
    "rule": ("rule_runner", "main", "Run a reactive local rule file"),
}

_TOOL_FORMATS = ("mcp", "openai", "openai-responses", "anthropic", "gemini")
_OPTIONAL_IMPORTS = {
    "mss": "screen capture",
    "pyautogui": "pointer/keyboard input",
    "pyperclip": "clipboard (non-ASCII typing)",
    "PIL": "Pillow image processing",
    "numpy": "NumPy template matching fallback",
    "cv2": "OpenCV template matching (fast path)",
    "flask": "Flask (declared server dependency)",
    "anthropic": "Claude vision agent",
    "openai": "OpenAI agent example / model locator",
}


def _configure_streams() -> None:
    """Make Chinese output safe on Windows code pages and redirected pipes.

    The legacy CLIs print Chinese status text.  A packaged console script can
    inherit a cp1252 stdout when redirected, which raises UnicodeEncodeError.
    UTF-8 with replacement keeps the CLI usable everywhere; interactive
    Windows consoles already handle UTF-8.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - never fail because of a stream
                pass


def _version() -> str:
    from vision_computer.core.version import __version__

    return __version__


def _add_tools_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "format",
        nargs="?",
        default="mcp",
        choices=_TOOL_FORMATS,
        help="provider format (default: mcp)",
    )
    parser.add_argument("--read-only", action="store_true",
                        help="only include tools that never move the mouse/keyboard")
    parser.add_argument("--tools", metavar="LIST",
                        help="comma-separated tool allowlist (e.g. screenshot,click)")
    parser.add_argument("--strict", action="store_true",
                        help="strict JSON schema for the openai format")
    parser.add_argument("--coords", choices=("pixel", "norm1000"), default="pixel",
                        help="coordinate mode (default: pixel)")
    parser.add_argument("--templates", default="templates",
                        help="template directory (default: ./templates)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Vision Computer - pixel-level desktop automation: screenshots, "
            "template/OCR locators, macros, reactive rules, plugins and 18 "
            "model-independent MCP/HTTP tools."
        ),
        epilog=(
            "Run 'vision-computer <command> --help' for command-specific options. "
            "The classic scripts (python computer_server.py, vision_agent.py, "
            "macro_runner.py, rule_runner.py) keep working unchanged."
        ),
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"%(prog)s {_version()}"
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    serve = sub.add_parser(
        "serve",
        help=_DELEGATED["serve"][2],
        add_help=False,
        description="Arguments are forwarded to computer_server.py.",
    )
    serve.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    tools = sub.add_parser(
        "tools",
        help="Print the 18 tool definitions as JSON",
        description="Print the tool definitions in a provider format.",
    )
    _add_tools_arguments(tools)

    agent = sub.add_parser(
        "agent",
        help=_DELEGATED["agent"][2],
        add_help=False,
        description="Arguments are forwarded to vision_agent.py.",
    )
    agent.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    macro = sub.add_parser(
        "macro",
        help=_DELEGATED["macro"][2],
        add_help=False,
        description="Arguments are forwarded to macro_runner.py.",
    )
    macro.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    rule = sub.add_parser(
        "rule",
        help=_DELEGATED["rule"][2],
        add_help=False,
        description="Arguments are forwarded to rule_runner.py.",
    )
    rule.add_argument("args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)

    sub.add_parser("doctor", help="Print environment and dependency diagnostics")
    sub.add_parser("version", help="Print the distribution version")
    return parser


def _delegate(command: str, args: Sequence[str]) -> int:
    """Import the legacy CLI module and call its ``main`` with patched argv."""
    module_name, function_name, _ = _DELEGATED[command]
    if command == "agent":
        from importlib.util import find_spec

        if find_spec("anthropic") is None:
            print(
                f"{PROG}: the 'agent' command requires the optional Anthropic SDK.\n"
                '  Install it with: pip install "vision-computer[anthropic]"',
                file=sys.stderr,
            )
            return 1
    module = importlib.import_module(module_name)
    function = getattr(module, function_name)
    old_argv = sys.argv
    sys.argv = [f"{PROG} {command}", *args]
    try:
        result = function()
        return int(result) if isinstance(result, int) else 0
    finally:
        sys.argv = old_argv


def _tools_command(args: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{PROG} tools",
        description="Print the 18 tool definitions as JSON.",
    )
    _add_tools_arguments(parser)
    parsed = parser.parse_args(list(args))
    server_args = [
        "--list-tools",
        parsed.format,
        "--coords",
        parsed.coords,
        "--templates",
        parsed.templates,
    ]
    if parsed.read_only:
        server_args.append("--read-only")
    if parsed.tools:
        server_args.extend(["--tools", parsed.tools])
    if parsed.strict:
        server_args.append("--strict")
    from computer_server import main as server_main

    return server_main(server_args) or 0


def _doctor() -> int:
    from importlib.util import find_spec

    info: dict[str, Any] = {
        "version": _version(),
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "executable": sys.executable,
        "dependencies": {},
    }
    for module_name, purpose in _OPTIONAL_IMPORTS.items():
        info["dependencies"][module_name] = {
            "installed": find_spec(module_name) is not None,
            "purpose": purpose,
        }
    try:
        from vision_computer.computer.window import get_backend

        backend, reason = get_backend()
        info["window_backend"] = {
            "available": backend is not None,
            "name": getattr(backend, "name", None),
            "reason": reason,
        }
    except Exception as exc:  # noqa: BLE001 - diagnostics must never crash
        info["window_backend"] = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    _configure_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        parser.print_help()
        return 0
    command, rest = argv[0], argv[1:]
    if command in ("-h", "--help", "help"):
        parser.print_help()
        return 0
    if command in ("-V", "--version", "version"):
        print(f"{PROG} {_version()}")
        return 0
    if command == "doctor":
        return _doctor()
    if command == "tools":
        return _tools_command(rest)
    if command in _DELEGATED:
        return _delegate(command, rest)
    parser.print_usage(sys.stderr)
    print(f"{PROG}: unknown command {command!r}; "
          f"choose from {', '.join(sorted(set(_DELEGATED) | {'doctor', 'tools', 'version'}))}",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
