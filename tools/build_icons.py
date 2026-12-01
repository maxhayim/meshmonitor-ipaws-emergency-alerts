#!/usr/bin/env python3
"""Generate the raster icon assets from the SVG master (docs/assets/logo.svg).

The SVG is the editable source. This tool rasterizes it once at 2048 px and
derives every other asset from that render, so all files share one design:

    docs/assets/logo.png      2048 x 2048, transparent rounded corners
    docs/assets/icon-512.png  512 x 512
    docs/assets/icon-192.png  192 x 192
    docs/assets/favicon.ico   16, 32, 48, 64 px

Rasterizer, in order of preference:
  1. rsvg-convert (librsvg)            - Linux / Homebrew
  2. qlmanage (QuickLook, WebKit)      - macOS built-in
  3. --png <file>: an existing 2048 px render of logo.svg

QuickLook paints a white background, so the rounded-square tile mask
(x=16, y=16, 992 x 992, rx=220 in SVG units) is re-applied here to make the
corners transparent.

Needs Pillow (developer tool only; the MeshMonitor script has no dependencies):
    python3 -m pip install pillow
    python3 tools/build_icons.py
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "docs", "assets")
SVG = os.path.join(ASSETS, "logo.svg")
MASTER = 2048
SCALE = MASTER / 1024.0


def rasterize(svg: str, out_png: str) -> None:
    if shutil.which("rsvg-convert"):
        subprocess.run(["rsvg-convert", "-w", str(MASTER), "-h", str(MASTER), "-o", out_png, svg], check=True)
        return
    if shutil.which("qlmanage"):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["qlmanage", "-t", "-s", str(MASTER), "-o", d, svg], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            produced = os.path.join(d, os.path.basename(svg) + ".png")
            shutil.copyfile(produced, out_png)
        return
    sys.exit("No SVG rasterizer found (install librsvg, or pass --png <2048px render>)")


def tile_mask(size: int) -> Image.Image:
    """Rounded-square tile from logo.svg, supersampled 4x for smooth edges."""
    ss = 4
    big = Image.new("L", (size * ss, size * ss), 0)
    k = size * ss / 1024.0
    ImageDraw.Draw(big).rounded_rectangle(
        [16 * k, 16 * k, (16 + 992) * k - 1, (16 + 992) * k - 1], radius=220 * k, fill=255)
    return big.resize((size, size), Image.LANCZOS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--png", help="use an existing 2048 px render of logo.svg instead of rasterizing")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as d:
        render = args.png or os.path.join(d, "render.png")
        if not args.png:
            rasterize(SVG, render)
        img = Image.open(render).convert("RGBA")
    if img.size != (MASTER, MASTER):
        img = img.resize((MASTER, MASTER), Image.LANCZOS)
    img.putalpha(tile_mask(MASTER))

    img.save(os.path.join(ASSETS, "logo.png"), optimize=True)
    for size in (512, 192):
        img.resize((size, size), Image.LANCZOS).save(os.path.join(ASSETS, f"icon-{size}.png"), optimize=True)
    img.resize((256, 256), Image.LANCZOS).save(
        os.path.join(ASSETS, "favicon.ico"), sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    for name in ("logo.png", "icon-512.png", "icon-192.png", "favicon.ico"):
        p = os.path.join(ASSETS, name)
        print(f"{name:14s} {os.path.getsize(p):>9,d} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
