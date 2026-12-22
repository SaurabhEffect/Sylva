"""Generate Sylva app icons in ``src-tauri/icons/``. Requires Pillow."""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 1024
OUT = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"

FOREST_TOP = (22, 101, 52)
FOREST_BOTTOM = (6, 51, 30)
LEAF = (220, 252, 231)
BARS = (21, 94, 56)


def gradient(size: int) -> Image.Image:
    """A soft top-to-bottom green."""
    base = Image.new("RGB", (size, size), FOREST_TOP)
    pixels = base.load()
    for y in range(size):
        t = y / (size - 1)
        colour = tuple(round(FOREST_TOP[i] + (FOREST_BOTTOM[i] - FOREST_TOP[i]) * t) for i in range(3))
        for x in range(size):
            pixels[x, y] = colour
    return base


def _lens(size: int, half_length: float, half_width: float):
    """The outline of a leaf lying along the x axis: y_top(x), as a function of x (all in canvas units)."""
    radius = (half_length**2 + half_width**2) / (2 * half_width)
    offset = radius - half_width

    def top(x: float) -> float:
        return max(0.0, math.sqrt(max(radius**2 - x**2, 0.0)) - offset)

    return top


def draw_leaf_layer(size: int) -> Image.Image:
    """Leaf, stem and audio bars, drawn lying flat and then turned so the tip points to the upper right."""
    scale = 4
    big = size * scale
    half_length, half_width = 0.42 * big, 0.185 * big
    top = _lens(big, half_length, half_width)
    cx = cy = big / 2
    leaf = Image.new("L", (big, big), 0)
    leaf_pixels = ImageDraw.Draw(leaf)
    for column in range(int(cx - half_length), int(cx + half_length) + 1):
        reach = top(column - cx)
        if reach > 0:
            leaf_pixels.line([column, cy - reach, column, cy + reach], fill=255)
    layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    layer.paste(Image.new("RGBA", (big, big), LEAF + (255,)), (0, 0), leaf)
    draw = ImageDraw.Draw(layer)
    stem_width = 0.034 * big
    draw.rounded_rectangle(
        [cx - half_length - 0.10 * big, cy - stem_width / 2, cx - half_length + 0.06 * big, cy + stem_width / 2],
        radius=stem_width / 2,
        fill=LEAF + (255,),
    )
    shares = [0.46, 0.78, 0.60, 0.84, 0.50]
    positions = [-0.56, -0.28, 0.0, 0.28, 0.56]
    bar_width = 0.052 * big
    for position, share in zip(positions, shares, strict=True):
        x = cx + position * half_length
        reach = top(x - cx) * share
        draw.rounded_rectangle(
            [x - bar_width / 2, cy - reach, x + bar_width / 2, cy + reach], radius=bar_width / 2, fill=BARS + (255,)
        )

    layer = layer.rotate(40, resample=Image.BICUBIC, center=(cx, cy))
    shifted = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    shifted.paste(layer, (int(0.035 * big), int(0.03 * big)))
    return shifted.resize((size, size), Image.LANCZOS)


def rounded_square(size: int, radius_ratio: float = 0.225) -> Image.Image:
    scale = 4
    big = size * scale
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, big - 1, big - 1], radius=int(big * radius_ratio), fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def draw_icon(size: int = SIZE) -> Image.Image:
    background = gradient(size).convert("RGBA")
    background.alpha_composite(draw_leaf_layer(size))
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    icon.paste(background, (0, 0), rounded_square(size))
    return icon


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    master = draw_icon()
    sizes = {"32x32.png": 32, "128x128.png": 128, "128x128@2x.png": 256, "icon.png": 512}
    for name, pixels in sizes.items():
        master.resize((pixels, pixels), Image.LANCZOS).save(OUT / name, optimize=True)
    ico_sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
    master.resize((256, 256), Image.LANCZOS).save(OUT / "icon.ico", sizes=ico_sizes)
    master.save(OUT / "icon.icns")
    print("wrote", ", ".join(sorted(path.name for path in OUT.iterdir())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
