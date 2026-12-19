# ps5-recomp-windows — TDD tests for v0.3.0 version, prefs helpers & 1-image PS5 artwork.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Automated tests for hub.__version__, atomic prefs helpers, and hub.artwork."""

from __future__ import annotations

import io
import os
import sys
import threading
from dataclasses import fields
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hub  # noqa: E402
from hub import catalog  # noqa: E402
from hub.artwork import (  # noqa: E402
    ARTWORK_SPECS,
    CoverFrameOptions,
    apply_port_cover,
    clear_port_cover,
    generate_unified_artwork,
    render_preview_pixmap,
    render_preview_png,
    staged_artwork_dir,
)


def _isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def test_version_and_abi() -> None:
    assert hub.__version__ == "0.3.7"
    assert hub.RUNTIME_ABI_VERSION == 2


def test_port_entry_from_dict_optional_fields() -> None:
    minimal = catalog.PortEntry.from_dict(
        {
            "id": "fefw",
            "title_id": "PPSA99206",
            "name": "Fire Emblem: Fortune's Weave",
            "series": "Tactical RPG",
            "repo": "Cloudiny/fefw-ps5-recomp",
        }
    )
    assert minimal.data_slug == "fefw-ps5"
    assert minimal.gamebanana_game_id == 0
    assert minimal.supports_mods is None

    explicit = catalog.PortEntry.from_dict(
        {
            "id": "bayo2",
            "title_id": "PPSA99205",
            "name": "Bayonetta 2",
            "series": "Action",
            "repo": "Cloudiny/bayo2-ps5-recomp",
            "data_slug": "bayonetta2-custom",
            "gamebanana_game_id": 6745,
            "supports_mods": True,
        }
    )
    assert explicit.data_slug == "bayonetta2-custom"
    assert explicit.gamebanana_game_id == 6745
    assert explicit.supports_mods is True

    disabled = catalog.PortEntry.from_dict(
        {
            "id": "dkb",
            "title_id": "PPSA99200",
            "name": "DKB",
            "series": "Platformer",
            "supports_mods": False,
        }
    )
    assert disabled.supports_mods is False


def test_atomic_prefs_helpers_roundtrip_and_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)

    assert catalog.get_ps5_prefs() == {
        "ps5_ip": "",
        "ps5_port": 2121,
        "ps5_storage": "/data",
    }
    # Legacy "auto" or USB storage values normalize safely to Internal SSD (/data)
    catalog.save_prefs(ps5_storage="auto")
    assert catalog.get_ps5_prefs()["ps5_storage"] == "/data"
    catalog.save_prefs(ps5_storage="/mnt/usb0")
    assert catalog.get_ps5_prefs()["ps5_storage"] == "/data"
    catalog.set_ps5_prefs(ip="192.168.1.55", port=2121, storage="/mnt/ext1")
    assert catalog.get_ps5_prefs() == {
        "ps5_ip": "192.168.1.55",
        "ps5_port": 2121,
        "ps5_storage": "/mnt/ext1",
    }
    catalog.set_ps5_prefs(ip="10.0.0.42")
    assert catalog.get_ps5_prefs() == {
        "ps5_ip": "10.0.0.42",
        "ps5_port": 2121,
        "ps5_storage": "/mnt/ext1",
    }

    assert catalog.get_port_paths("fefw") == {
        "dump_path": "",
        "out_root": "",
    }
    catalog.set_port_paths(
        "fefw",
        dump_path="/dumps/fefw",
        out_root="/out/fefw",
    )
    assert catalog.get_port_paths("fefw") == {
        "dump_path": "/dumps/fefw",
        "out_root": "/out/fefw",
    }
    catalog.set_port_paths("fefw", out_root="/out/fefw-v2")
    assert catalog.get_port_paths("fefw")["dump_path"] == "/dumps/fefw"
    assert catalog.get_port_paths("fefw")["out_root"] == "/out/fefw-v2"

    assert catalog.get_start_fullscreen() is False
    catalog.set_start_fullscreen(True)
    assert catalog.get_start_fullscreen() is True
    catalog.set_start_fullscreen(False)
    assert catalog.get_start_fullscreen() is False

    # Concurrent updates across sibling ports must not clobber each other
    errors: list[BaseException] = []

    def writer(port_id: str) -> None:
        try:
            for idx in range(15):
                catalog.set_port_paths(port_id, dump_path=f"/dumps/{port_id}/{idx}")
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(pid,)) for pid in ("bayo2", "bayo3", "totk")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    for pid in ("bayo2", "bayo3", "totk"):
        assert catalog.get_port_paths(pid)["dump_path"] == f"/dumps/{pid}/14"
    assert list(catalog.prefs_path().parent.glob("*.tmp")) == []


