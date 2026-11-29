"""Build the application icon files from the artwork in assets/icon_source.png.

Writes assets/icon.png (1024 px), assets/icon.ico (16-256 px, embedded in the exe) and
src/youtube_factory/resources/icon.png (256 px, window icon).

The artwork may come with dark corners instead of transparency, so the rounded-square
shape is cut out here with a smooth mask.

Usage: python scripts/make_icon.py
Requires: pip install pillow
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SIZE = 1024
SCALE = 4  # supersampling for the smooth mask edge
CORNER = 0.225  # corner radius as a share of the side, like Windows 11 / iOS icons
INSET = 0.006  # trims the last dark pixels at the tile edge


def rounded_mask(size: int) -> Image.Image:
    s = size * SCALE
    mask = Image.new("L", (s, s), 0)
    inset = int(s * INSET)
    ImageDraw.Draw(mask).rounded_rectangle(
        (inset, inset, s - 1 - inset, s - 1 - inset), radius=int(s * CORNER), fill=255
    )
    return mask.resize((size, size), Image.LANCZOS)


def build() -> Image.Image:
    src = Image.open(ROOT / "assets" / "icon_source.png").convert("RGBA")
    # The artwork has a dark margin around the lit tile; crop to the tile itself.
    lit = src.convert("L").point(lambda v: 255 if v > 30 else 0)
    left, top, right, bottom = lit.getbbox() or (0, 0, *src.size)
    side = max(right - left, bottom - top)
    cx, cy = (left + right) // 2, (top + bottom) // 2
    box = (cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side)
    art = src.crop(box).resize((SIZE, SIZE), Image.LANCZOS)
    art.putalpha(rounded_mask(SIZE))
    return art


def main() -> None:
    icon = build()
    resources = ROOT / "src" / "youtube_factory" / "resources"
    resources.mkdir(parents=True, exist_ok=True)
    icon.save(ROOT / "assets" / "icon.png")
    icon.resize((256, 256), Image.LANCZOS).save(resources / "icon.png")
    icon.save(
        ROOT / "assets" / "icon.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print("Icon files written")


if __name__ == "__main__":
    main()
