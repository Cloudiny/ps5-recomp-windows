# ps5-recomp-windows — Single-image unified 24-bit RGB PS5 artwork compositor.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate 24-bit RGB PS5 title artwork (icon0.png, pic0.png, pic1.png) from a single cover."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PIL import Image, ImageEnhance, ImageFilter, UnidentifiedImageError

from hub import data_home, urlopen_tls
from hub.bc7_dds import PS5_HOME_DDS_SIZE, encode_image_to_bc7_dds
from hub.catalog import set_custom_cover

if TYPE_CHECKING:
    from PyQt6.QtGui import QPixmap

ARTWORK_SPECS: dict[str, tuple[int, int]] = {
    "icon0.png": (512, 512),
    "pic0.png": (1920, 1080),
    "pic1.png": (1920, 1080),
}
HUB_CARD_SIZE: tuple[int, int] = (600, 900)
HUB_CARD_FILENAME = "hub_card.png"
SOURCE_COVER_FILENAME = "source_cover.png"

OBSIDIAN_BG_RGB: tuple[int, int, int] = (7, 11, 20)  # #070b14
_OBSIDIAN_BG_RGBA: tuple[int, int, int, int] = (*OBSIDIAN_BG_RGB, 255)
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")


@dataclass
class CoverFrameOptions:
    """Single-image framing controls (pan/zoom, zero logo overlay fields)."""

    fit_mode: Literal["cover", "contain"] = "cover"
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0

    def clamped(self) -> CoverFrameOptions:
        """Return a copy with ``fit_mode``, ``zoom``, and offsets clamped to valid bounds."""
        mode: Literal["cover", "contain"] = (
            "contain" if str(self.fit_mode).strip().lower() == "contain" else "cover"
        )
        return CoverFrameOptions(
            fit_mode=mode,
            zoom=max(1.0, min(3.0, float(self.zoom))),
            offset_x=max(-1.0, min(1.0, float(self.offset_x))),
            offset_y=max(-1.0, min(1.0, float(self.offset_y))),
        )


def staged_artwork_dir(port_id: str) -> Path:
    """Return the Hub's staged PS5 artwork directory for *port_id*."""
    return data_home() / "artwork" / port_id


def source_cover_path(port_id: str) -> Path | None:
    """Return the preserved uncropped source cover for *port_id* if present."""
    p = staged_artwork_dir(port_id) / SOURCE_COVER_FILENAME
    return p if p.is_file() else None


def fetch_cover_from_url(
    url: str,
    port_id: str,
    *,
    timeout: float = 20.0,
    max_bytes: int = 25 * 1024 * 1024,
) -> Path:
    """Download a cover image from an ``http://``/``https://`` URL, validate via Pillow, and save locally."""
    raw_url = str(url or "").strip()
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Only http:// and https:// image URLs are supported: {raw_url!r}")

    req = urllib.request.Request(
        raw_url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) PS5RecompHub/0.3",
            "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
        },
    )
    buf = io.BytesIO()
    total = 0
    with urlopen_tls(req, timeout=timeout) as resp:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Remote cover image exceeds {max_bytes // (1024 * 1024)} MiB limit.")
            buf.write(chunk)

    if total == 0:
        raise ValueError("Remote URL returned an empty response (not a valid image).")

    buf.seek(0)
    try:
        with Image.open(buf) as im:
            im.load()
            rgba = im.convert("RGBA")
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Downloaded URL is not a valid image: {raw_url}") from exc

    target = staged_artwork_dir(port_id) / "fetched_cover.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(prefix=".fetched_cover.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "wb") as fp:
            rgba.save(fp, format="PNG", optimize=True)
        os.replace(tmp_path, target)
        tmp_path = None
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def _load_cover_rgba(cover_path: Path | str) -> Image.Image:
    """Open *cover_path* via Pillow and normalize to an in-memory ``RGBA`` image."""
    p = Path(cover_path)
    if not p.is_file():
        raise FileNotFoundError(f"Cover image not found: {p}")
    try:
        with Image.open(p) as im:
            im.load()
            return im.convert("RGBA")
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Invalid or unsupported image file: {p}") from exc


def _flatten_over_obsidian(img: Image.Image) -> Image.Image:
    """Composite an RGBA image cleanly over the dark obsidian ``#070b14`` canvas."""
    if img.mode != "RGBA":
        return img.convert("RGB")
    bg = Image.new("RGBA", img.size, _OBSIDIAN_BG_RGBA)
    return Image.alpha_composite(bg, img).convert("RGB")


