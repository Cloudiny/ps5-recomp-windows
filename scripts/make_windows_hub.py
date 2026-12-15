#!/usr/bin/env python3
# ps5-recomp-windows — Package PS5RecompHub-v<VER>-windows-x64.zip (100% offline Windows runner).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Package PS5RecompHub-v<VER>-windows-x64.zip with embedded Python 3.14, PyQt6, lief-branded .exe,
shared PS5RecompHub-v2 WSL2 rootfs, and verified ps5-kit-v1.tar.zst."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import (  # noqa: E402
    APP_NAME,
    MARKER,
    MARKER_PATH,
    ROOTFS_NAME,
    RUNTIME_ABI_VERSION,
    SDK_ARCHIVE,
    SDK_DIGEST,
    SDK_SHARED_URL,
    __version__,
)

LOCK = ROOT / "scripts" / "windows_runtime.lock"
DEFAULT_OUTPUT = ROOT / "out" / f"{APP_NAME}-v{__version__}-windows-x64.zip"
DEFAULT_CORE_OUTPUT = ROOT / "out" / f"{APP_NAME}-v{__version__}-windows-core-update.zip"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def verified_download(cache: Path, url: str, expected_digest: str) -> Path:
    path = cache / url.rsplit("/", 1)[-1]
    cache.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if file_sha256(path) != expected_digest:
            raise ValueError(f"Incorrect SHA-256 for cached file {path}. Remove it and retry.")
        return path
    with tempfile.TemporaryDirectory(dir=cache) as temp:
        candidate = Path(temp) / path.name
        with urllib.request.urlopen(url, timeout=60) as resp, candidate.open("wb") as target:
            shutil.copyfileobj(resp, target)
        if file_sha256(candidate) != expected_digest:
            raise ValueError(f"Incorrect SHA-256 for download {url}")
        candidate.replace(path)
    return path


def brand_launcher(stub: bytes, image_path: Path, launcher: Path) -> None:
    import lief
    from PIL import Image

    binary = lief.PE.parse(stub)
    manager = binary.resources_manager
    with Image.open(image_path) as source:
        for old, size in zip(list(manager.icons), ICON_SIZES, strict=True):
            image = source.resize((size, size), Image.Resampling.LANCZOS)
            ico = io.BytesIO()
            image.save(ico, format="ICO", sizes=[(size, size)])
            new = lief.PE.ResourceIcon.from_serialization(ico.getvalue())
            new.id, new.lang, new.sublang = old.id, old.lang, old.sublang
            manager.change_icon(old, new)
    binary.write(str(launcher))


def write_launcher(folder: Path, distlib: zipfile.ZipFile, icon_path: Path) -> None:
    launcher = folder / f"{APP_NAME}.exe"
    brand_launcher(distlib.read("distlib/w64.exe"), icon_path, launcher)
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as entry:
        entry.write(ROOT / "scripts" / "windows_hub_entry.py", "__main__.py")
    with launcher.open("ab") as exe:
        exe.write(b"#!<launcher_dir>\\runtime\\pythonw.exe\n")
        exe.write(payload.getvalue())
    license_path = next(name for name in distlib.namelist() if name.endswith("/licenses/LICENSE.txt"))
    (folder / "distlib-LICENSE.txt").write_bytes(distlib.read(license_path))


def verify_rootfs_marker(rootfs: Path) -> str:
    rel = MARKER_PATH.lstrip("/")
    found = ""
    with tarfile.open(rootfs, "r:*") as tf:
        for cand in (rel, f"./{rel}"):
            try:
                member = tf.getmember(cand)
                f = tf.extractfile(member)
                if f is not None:
                    found = f.read().decode("utf-8", errors="replace").strip()
                    break
            except KeyError:
                continue
    if found != MARKER:
        raise ValueError(f"Rootfs missing expected {MARKER_PATH} ({MARKER!r}, got {found!r})")
    return found


