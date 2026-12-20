# ps5-recomp-windows — Module entry point (`python -m hub`).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch Cloudiny PS5RecompHub GUI."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


def _format_missing_dep_message(module_name: str) -> str:
    return (
        f"PS5RecompHub requires Python module '{module_name}', which is not installed.\n\n"
        "Install Linux host prerequisites for your distribution:\n"
        "  • Arch / CachyOS / SteamOS:\n"
        "      sudo pacman -S --needed python python-pyqt6 python-pillow base-devel clang ninja glslang spirv-tools zstd dotnet-sdk\n"
        "  • Ubuntu / Debian / Mint:\n"
        "      sudo apt update && sudo apt install -y python3 python3-pyqt6 python3-pil build-essential clang ninja-build glslang-tools spirv-tools zstd\n"
        "  • Fedora:\n"
        "      sudo dnf install -y python3 python3-pyqt6 python3-pillow gcc-c++ clang ninja-build glslang spirv-tools zstd dotnet-sdk-8.0\n"
    )


def _show_missing_dep_dialog(message: str) -> None:
    """Best-effort native desktop error dialog when launched by double-click (no TTY)."""
    if os.name == "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    try:
        if sys.stderr.isatty():
            return
    except Exception:
        pass
    for cmd in (
        (["kdialog", "--error", message, "--title", "PS5RecompHub — Missing Prerequisites"]
         if shutil.which("kdialog") else None),
        (["zenity", "--error", "--title=PS5RecompHub — Missing Prerequisites", "--text", message]
         if shutil.which("zenity") else None),
    ):
        if cmd:
            try:
                subprocess.run(cmd, check=False)
                return
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    try:
        from hub.gui import launch_hub
    except ModuleNotFoundError as exc:
        missing = (exc.name or "").split(".")[0]
        if missing in ("PyQt6", "PIL"):
            msg = _format_missing_dep_message(missing)
            print(msg, file=sys.stderr)
            _show_missing_dep_dialog(msg)
            return 1
        raise
    return int(launch_hub(sys.argv if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