def _paste_rgba_clipped(canvas: Image.Image, fg: Image.Image, px: int, py: int) -> None:
    """Alpha-composite *fg* onto *canvas* at ``(px, py)``, clipping safely if oversized."""
    cw, ch = canvas.size
    fw, fh = fg.size
    x0 = max(0, px)
    y0 = max(0, py)
    x1 = min(cw, px + fw)
    y1 = min(ch, py + fh)
    if x1 <= x0 or y1 <= y0:
        return
    sx0 = x0 - px
    sy0 = y0 - py
    cropped = fg.crop((sx0, sy0, sx0 + (x1 - x0), sy0 + (y1 - y0)))
    canvas.alpha_composite(cropped, (x0, y0))


def _compose_frame(
    img: Image.Image,
    target_size: tuple[int, int],
    options: CoverFrameOptions | None = None,
    *,
    icon_boost: bool = False,
) -> Image.Image:
    """Compose *img* into a 24-bit RGB Pillow image of exact dimensions *target_size*."""
    opts = (options or CoverFrameOptions()).clamped()
    tw, th = max(1, int(target_size[0])), max(1, int(target_size[1]))
    sw, sh = max(1, img.width), max(1, img.height)

    if opts.fit_mode == "contain":
        flat_bg_src = _flatten_over_obsidian(img)
        bg_scale = max(tw / sw, th / sh)
        bg_w = max(tw, int(round(sw * bg_scale)))
        bg_h = max(th, int(round(sh * bg_scale)))
        bg = flat_bg_src.resize((bg_w, bg_h), Image.Resampling.LANCZOS)
        bx0 = (bg_w - tw) // 2
        by0 = (bg_h - th) // 2
        bg = bg.crop((bx0, by0, bx0 + tw, by0 + th))
        bg = bg.filter(ImageFilter.GaussianBlur(radius=24))
        bg = ImageEnhance.Brightness(bg).enhance(0.55).convert("RGBA")

        fg_scale = min(tw / sw, th / sh) * opts.zoom
        fg_w = max(1, int(round(sw * fg_scale)))
        fg_h = max(1, int(round(sh * fg_scale)))
        fg = img.resize((fg_w, fg_h), Image.Resampling.LANCZOS)
        if fg_w <= tw:
            px = int(round((0.5 + 0.5 * opts.offset_x) * (tw - fg_w)))
        else:
            px = -int(round((0.5 + 0.5 * opts.offset_x) * (fg_w - tw)))
        if fg_h <= th:
            py = int(round((0.5 + 0.5 * opts.offset_y) * (th - fg_h)))
        else:
            py = -int(round((0.5 + 0.5 * opts.offset_y) * (fg_h - th)))
        _paste_rgba_clipped(bg, fg, px, py)
        return _flatten_over_obsidian(bg)

    # Default "cover" mode: flatten alpha over #070b14 first to avoid transparent fringe.
    flat_src = _flatten_over_obsidian(img)
    effective_zoom = opts.zoom * (1.06 if icon_boost else 1.0)
    scale = max(tw / sw, th / sh) * effective_zoom
    rw = max(tw, int(round(sw * scale)))
    rh = max(th, int(round(sh * scale)))
    resized = flat_src.resize((rw, rh), Image.Resampling.LANCZOS)
    max_dx = rw - tw
    max_dy = rh - th
    cx = max(0, min(max_dx, int(round((0.5 + 0.5 * opts.offset_x) * max_dx))))
    cy = max(0, min(max_dy, int(round((0.5 + 0.5 * opts.offset_y) * max_dy))))
    return resized.crop((cx, cy, cx + tw, cy + th)).convert("RGB")


def _write_rgb_png_atomic(img: Image.Image, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "wb") as fp:
            img.convert("RGB").save(fp, format="PNG", optimize=True)
        os.replace(tmp_path, target)
        tmp_path = None
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent)
        )
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "wb") as out_fp, src.open("rb") as in_fp:
            shutil.copyfileobj(in_fp, out_fp)
        os.replace(tmp_path, dst)
        tmp_path = None
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _looks_like_cover_path(val: str | Path) -> bool:
    if isinstance(val, Path):
        return True
    s = str(val).strip()
    if not s:
        return False
    if "/" in s or "\\" in s or "." in s:
        return True
    if s.lower().endswith(_IMAGE_SUFFIXES):
        return True
    return Path(s).exists()