def build_hub_zip(
    *,
    cache: Path,
    output: Path,
    rootfs: Path,
    rootfs_sha256: Path,
    package_manifest: Path,
    sdk_archive: Path | None = None,
) -> Path:
    digest = rootfs_sha256.read_text(encoding="ascii").split()[0].lower()
    if len(digest) != 64 or file_sha256(rootfs) != digest:
        raise ValueError("Universal WSL rootfs SHA-256 mismatch.")
    verify_rootfs_marker(rootfs)
    if not package_manifest.is_file() or not package_manifest.stat().st_size:
        raise ValueError("Missing package manifest for WSL rootfs.")

    if sdk_archive is None:
        sdk_archive = verified_download(cache, SDK_SHARED_URL, SDK_DIGEST)
    if file_sha256(sdk_archive) != SDK_DIGEST:
        raise ValueError(f"Bundled {SDK_ARCHIVE} SHA-256 mismatch.")

    icon_path = ROOT / "assets" / "hub-icon.png"
    if not icon_path.is_file():
        raise FileNotFoundError(f"Hub icon missing: {icon_path}. Run scripts/generate_hub_icon.py first.")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        folder = work / APP_NAME
        folder.mkdir()
        project = folder / "project"
        project.mkdir()

        # Copy hub Python package & assets
        shutil.copytree(
            ROOT / "hub",
            project / "hub",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copytree(ROOT / "assets", project / "assets")
        for doc in ("LICENSE", "NOTICE", "README.md"):
            src_doc = ROOT / doc
            if src_doc.is_file():
                shutil.copyfile(src_doc, folder / doc)
                shutil.copyfile(src_doc, project / doc)

        # Stage universal WSL2 rootfs + shared ps5-kit-v1 inside project/
        shutil.copyfile(rootfs, project / ROOTFS_NAME)
        (project / f"{ROOTFS_NAME}.sha256").write_text(f"{digest}  {ROOTFS_NAME}\n", encoding="ascii")
        shutil.copyfile(package_manifest, project / "wsl-rootfs-packages.txt")
        shutil.copyfile(sdk_archive, project / SDK_ARCHIVE)
        (project / f"{SDK_ARCHIVE}.sha256").write_text(
            f"{SDK_DIGEST}  {SDK_ARCHIVE}\n", encoding="ascii"
        )

        # Embed pinned Windows Python 3.14 + PyQt6 + Pillow + branded PS5RecompHub.exe
        shutil.copyfile(ROOT / "scripts" / "windows_runtime_sources.txt", folder / "RUNTIME-NOTICES.txt")
        runtime = folder / "runtime"
        for line in LOCK.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            dep_digest, url = line.split()
            dependency = verified_download(cache, url, dep_digest)
            with zipfile.ZipFile(dependency) as archive:
                if dependency.name.startswith("distlib-"):
                    write_launcher(folder, archive, icon_path)
                elif dependency.suffix == ".whl":
                    archive.extractall(runtime / "packages")
                else:
                    archive.extractall(runtime)

        (runtime / "python314._pth").write_bytes(b"python314.zip\r\n.\r\npackages\r\n..\\project\r\n")

        # Write ZIP using ZIP_DEFLATED for small files and ZIP_STORED for already-compressed/large blobs
        tmp_zip = work / output.name
        with zipfile.ZipFile(tmp_zip, "w") as zf:
            for item in sorted(folder.rglob("*")):
                if item.is_dir():
                    continue
                arcname = item.relative_to(work).as_posix()
                compress = (
                    zipfile.ZIP_STORED
                    if item.suffix in (".zst", ".png", ".zip")
                    else zipfile.ZIP_DEFLATED
                )
                zf.write(item, arcname, compress_type=compress)
        tmp_zip.replace(output)

    sha_out = Path(f"{output}.sha256")
    sha_out.write_text(f"{file_sha256(output)}  {output.name}\n", encoding="ascii")
    return output


def build_core_update_zip(output: Path = DEFAULT_CORE_OUTPUT) -> Path:
    """Package lightweight Windows core-update ZIP (manifest.json, hub/, assets/, docs) + .sha256."""
    icon_path = ROOT / "assets" / "hub-icon.png"
    if not icon_path.is_file():
        raise FileNotFoundError(f"Hub icon missing: {icon_path}. Run scripts/generate_hub_icon.py first.")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        shutil.copytree(
            ROOT / "hub",
            work / "hub",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copytree(ROOT / "assets", work / "assets")
        for doc in ("LICENSE", "NOTICE", "README.md"):
            src_doc = ROOT / doc
            if src_doc.is_file():
                shutil.copyfile(src_doc, work / doc)

        manifest = {
            "app_name": APP_NAME,
            "version": __version__,
            "min_runtime_abi": RUNTIME_ABI_VERSION,
        }
        (work / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )

        tmp_zip = work / f".{output.name}.tmp"
        with zipfile.ZipFile(tmp_zip, "w") as zf:
            for item in sorted(work.rglob("*")):
                if item.is_dir() or item == tmp_zip:
                    continue
                arcname = item.relative_to(work).as_posix()
                compress = zipfile.ZIP_STORED if item.suffix in (".png", ".zip") else zipfile.ZIP_DEFLATED
                zf.write(item, arcname, compress_type=compress)
        tmp_zip.replace(output)

    sha_out = Path(f"{output}.sha256")
    sha_out.write_text(f"{file_sha256(output)}  {output.name}\n", encoding="ascii")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "build" / "windows-downloads")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--core-only", action="store_true", help="Build only the lightweight core-update ZIP.")
    parser.add_argument("--rootfs", type=Path, default=None)
    parser.add_argument("--rootfs-sha256", type=Path, default=None)
    parser.add_argument("--package-manifest", type=Path, default=None)
    parser.add_argument("--sdk-archive", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.core_only:
        core_out = args.out or DEFAULT_CORE_OUTPUT
        out = build_core_update_zip(core_out)
        print(f"[ok] Packaged core update {out} ({out.stat().st_size / 1024:.1f} KiB)")
        return 0

    if not args.rootfs or not args.rootfs_sha256 or not args.package_manifest:
        parser.error("--rootfs, --rootfs-sha256, and --package-manifest are required unless --core-only is set")

    full_out = args.out or DEFAULT_OUTPUT
    out = build_hub_zip(
        cache=args.cache,
        output=full_out,
        rootfs=args.rootfs,
        rootfs_sha256=args.rootfs_sha256,
        package_manifest=args.package_manifest,
        sdk_archive=args.sdk_archive,
    )
    print(f"[ok] Packaged {out} ({out.stat().st_size / (1024**2):.1f} MiB)")
    core_out = full_out.parent / DEFAULT_CORE_OUTPUT.name
    core_pkg = build_core_update_zip(core_out)
    print(f"[ok] Packaged core update {core_pkg} ({core_pkg.stat().st_size / 1024:.1f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