def test_artwork_specs_and_cover_frame_options_no_logo_fields() -> None:
    assert ARTWORK_SPECS == {
        "icon0.png": (512, 512),
        "pic0.png": (1920, 1080),
        "pic1.png": (1920, 1080),
    }

    field_names = {f.name for f in fields(CoverFrameOptions)}
    assert field_names == {"fit_mode", "zoom", "offset_x", "offset_y"}
    assert not any("logo" in name.lower() for name in field_names)

    clamped = CoverFrameOptions(
        fit_mode="contain",
        zoom=9.0,
        offset_x=-5.0,
        offset_y=5.0,
    ).clamped()
    assert clamped.fit_mode == "contain"
    assert clamped.zoom == 3.0
    assert clamped.offset_x == -1.0
    assert clamped.offset_y == 1.0

    low_clamped = CoverFrameOptions(
        fit_mode="invalid",  # type: ignore[arg-type]
        zoom=0.2,
        offset_x=0.25,
        offset_y=-0.25,
    ).clamped()
    assert low_clamped.fit_mode == "cover"
    assert low_clamped.zoom == 1.0
    assert low_clamped.offset_x == 0.25
    assert low_clamped.offset_y == -0.25


def _make_rgba_test_cover(path: Path) -> Path:
    im = Image.new("RGBA", (800, 1200), (0, 0, 0, 0))
    # Paint an opaque vibrant emblem in the middle, leaving transparent margins
    for y in range(300, 900):
        for x in range(150, 650):
            im.putpixel((x, y), (220, 180, 60, 255))
    im.save(path, format="PNG")
    return path


@pytest.mark.parametrize("ext,fmt", [("png", "PNG"), ("jpg", "JPEG"), ("webp", "WEBP")])
def test_generate_unified_artwork_supports_rgba_jpeg_webp_and_24bit_rgb(
    tmp_path: Path, ext: str, fmt: str
) -> None:
    src = tmp_path / f"cover.{ext}"
    if fmt == "PNG":
        _make_rgba_test_cover(src)
    else:
        im = Image.new("RGB", (900, 1200), (40, 110, 160))
        im.save(src, format=fmt)

    out_dir = tmp_path / "out"
    written = generate_unified_artwork(src, out_dir)

    assert set(written.keys()) == {"icon0.png", "pic0.png", "pic1.png"}
    for fname, expected_size in ARTWORK_SPECS.items():
        p = written[fname]
        assert p == out_dir / fname
        assert p.is_file()
        with Image.open(p) as out_im:
            assert out_im.format == "PNG"
            assert out_im.mode == "RGB"
            assert "A" not in out_im.getbands()
            assert out_im.size == expected_size

    assert list(out_dir.glob("*.tmp")) == []


def test_generate_unified_artwork_flattens_rgba_over_obsidian_and_contain_blur(
    tmp_path: Path,
) -> None:
    src = _make_rgba_test_cover(tmp_path / "rgba_cover.png")

    # Cover mode on a fully transparent edge should flatten cleanly over #070b14 (7, 11, 20)
    cover_out = tmp_path / "cover_out"
    generate_unified_artwork(
        src,
        cover_out,
        options=CoverFrameOptions(fit_mode="cover", zoom=1.0, offset_x=0.0, offset_y=0.0),
    )
    with Image.open(cover_out / "pic0.png") as pic0:
        assert pic0.mode == "RGB"
        # Top-left corner came from transparent alpha region -> dark obsidian (7, 11, 20)
        assert pic0.getpixel((5, 5)) == (7, 11, 20)

    # Contain mode with clamped extreme zoom & pan must not crash and remains 24-bit RGB
    contain_out = tmp_path / "contain_out"
    generate_unified_artwork(
        src,
        contain_out,
        options=CoverFrameOptions(fit_mode="contain", zoom=9.0, offset_x=-5.0, offset_y=5.0),
    )
    for fname, expected_size in ARTWORK_SPECS.items():
        with Image.open(contain_out / fname) as out_im:
            assert out_im.mode == "RGB"
            assert out_im.size == expected_size