def render_preview_png(
    cover_path: Path | str,
    target_size: tuple[int, int],
    *,
    options: CoverFrameOptions | None = None,
    icon_boost: bool = False,
) -> bytes:
    """Render an in-memory 24-bit RGB PNG preview without writing any disk files."""
    src_rgba = _load_cover_rgba(cover_path)
    frame = _compose_frame(src_rgba, target_size, options=options, icon_boost=icon_boost)
    buf = io.BytesIO()
    frame.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_preview_pixmap(
    cover_path: Path | str,
    width: int | tuple[int, int],
    height: int | None = None,
    options: CoverFrameOptions | None = None,
    *,
    icon_boost: bool = False,
) -> "QPixmap":
    """Render an offscreen-safe ``QPixmap`` preview from *cover_path* without disk writes."""
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import QApplication

    if isinstance(width, tuple):
        target_size = (int(width[0]), int(width[1]))
    else:
        target_size = (int(width), int(height if height is not None else width))

    if QCoreApplication.instance() is None:
        QApplication(["ps5-recomp-hub-artwork"])

    png_bytes = render_preview_png(
        cover_path, target_size, options=options, icon_boost=icon_boost
    )
    pm = QPixmap()
    pm.loadFromData(png_bytes, "PNG")
    return pm


def generate_unified_artwork(
    first: str | Path | None = None,
    second: str | Path | None = None,
    options: CoverFrameOptions | None = None,
    *,
    port_id: str | None = None,
    cover_path: str | Path | None = None,
    cover_image: str | Path | None = None,
    out_dir: str | Path | None = None,
    also_mirror_sce_sys: str | Path | None = None,
    update_hub_cover: bool = True,
    hub_card_options: CoverFrameOptions | None = None,
) -> dict[str, Path]:
    """Generate 24-bit RGB ``icon0.png``, ``pic0.png``, and ``pic1.png`` from one cover image.

    Supports both direct ``generate_unified_artwork(cover_path, out_dir, options=...)``
    and staged ``generate_unified_artwork(port_id, cover_image, options=..., ...)`` calls.
    """
    resolved_port_id = port_id
    resolved_cover = cover_path if cover_path is not None else cover_image
    resolved_out_dir = Path(out_dir) if out_dir is not None else None

    if resolved_cover is None and first is not None:
        if resolved_port_id is None and not _looks_like_cover_path(first) and second is not None:
            resolved_port_id = str(first).strip()
            resolved_cover = second
        else:
            resolved_cover = first
            if resolved_out_dir is None and second is not None:
                resolved_out_dir = Path(second)

    if resolved_cover is None:
        raise ValueError("cover_path / cover_image is required")

    cover_file = Path(resolved_cover)
    if resolved_out_dir is None:
        if not resolved_port_id:
            raise ValueError("out_dir or port_id is required")
        resolved_out_dir = staged_artwork_dir(resolved_port_id)

    src_rgba = _load_cover_rgba(cover_file)
    written: dict[str, Path] = {}
    for filename, size in ARTWORK_SPECS.items():
        frame = _compose_frame(
            src_rgba,
            size,
            options=options,
            icon_boost=(filename == "icon0.png"),
        )
        dest = resolved_out_dir / filename
        _write_rgb_png_atomic(frame, dest)
        written[filename] = dest

    if also_mirror_sce_sys is not None:
        mirror_dir = Path(also_mirror_sce_sys)
        if mirror_dir.is_dir():
            for filename, src_file in written.items():
                _copy_atomic(src_file, mirror_dir / filename)

    if resolved_port_id and update_hub_cover:
        source_dest = resolved_out_dir / SOURCE_COVER_FILENAME
        if cover_file.resolve() != (resolved_out_dir / HUB_CARD_FILENAME).resolve():
            if cover_file.resolve() != source_dest.resolve():
                _copy_atomic(cover_file, source_dest)
        hub_card_frame = _compose_frame(
            src_rgba,
            HUB_CARD_SIZE,
            options=hub_card_options if hub_card_options is not None else options,
            icon_boost=False,
        )
        hub_card_dest = resolved_out_dir / HUB_CARD_FILENAME
        _write_rgb_png_atomic(hub_card_frame, hub_card_dest)
        set_custom_cover(resolved_port_id, hub_card_dest)

    return written


