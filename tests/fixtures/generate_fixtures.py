#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate deterministic, real screenshots with known target bboxes.

The fixtures are ordinary PNG files drawn with Pillow — no mocks.  Run this
module directly (``python -m tests.fixtures.generate_fixtures``) or let the
tests call :func:`ensure_fixtures`.

Ground truth lives in ``expected.json``: each target's pixel bbox, the template
it corresponds to, and the scale of the scene.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

FIXTURES_DIR = Path(__file__).resolve().parent
EXPECTED_PATH = FIXTURES_DIR / "expected.json"
BACKGROUND = (245, 245, 245)

FONT_CANDIDATES = (
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/calibri.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if path.exists():
            return ImageFont.truetype(str(path), int(size))
    try:  # Pillow >= 10.1
        return ImageFont.load_default(size=int(size))
    except TypeError:  # pragma: no cover - very old Pillow
        return ImageFont.load_default()


def _clamp_box(box: tuple[float, float, float, float],
               size: tuple[int, int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return (max(0, int(round(x0))), max(0, int(round(y0))),
            min(size[0], int(round(x1))), min(size[1], int(round(y1))))


# ---------------------------------------------------------------------------
# Drawing primitives (sizes are pixels in the current scene)
# ---------------------------------------------------------------------------

def _draw_red_circle(draw: ImageDraw.ImageDraw, x: int, y: int, s: float) -> list[int]:
    size = max(8, int(round(60 * s)))
    draw.ellipse([x, y, x + size - 1, y + size - 1], fill=(220, 40, 40))
    return [x, y, x + size, y + size]


def _draw_blue_square(draw: ImageDraw.ImageDraw, x: int, y: int, s: float) -> list[int]:
    size = max(8, int(round(60 * s)))
    draw.rectangle([x, y, x + size - 1, y + size - 1], fill=(30, 80, 200))
    # A white inner glyph keeps the template non-uniform (NCC needs variance)
    # and makes the square look like a real UI icon.
    inset = max(2, int(round(size * 0.3)))
    draw.rectangle([x + inset, y + inset, x + size - 1 - inset, y + size - 1 - inset],
                   fill=(245, 245, 245))
    return [x, y, x + size, y + size]


def _draw_green_triangle(draw: ImageDraw.ImageDraw, x: int, y: int, s: float) -> list[int]:
    width = max(12, int(round(120 * s)))
    height = max(8, int(round(60 * s)))
    draw.polygon([(x + width // 2, y), (x + width - 1, y + height - 1), (x, y + height - 1)],
                 fill=(40, 160, 80))
    return [x, y, x + width, y + height]


def _draw_settings(draw: ImageDraw.ImageDraw, x: int, y: int, s: float,
                   canvas: tuple[int, int]) -> dict[str, Any]:
    font = _font(max(10, int(round(28 * s))))
    text = "Settings"
    draw.text((x, y), text, font=font, fill=(30, 30, 30))
    glyph = draw.textbbox((x, y), text, font=font)
    pad = max(3, int(round(6 * s)))
    crop = _clamp_box((glyph[0] - pad, glyph[1] - pad, glyph[2] + pad, glyph[3] + pad), canvas)
    return {"text": text, "glyph_bbox": list(glyph), "crop": list(crop), "font_size": int(round(28 * s))}


def _draw_ok_button(draw: ImageDraw.ImageDraw, x: int, y: int, s: float) -> list[int]:
    width = max(20, int(round(100 * s)))
    height = max(14, int(round(55 * s)))
    draw.rounded_rectangle([x, y, x + width - 1, y + height - 1], radius=max(2, int(round(8 * s))),
                           fill=(255, 255, 255), outline=(60, 60, 60),
                           width=max(1, int(round(2 * s))))
    font = _font(max(8, int(round(24 * s))))
    label = "OK"
    box = draw.textbbox((0, 0), label, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    draw.text((x + (width - tw) / 2 - box[0], y + (height - th) / 2 - box[1]),
              label, font=font, fill=(20, 20, 20))
    return [x, y, x + width, y + height]


def _decorations(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    """A few non-target UI shapes, deliberately away from the targets."""
    draw.rectangle([width - 120, 20, width - 20, 40], fill=(200, 200, 205))
    draw.rectangle([width - 120, 52, width - 60, 72], fill=(215, 215, 220))
    draw.line([20, height - 30, width - 20, height - 30], fill=(210, 210, 215), width=2)


def _new_scene(size: tuple[int, int]) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", size, BACKGROUND)
    return image, ImageDraw.Draw(image)


# ---------------------------------------------------------------------------
# Scene definitions
# ---------------------------------------------------------------------------

def _scene_targets(size: tuple[int, int], scale: float, positions: dict[str, tuple[int, int]],
                   *, include_text: bool = True, include_button: bool = True,
                   duplicate_square: bool = False) -> dict[str, Any]:
    image, draw = _new_scene(size)
    targets: dict[str, Any] = {}
    x, y = positions["red_circle"]
    targets["red_circle"] = {"bbox": _draw_red_circle(draw, x, y, scale), "present": True}
    x, y = positions["blue_square"]
    targets["blue_square"] = {"bbox": _draw_blue_square(draw, x, y, scale), "present": True}
    if duplicate_square:
        x2, y2 = positions["blue_square_2"]
        second = _draw_blue_square(draw, x2, y2, scale)
        targets["blue_square"]["duplicates"] = [second]
    x, y = positions["green_triangle"]
    targets["green_triangle"] = {"bbox": _draw_green_triangle(draw, x, y, scale), "present": True}
    if include_text:
        x, y = positions["settings"]
        info = _draw_settings(draw, x, y, scale, size)
        info["present"] = True
        targets["settings_text"] = info
    if include_button:
        x, y = positions["ok_button"]
        targets["ok_button"] = {"bbox": _draw_ok_button(draw, x, y, scale), "present": True}
    _decorations(draw, size[0], size[1])
    return {"image": image, "targets": targets}


def _negative_scene(size: tuple[int, int]) -> Image.Image:
    image, draw = _new_scene(size)
    draw.ellipse([80, 80, 180, 180], fill=(230, 190, 30))          # yellow, not the red target
    draw.rectangle([300, 90, 380, 170], fill=(90, 90, 90))          # grey, not blue
    draw.text((80, 320), "Home", font=_font(28), fill=(30, 30, 30))
    draw.rectangle([420, 300, 520, 355], outline=(30, 30, 30), width=2)  # empty button
    _decorations(draw, size[0], size[1])
    return image


def _text_scene(size: tuple[int, int]) -> tuple[Image.Image, dict[str, Any]]:
    image, draw = _new_scene(size)
    font = _font(48)
    records: dict[str, Any] = {}
    positions = [(100, 70), (560, 340)]
    boxes = []
    for x, y in positions:
        draw.text((x, y), "Settings", font=font, fill=(20, 20, 20))
        boxes.append(list(draw.textbbox((x, y), "Settings", font=font)))
    records["Settings"] = {"present": True, "bboxes": boxes, "glyph_bboxes": boxes}
    draw.text((100, 255), "Cancel", font=font, fill=(20, 20, 20))
    records["Cancel"] = {"present": True,
                         "bboxes": [list(draw.textbbox((100, 255), "Cancel", font=font))]}
    draw.text((560, 80), "File", font=_font(32), fill=(60, 60, 60))
    draw.text((560, 140), "Edit", font=_font(32), fill=(60, 60, 60))
    draw.rectangle([80, 50, 460, 150], outline=(160, 160, 160), width=2)
    return image, records


def generate() -> dict[str, Any]:
    """(Re)generate every fixture PNG and ``expected.json``."""
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    scenes: dict[str, Any] = {}
    templates: dict[str, Any] = {}

    scene_specs = [
        ("scene_a_640x480.png", (640, 480), 1.0, {
            "red_circle": (80, 80), "blue_square": (300, 70),
            "green_triangle": (410, 80), "settings": (80, 320),
            "ok_button": (420, 300),
        }, {}),
        ("scene_b_1280x720.png", (1280, 720), 1.25, {
            "red_circle": (240, 160), "blue_square": (700, 140),
            "green_triangle": (950, 160), "settings": (180, 520),
            "ok_button": (850, 480),
        }, {}),
        ("scene_c_1920x1080.png", (1920, 1080), 1.5, {
            "red_circle": (420, 240), "blue_square": (1050, 220),
            "green_triangle": (1450, 240), "settings": (280, 780),
            "ok_button": (1300, 720),
        }, {}),
        ("scene_d_1280x720_native.png", (1280, 720), 1.0, {
            "red_circle": (200, 160), "blue_square": (700, 140),
            "green_triangle": (900, 160), "settings": (200, 500),
            "ok_button": (900, 480),
        }, {}),
        ("scene_e_640x480_scaled075.png", (640, 480), 0.75, {
            "red_circle": (120, 120), "blue_square": (380, 100),
            "green_triangle": (250, 250), "settings": (100, 360),
            "ok_button": (460, 320),
        }, {}),
        ("duplicate_scene_640x480.png", (640, 480), 1.0, {
            "red_circle": (80, 80), "blue_square": (100, 200),
            "blue_square_2": (400, 300), "green_triangle": (450, 80),
            "settings": (80, 400), "ok_button": (440, 400),
        }, {"duplicate_square": True}),
    ]

    for filename, size, scale, positions, options in scene_specs:
        payload = _scene_targets(size, scale, positions, **options)
        payload["image"].save(FIXTURES_DIR / filename)
        scenes[filename] = {"size": list(size), "scale": scale,
                            "kind": "ui_scene", "targets": payload["targets"]}

    negative = _negative_scene((640, 480))
    negative.save(FIXTURES_DIR / "negative_scene_640x480.png")
    scenes["negative_scene_640x480.png"] = {
        "size": [640, 480], "scale": 1.0, "kind": "negative", "targets": {},
    }

    text_image, text_records = _text_scene((900, 500))
    text_image.save(FIXTURES_DIR / "text_scene_900x500.png")
    scenes["text_scene_900x500.png"] = {
        "size": [900, 500], "scale": 1.0, "kind": "text", "targets": {},
        "ocr_targets": text_records,
    }

    # Templates are exact crops of scene_a (the 1.0-scale reference scene).
    source = Image.open(FIXTURES_DIR / "scene_a_640x480.png").convert("RGB")
    target_info = scenes["scene_a_640x480.png"]["targets"]
    template_specs = {
        "red_circle": target_info["red_circle"]["bbox"],
        "blue_square": target_info["blue_square"]["bbox"],
        "green_triangle": target_info["green_triangle"]["bbox"],
        "settings": target_info["settings_text"]["crop"],
        "ok_button": target_info["ok_button"]["bbox"],
    }
    for name, box in template_specs.items():
        crop = source.crop(tuple(int(v) for v in box))
        filename = f"template_{name}.png"
        crop.save(FIXTURES_DIR / filename)
        templates[name] = {"file": filename, "size": [crop.width, crop.height],
                           "crop": [int(v) for v in box],
                           "source_scene": "scene_a_640x480.png"}

    expected = {
        "version": 1,
        "generated_by": "tests/fixtures/generate_fixtures.py",
        "background": list(BACKGROUND),
        "templates": templates,
        "scenes": scenes,
        "benchmark_scenes": {
            "640x480": {"scene": "scene_a_640x480.png", "target": "red_circle"},
            "1280x720": {"scene": "scene_b_1280x720.png", "target": "red_circle"},
            "1920x1080": {"scene": "scene_c_1920x1080.png", "target": "red_circle"},
        },
    }
    EXPECTED_PATH.write_text(json.dumps(expected, indent=2), encoding="utf-8")
    return expected


def ensure_fixtures(*, force: bool = False) -> dict[str, Any]:
    """Generate fixtures when missing; return ``expected.json`` contents."""
    if EXPECTED_PATH.exists() and not force:
        try:
            payload = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}
        if payload.get("version") == 1:
            missing = []
            for name, info in payload.get("templates", {}).items():
                if not (FIXTURES_DIR / info["file"]).exists():
                    missing.append(info["file"])
            for filename in payload.get("scenes", {}):
                if not (FIXTURES_DIR / filename).exists():
                    missing.append(filename)
            if not missing:
                return payload
    return generate()


if __name__ == "__main__":
    data = generate()
    print(f"generated {len(data['scenes'])} screenshots and {len(data['templates'])} templates "
          f"in {FIXTURES_DIR}")