def test_generate_unified_artwork_rejects_missing_and_non_image(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    missing = tmp_path / "does_not_exist.png"
    with pytest.raises(FileNotFoundError):
        generate_unified_artwork(missing, out_dir)

    not_img = tmp_path / "notes.txt"
    not_img.write_text("definitely not an image", encoding="utf-8")
    with pytest.raises(ValueError):
        generate_unified_artwork(not_img, out_dir)

    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_apply_and_clear_port_cover_syncs_staged_and_custom_cover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)

    src = _make_rgba_test_cover(tmp_path / "fefw_cover.png")
    sce_sys = tmp_path / "title_dir" / "sce_sys"
    sce_sys.mkdir(parents=True)

    written = apply_port_cover(
        "fefw",
        src,
        options=CoverFrameOptions(fit_mode="cover", zoom=1.2, offset_x=0.1, offset_y=-0.1),
        also_mirror_sce_sys=sce_sys,
    )

    staged = staged_artwork_dir("fefw")
    hub_card = staged / "hub_card.png"
    assert catalog.get_custom_cover("fefw") == hub_card
    assert hub_card.is_file()
    with Image.open(hub_card) as card_im:
        assert card_im.mode == "RGB"
        assert card_im.size == (600, 900)
    assert (staged / "source_cover.png").is_file()
    for fname, expected_size in ARTWORK_SPECS.items():
        assert written[fname] == staged / fname
        assert (staged / fname).is_file()
        assert (sce_sys / fname).is_file()
        with Image.open(staged / fname) as out_im:
            assert out_im.mode == "RGB"
            assert out_im.size == expected_size

    # Contain mode must actually render the blurred backdrop into hub_card.png (not copy raw uncropped source!)
    wide_src = tmp_path / "wide_banner.png"
    wide_im = Image.new("RGB", (1280, 400), (20, 180, 240))
    wide_im.save(wide_src, format="PNG")
    apply_port_cover("fefw", wide_src, options=CoverFrameOptions(fit_mode="contain", zoom=1.0))
    with Image.open(hub_card) as contain_card:
        assert contain_card.size == (600, 900)
        # Top blurred backdrop strip must be visibly darkened compared to centered main image strip
        top_lum = sum(contain_card.getpixel((300, 30)))
        mid_lum = sum(contain_card.getpixel((300, 450)))
        assert top_lum < mid_lum - 80

    # Applying a bad cover must not erase existing valid custom cover
    with pytest.raises(FileNotFoundError):
        apply_port_cover("fefw", tmp_path / "missing.png")
    assert catalog.get_custom_cover("fefw") == hub_card

    # Clearing removes staged artwork and resets custom cover
    clear_port_cover("fefw")
    assert catalog.get_custom_cover("fefw") is None
    assert not (staged / "icon0.png").exists()
    assert not (staged / "pic0.png").exists()
    assert not (staged / "pic1.png").exists()


def test_render_preview_pixmap_and_png_offscreen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(["ps5-recomp-hub-artwork-test"])
    src = _make_rgba_test_cover(tmp_path / "preview_src.png")

    # Pure Pillow PNG bytes helper
    png_bytes = render_preview_png(
        src,
        (256, 256),
        options=CoverFrameOptions(fit_mode="contain", zoom=1.5),
        icon_boost=True,
    )
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(png_bytes)) as im:
        assert im.mode == "RGB"
        assert im.size == (256, 256)

    # Offscreen QPixmap helper (width, height signature and tuple signature)
    pm = render_preview_pixmap(
        src,
        300,
        450,
        options=CoverFrameOptions(fit_mode="cover", zoom=1.25, offset_x=0.2, offset_y=-0.2),
    )
    assert not pm.isNull()
    assert pm.width() == 300
    assert pm.height() == 450

    pm2 = render_preview_pixmap(src, (320, 180))
    assert not pm2.isNull()
    assert pm2.width() == 320
    assert pm2.height() == 180

    # Must not write staged artwork files to disk
    assert not (Path(tmp_path / "data") / "PS5RecompHub" / "artwork").exists()