def generate_ps5_dds_artwork(
    cover_path: Path | str,
    out_dir: Path | str,
    options: CoverFrameOptions | None = None,
    *,
    size: tuple[int, int] = PS5_HOME_DDS_SIZE,
    also_mirror_sce_sys: Path | str | None = None,
) -> dict[str, Path]:
    """Generate native PS5 Home Screen 4K ``pic0.dds`` and ``pic1.dds`` (``DXGI_FORMAT_BC7_UNORM``).

    SceShellUI ignores ``pic0.png`` and ``pic1.png`` for the full-screen Home hero background,
    so we compose a crisp 4K ``Cover (Fill Crop)`` frame, encode ``pic0.dds`` once, copy it to
    ``pic1.dds``, and remove any stale ``pic0.png`` / ``pic1.png`` from the target folder(s).
    """
    base = options or CoverFrameOptions()
    ps5_opts = CoverFrameOptions(
        fit_mode="cover",
        zoom=base.zoom,
        offset_x=base.offset_x,
        offset_y=base.offset_y,
    )
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    src_rgba = _load_cover_rgba(cover_path)
    hero_frame = _compose_frame(src_rgba, size, options=ps5_opts, icon_boost=False)

    pic0_dds = encode_image_to_bc7_dds(hero_frame, target_dir / "pic0.dds")
    pic1_dds = target_dir / "pic1.dds"
    _copy_atomic(pic0_dds, pic1_dds)
    for stale_png in ("pic0.png", "pic1.png"):
        (target_dir / stale_png).unlink(missing_ok=True)

    written = {"pic0.dds": pic0_dds, "pic1.dds": pic1_dds}
    if also_mirror_sce_sys is not None:
        mirror_dir = Path(also_mirror_sce_sys)
        if mirror_dir.is_dir():
            for fname, src_file in written.items():
                _copy_atomic(src_file, mirror_dir / fname)
            for stale_png in ("pic0.png", "pic1.png"):
                (mirror_dir / stale_png).unlink(missing_ok=True)
    return written


def apply_port_cover(
    port_id: str,
    cover_path: Path | str,
    options: CoverFrameOptions | None = None,
    *,
    also_mirror_sce_sys: Path | str | None = None,
    generate_dds: bool = False,
) -> dict[str, Path]:
    """Generate staged PS5 artwork (Cover / Fill Crop) and Hub 2:3 card (Contain / Blurred Backdrop)."""
    base = options or CoverFrameOptions()
    ps5_opts = CoverFrameOptions(
        fit_mode="cover",
        zoom=base.zoom,
        offset_x=base.offset_x,
        offset_y=base.offset_y,
    )
    hub_opts = CoverFrameOptions(
        fit_mode="contain",
        zoom=base.zoom,
        offset_x=base.offset_x,
        offset_y=base.offset_y,
    )
    written = generate_unified_artwork(
        port_id=port_id,
        cover_image=cover_path,
        options=ps5_opts,
        hub_card_options=hub_opts,
        out_dir=staged_artwork_dir(port_id),
        also_mirror_sce_sys=also_mirror_sce_sys,
        update_hub_cover=True,
    )
    if generate_dds:
        dds_written = generate_ps5_dds_artwork(
            cover_path,
            staged_artwork_dir(port_id),
            options=ps5_opts,
            also_mirror_sce_sys=also_mirror_sce_sys,
        )
        written.pop("pic0.png", None)
        written.pop("pic1.png", None)
        written.update(dds_written)
    return written


def ensure_port_dds_artwork(
    port_id: str,
    cover_path: Path | str | None = None,
    options: CoverFrameOptions | None = None,
    *,
    also_mirror_sce_sys: Path | str | None = None,
) -> dict[str, Path]:
    """Ensure staged ``icon0.png`` + 4K BC7 ``pic0.dds`` / ``pic1.dds`` exist for PS5 FTP deploy."""
    art_dir = staged_artwork_dir(port_id)
    src: Path | None = None
    if cover_path is not None and Path(cover_path).is_file():
        src = Path(cover_path)
    elif source_cover_path(port_id) is not None:
        src = source_cover_path(port_id)
    elif (art_dir / "pic0.png").is_file():
        src = art_dir / "pic0.png"
    elif (art_dir / "icon0.png").is_file():
        src = art_dir / "icon0.png"

    if src is not None:
        return apply_port_cover(
            port_id,
            src,
            options=options,
            also_mirror_sce_sys=also_mirror_sce_sys,
            generate_dds=True,
        )
    if (art_dir / "pic0.dds").is_file() and (art_dir / "pic1.dds").is_file():
        return {"pic0.dds": art_dir / "pic0.dds", "pic1.dds": art_dir / "pic1.dds"}
    raise FileNotFoundError(
        "No cover image selected or staged yet. Choose a cover image or fetch an image URL first."
    )


def clear_port_cover(port_id: str) -> None:
    """Remove staged PS5 artwork for *port_id* and clear its custom Hub cover."""
    staged = staged_artwork_dir(port_id)
    if staged.exists():
        shutil.rmtree(staged, ignore_errors=True)
    set_custom_cover(port_id, None)
