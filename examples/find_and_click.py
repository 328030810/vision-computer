#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Locate a template on screen and click its center.

Usage:
    python examples/find_and_click.py templates/login_button.png
    python examples/find_and_click.py login_button --templates templates --threshold 0.9
    python examples/find_and_click.py ok.png --dry-run

Resolution order for TEMPLATE:
    1. an existing file path (absolute or relative to the current directory),
    2. a bare name inside --templates (``login_button`` or ``login_button.png``).

The locator runs real template matching (OpenCV when installed, NumPy
otherwise). The click goes through the real Computer Engine. Use --dry-run to
locate without clicking.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running directly from a source checkout without installing the package.
_ROOT = Path(__file__).resolve().parents[1]
if (_ROOT / "computer").is_dir() and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from vision_computer.computer import get_computer
from vision_computer.core.errors import (
    ComputerConnectionError,
    ComputerError,
    LocatorError,
    MatchError,
)
from vision_computer.locator.image_locator import ImageLocator


def _resolve_template(name: str, template_dir: str) -> str:
    path = Path(name)
    if path.exists():
        return str(path)
    candidate = Path(template_dir) / (name if name.lower().endswith(".png") else f"{name}.png")
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError(
        f"template not found: {name!r} (also tried {candidate})"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Find a template on screen and click its center."
    )
    parser.add_argument("template", help="template file or bare template name")
    parser.add_argument("--templates", default="templates",
                        help="template directory (default: templates)")
    parser.add_argument("--threshold", type=float, default=0.85,
                        help="minimum confidence 0..1 (default: 0.85)")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="seconds to wait for the template (0 = single shot)")
    parser.add_argument("--button", choices=("left", "right", "middle"), default="left")
    parser.add_argument("--count", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--backend", default=None,
                        help="auto | windows | macos | linux (default: auto-detect)")
    parser.add_argument("--dry-run", action="store_true",
                        help="locate but do not click")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    template_path = _resolve_template(args.template, args.templates)
    locator = ImageLocator(args.templates)

    try:
        with get_computer(args.backend, dry_run=args.dry_run) as computer:
            if args.timeout > 0:
                wait = locator.wait_until(
                    computer.get_screenshot,
                    template_path,
                    timeout=args.timeout,
                    threshold=args.threshold,
                    poll=0.1,
                )
                result = wait.result
                attempts = wait.attempts
            else:
                shot = computer.get_screenshot()
                result = locator.locate(shot, template_path, threshold=args.threshold)
                attempts = 1

            if not result.found:
                print(
                    f"template not found: {template_path} "
                    f"(best confidence={result.confidence:.4f}, attempts={attempts})",
                    file=sys.stderr,
                )
                return 1

            center = result.center
            clicked = False
            if not args.dry_run:
                outcome = computer.click(
                    center[0], center[1], button=args.button, count=args.count
                )
                clicked = bool(outcome.ok)
                if not outcome.ok:
                    print(f"click failed: {outcome.error}", file=sys.stderr)
                    return 1
    except (FileNotFoundError, MatchError, LocatorError) as exc:
        print(f"locator error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except (ComputerConnectionError, ComputerError) as exc:
        print(f"computer error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - example CLI boundary
        print(f"unexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    payload = {
        "template": template_path,
        "found": result.found,
        "confidence": round(result.confidence, 4),
        "center": [round(center[0], 2), round(center[1], 2)],
        "bbox": result.bbox.to_dict(),
        "attempts": attempts,
        "dry_run": args.dry_run,
        "clicked": clicked,
    }
    if args.json:
        import json
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"found {args.template!r} at ({center[0]:.0f}, {center[1]:.0f}) "
            f"confidence={result.confidence:.3f} "
            f"{'(dry-run: not clicked)' if args.dry_run else '(clicked)'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
