#!/usr/bin/env python3
# ps5-recomp-windows — Package PS5RecompHub-v<VER>-linux-x64.AppImage.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Package the standalone Linux x64 AppImage for Cloudiny PS5RecompHub."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import APP_NAME, __version__  # noqa: E402

DEFAULT_OUT = ROOT / "out" / f"{APP_NAME}-v{__version__}-linux-x64.AppImage"

APPRUN_SH = """#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

APPDIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE_ROOT="$APPDIR/usr/share/ps5-recomp-hub"

if ! command -v python3 >/dev/null 2>&1; then
  MSG="PS5RecompHub requires python3 and PyQt6 on your Linux host.
Arch / CachyOS / SteamOS: sudo pacman -S --needed python python-pyqt6 python-pillow
Ubuntu / Debian / Mint:   sudo apt install -y python3 python3-pyqt6 python3-pil
Fedora:                   sudo dnf install -y python3 python3-pyqt6 python3-pillow"
  printf '%s\\n' "$MSG" >&2
  if [ ! -t 2 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    if command -v kdialog >/dev/null 2>&1; then
      kdialog --error "$MSG" --title "PS5RecompHub — Missing Prerequisites" || true
    elif command -v zenity >/dev/null 2>&1; then
      zenity --error --title="PS5RecompHub — Missing Prerequisites" --text="$MSG" || true
    fi
  fi
  exit 1
fi

export PYTHONPATH="$SHARE_ROOT${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONSAFEPATH=1
export PYTHONDONTWRITEBYTECODE=1
export PS5_RECOMP_HUB_ROOT="$SHARE_ROOT"

exec python3 -m hub "$@"
"""

DESKTOP_ENTRY = f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Comment=Cloudiny Universal PlayStation 5 Static Recompilation Hub
Exec=AppRun
Icon={APP_NAME}
Categories=Game;Development;Utility;
Terminal=false
"""


def _find_appimagetool() -> Path:
    for cand in ("appimagetool", "appimagetool-x86_64.AppImage"):
        hit = shutil.which(cand)
        if hit:
            return Path(hit)
    local_bin = Path.home() / ".local" / "bin" / "appimagetool"
    if local_bin.is_file():
        return local_bin
    raise FileNotFoundError("appimagetool not found in PATH or ~/.local/bin/appimagetool")


def _file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def build_linux_appimage(out_path: Path = DEFAULT_OUT) -> Path:
    tool = _find_appimagetool()
    icon_src = ROOT / "assets" / "hub-icon.png"
    if not icon_src.is_file():
        raise FileNotFoundError(f"Missing hub icon: {icon_src}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_path.parent) as tmp:
        appdir = Path(tmp) / f"{APP_NAME}.AppDir"
        share = appdir / "usr" / "share" / "ps5-recomp-hub"
        share.mkdir(parents=True)

        shutil.copytree(
            ROOT / "hub",
            share / "hub",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        shutil.copytree(ROOT / "assets", share / "assets")
        for doc in ("LICENSE", "NOTICE", "README.md"):
            if (ROOT / doc).is_file():
                shutil.copyfile(ROOT / doc, share / doc)

        shutil.copyfile(icon_src, appdir / f"{APP_NAME}.png")
        shutil.copyfile(icon_src, appdir / ".DirIcon")
        (appdir / f"{APP_NAME}.desktop").write_text(DESKTOP_ENTRY, encoding="utf-8")

        apprun = appdir / "AppRun"
        apprun.write_text(APPRUN_SH, encoding="utf-8")
        apprun.chmod(apprun.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        env = os.environ.copy()
        env["ARCH"] = "x86_64"
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        tmp_out = Path(tmp) / out_path.name
        subprocess.run([str(tool), "--no-appstream", str(appdir), str(tmp_out)], env=env, check=True)
        tmp_out.chmod(tmp_out.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        tmp_out.replace(out_path)

    digest = _file_sha256(out_path)
    Path(f"{out_path}.sha256").write_text(f"{digest}  {out_path.name}\n", encoding="ascii")
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    out = build_linux_appimage(args.out)
    print(f"[ok] Built Linux AppImage: {out} ({out.stat().st_size / 1024:.1f} KiB)")
    print(f"[ok] SHA-256: {_file_sha256(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
