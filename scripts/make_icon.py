"""Draw the integration's brand icon: a speech bubble with a wing.

An original mark, not the Hermes Agent logo. Needs Pillow (installed with Home Assistant):

    python scripts/make_icon.py

Writes brand/icon.png (256 px) and brand/icon@2x.png (512 px) in the integration directory. Home Assistant
serves a custom integration's brand images from there and falls back to icon.png for the other variants.
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "custom_components" / "hermes_conversation" / "brand"
SIZE = 2048  # drawn large, then scaled down for smooth edges
BUBBLE = (79, 70, 229, 255)  # indigo, readable on light and dark backgrounds
WING = (255, 255, 255, 255)


def feather(length: float, width: float, angle: float, root: tuple[float, float]) -> Image.Image:
    """One feather: a leaf shape with its root at ``root``, pointing ``angle`` degrees above the x axis."""
    layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    points = []
    steps = 60
    for i in range(steps + 1):  # upper edge, root to tip
        t = i / steps
        points.append((t * length, -width * math.sin(math.pi * t) ** 0.8 * (1 - 0.35 * t)))
    for i in range(steps, -1, -1):  # lower edge, flatter
        t = i / steps
        points.append((t * length, width * 0.45 * math.sin(math.pi * t)))
    cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    turned = [(root[0] + x * cos + y * sin, root[1] - x * sin + y * cos) for x, y in points]
    # The outline in the bubble's colour keeps overlapping feathers apart.
    ImageDraw.Draw(layer).polygon(turned, fill=WING, outline=BUBBLE, width=round(SIZE * 0.012))
    return layer


def draw() -> Image.Image:
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    s = SIZE / 100
    pen.rounded_rectangle((6 * s, 10 * s, 94 * s, 76 * s), radius=20 * s, fill=BUBBLE)
    pen.polygon([(22 * s, 70 * s), (20 * s, 94 * s), (46 * s, 74 * s)], fill=BUBBLE)  # the bubble's tail
    root = (19 * s, 58 * s)
    # Longest and flattest first; each shorter feather lies on top of the one before.
    for length, width, angle in ((68, 9, 2), (59, 9, 20), (48, 9, 38), (35, 9, 57)):
        image.alpha_composite(feather(length * s, width * s, angle, root))
    return image


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    image = draw()
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        image.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)
        print(f"wrote {OUT / name}")


if __name__ == "__main__":
    main()
