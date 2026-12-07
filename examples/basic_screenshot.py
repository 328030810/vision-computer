#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Take one screenshot and save it to disk.

Usage:
    python examples/basic_screenshot.py
    python examples/basic_screenshot.py --out screen.png --max-edge 1600
    python examples/basic_screenshot.py --backend windows --region 0,0,800,600

The script uses the real Computer Engine. It needs an interactive desktop
session; headless/session-0 environments reject BitBlt/ImageGrab and the
engine reports the real errors instead of fabricating a capture.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow running directly from a source checkout without installing the package.
_ROOT = Path(__file__).resolve().parents[1]
if (_ROOT / "computer").is_dir() and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from vision_computer.computer import get_computer
from vision_computer.core.errors import ComputerConnectionError, ComputerError


def _parse_region(text: str | None):
    if not text:
        return None
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--region must be x0,y0,x1,y1")
    try:
        return tuple(float(p) for p in parts)  # type: ignore[return-value]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--region values must be numbers") from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Capture the screen with Vision Computer.")
    parser.add_argument("--out", default="screenshot.png",
                        help="output image path (default: screenshot.png)")
    parser.add_argument("--backend", default=None,
                        help="auto | windows | macos | linux (default: auto-detect)")
    parser.add_argument("--max-edge", type=int, default=0,
                        help="downscale the longest edge to this size (0 = backend default)")
    parser.add_argument("--region", type=_parse_region, default=None,
                        help="capture region x0,y0,x1,y1 in screen pixels")
    parser.add_argument("--json", action="store_true", help="print JSON metadata")
    args = parser.parse_args(argv)

    kwargs = {}
    if args.max_edge:
        kwargs["max_edge"] = args.max_edge

    try:
        with get_computer(args.backend, **kwargs) as computer:
            shot = computer.get_screenshot(region=args.region, save_path=args.out)
    except (ComputerConnectionError, ComputerError) as exc:
        print(f"screenshot failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - example CLI boundary
        print(f"unexpected error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    payload = {
        "file": str(Path(args.out).resolve()),
        "width": shot.width,
        "height": shot.height,
        "version": shot.version,
        "captured_at": shot.captured_at,
        "capture_backend": shot.metadata.get("capture_backend"),
        "dpi_scale": shot.metadata.get("dpi_scale"),
        "screen_size": shot.metadata.get("screen_size"),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"saved {payload['file']} ({shot.width}x{shot.height}, "
              f"backend={payload['capture_backend']}, version={shot.version})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