def test_fetch_cover_from_url_downloads_validates_and_rejects_bad_schemes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.server
    import threading

    _isolate_env(tmp_path, monkeypatch)
    from hub.artwork import fetch_cover_from_url

    src_png = _make_rgba_test_cover(tmp_path / "remote_cover.png")
    payload = src_png.read_bytes()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/cover.png":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"not-an-image")

        def log_message(self, *args) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thr = threading.Thread(target=server.serve_forever, daemon=True)
    thr.start()
    try:
        saved = fetch_cover_from_url(f"http://127.0.0.1:{port}/cover.png", "totk")
        assert saved.is_file()
        with Image.open(saved) as im:
            assert im.size == (800, 1200)

        with pytest.raises(ValueError, match="image"):
            fetch_cover_from_url(f"http://127.0.0.1:{port}/bad.txt", "totk")

        with pytest.raises(ValueError, match="http"):
            fetch_cover_from_url("file:///etc/passwd", "totk")
    finally:
        server.shutdown()
        server.server_close()


def test_bc7_dds_header_and_encoders_match(tmp_path: Path) -> None:
    import struct

    from hub.bc7_dds import (
        DDS_TOTAL_HEADER_SIZE,
        DXGI_FORMAT_BC7_UNORM,
        PS5_HOME_DDS_BYTES,
        PS5_HOME_DDS_SIZE,
        _encode_bc7_mode6_python,
        build_dds_bc7_header,
        encode_rgba_to_bc7_dds,
    )

    hdr = build_dds_bc7_header(*PS5_HOME_DDS_SIZE)
    assert len(hdr) == DDS_TOTAL_HEADER_SIZE == 148
    assert hdr[:4] == b"DDS "
    assert hdr[84:88] == b"DX10"
    assert struct.unpack_from("<I", hdr, 12)[0] == 2160
    assert struct.unpack_from("<I", hdr, 16)[0] == 3840
    assert struct.unpack_from("<I", hdr, 128)[0] == DXGI_FORMAT_BC7_UNORM
    assert PS5_HOME_DDS_BYTES == 8_294_548

    # Verify native C encoder and pure-Python encoder produce byte-identical output on 16x12 RGBA
    w, h = 16, 12
    im = Image.new("RGBA", (w, h))
    for y in range(h):
        for x in range(w):
            im.putpixel((x, y), (x * 15, y * 20, (x + y) * 9, 255))
    rgba = im.tobytes()

    py_bytes = _encode_bc7_mode6_python(rgba, w, h)
    expected_len = DDS_TOTAL_HEADER_SIZE + (w // 4) * (h // 4) * 16
    assert len(py_bytes) == expected_len

    out_dds = encode_rgba_to_bc7_dds(rgba, w, h, tmp_path / "sample.dds")
    assert out_dds.read_bytes() == py_bytes


def test_ensure_port_dds_artwork_generates_4k_bc7_and_cleans_stale_pngs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_env(tmp_path, monkeypatch)
    from hub.artwork import ensure_port_dds_artwork
    from hub.bc7_dds import PS5_HOME_DDS_BYTES

    src = _make_rgba_test_cover(tmp_path / "totk_cover.png")
    sce_sys = tmp_path / "title_dir" / "sce_sys"
    sce_sys.mkdir(parents=True)
    # Seed stale PNGs to ensure DDS generation deletes them
    (sce_sys / "pic0.png").write_bytes(b"stale")
    (sce_sys / "pic1.png").write_bytes(b"stale")

    written = ensure_port_dds_artwork("totk", cover_path=src, also_mirror_sce_sys=sce_sys)
    staged = staged_artwork_dir("totk")

    assert (staged / "icon0.png").is_file()
    assert (staged / "pic0.dds").is_file()
    assert (staged / "pic1.dds").is_file()
    assert (staged / "pic0.dds").stat().st_size == PS5_HOME_DDS_BYTES
    assert (staged / "pic1.dds").stat().st_size == PS5_HOME_DDS_BYTES
    assert not (staged / "pic0.png").exists()
    assert not (staged / "pic1.png").exists()
    assert (sce_sys / "pic0.dds").stat().st_size == PS5_HOME_DDS_BYTES
    assert (sce_sys / "pic1.dds").stat().st_size == PS5_HOME_DDS_BYTES
    assert not (sce_sys / "pic0.png").exists()
    assert not (sce_sys / "pic1.png").exists()
    assert "pic0.dds" in written and "pic1.dds" in written
