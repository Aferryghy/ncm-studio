"""Render the NCM Studio waveform mark into a multi-resolution Windows .ico.

Usage: .venv/Scripts/python.exe scripts/make_app_icon.py
Requires Pillow (runtime dependency). Output: packaging/app.ico
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw


def render(master: int = 1024) -> Image.Image:
    """Draw at high resolution so small ICO entries remain crisp."""
    image = Image.new("RGBA", (master, master), (0, 0, 0, 0))
    # Diagonal deep-blue -> electric-blue gradient, painted inside a rounded square.
    grad = Image.new("RGBA", (master, master))
    pixels = grad.load()
    a, b = (16, 33, 75), (69, 107, 242)
    for y in range(master):
        for x in range(master):
            t = (x + y) / (2 * (master - 1))
            pixels[x, y] = (
                round(a[0] + (b[0] - a[0]) * t),
                round(a[1] + (b[1] - a[1]) * t),
                round(a[2] + (b[2] - a[2]) * t),
                255,
            )
    mask = Image.new("L", (master, master), 0)
    ImageDraw.Draw(mask).rounded_rectangle((42, 42, master - 43, master - 43), radius=232, fill=255)
    image.paste(grad, (0, 0), mask)

    draw = ImageDraw.Draw(image)
    # Four rounded waveform strokes mirroring the in-app mark.
    for fx, top, bottom in ((0.28125, 0.40625, 0.59375), (0.427083, 0.291667, 0.708333),
                            (0.572917, 0.354167, 0.645833), (0.71875, 0.239583, 0.760417)):
        x = round(master * fx)
        half = round(master * 0.036)
        draw.rounded_rectangle((x - half, round(master * top), x + half, round(master * bottom)), radius=half, fill=(255, 255, 255, 255))
    return image


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "packaging" / "app.ico"
    out.parent.mkdir(parents=True, exist_ok=True)
    master = render()
    # Pillow writes each requested size as an independently resized ICO frame.
    master.save(out, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"Wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
