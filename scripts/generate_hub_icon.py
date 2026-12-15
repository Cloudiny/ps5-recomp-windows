#!/usr/bin/env python3
# ps5-recomp-windows — Generate procedural high-res collector icon for PS5RecompHub.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate assets/hub-icon.png (512x512) using Pillow (zero copyrighted imagery)."""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "hub-icon.png"


def generate_icon(out_path: Path = OUT, size: int = 512) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded obsidian collector badge
    pad = int(size * 0.05)
    radius = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, size - pad, size - pad], radius=radius, fill=255)

    bg = Image.new("RGBA", (size, size), (7, 11, 20, 255))
    px = bg.load()
    cx, cy = size * 0.5, size * 0.42
    for y in range(size):
        for x in range(size):
            dx = (x - cx) / (size * 0.55)
            dy = (y - cy) / (size * 0.55)
            d = math.sqrt(dx * dx + dy * dy)
            glow = max(0.0, 1.0 - d) ** 2.0
            r = int(8 + 26 * glow + 16 * max(0.0, (x / size) - 0.5) * glow)
            g = int(13 + 78 * glow)
            b = int(26 + 185 * glow)
            px[x, y] = (min(255, r), min(255, g), min(255, b), 255)

    img.paste(bg, (0, 0), mask)

    # Soft cobalt/gold inner halo
    halo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse([size * 0.18, size * 0.16, size * 0.82, size * 0.80], outline=(245, 197, 66, 170), width=10)
    halo = halo.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, halo)
    draw = ImageDraw.Draw(img)

    # Crisp dual geometric rings + diamond emblem (hub / prism motif)
    c = size // 2
    r1 = int(size * 0.31)
    r2 = int(size * 0.23)
    draw.ellipse([c - r1, c - r1, c + r1, c + r1], outline=(245, 197, 66, 225), width=6)
    draw.ellipse([c - r2, c - r2, c + r2, c + r2], outline=(90, 175, 255, 210), width=4)

    # Centered faceted diamond prism
    dp = int(size * 0.19)
    diamond = [(c, c - dp), (c + dp, c), (c, c + dp), (c - dp, c)]
    draw.polygon(diamond, fill=(14, 34, 72, 235), outline=(245, 215, 110, 245))
    inner_dp = int(size * 0.10)
    inner = [(c, c - inner_dp), (c + inner_dp, c), (c, c + inner_dp), (c - inner_dp, c)]
    draw.polygon(inner, fill=(45, 140, 255, 240), outline=(255, 255, 255, 230))

    # Outer metallic border
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        outline=(245, 197, 66, 215),
        width=8,
    )

    img.save(out_path, format="PNG")
    return out_path


if __name__ == "__main__":
    p = generate_icon()
    print(p)
