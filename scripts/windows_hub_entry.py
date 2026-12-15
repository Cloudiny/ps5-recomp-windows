# ps5-recomp-windows — Windows launcher entry stub embedded in PS5RecompHub.exe.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry point embedded inside PS5RecompHub.exe (invoked via runtime\\pythonw.exe)."""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path


def _hub_dir() -> Path:
    # Launcher lives at <hub_dir>/PS5RecompHub.exe and sets sys.executable = <hub_dir>/runtime/pythonw.exe
    exe_dir = Path(sys.executable).resolve().parent
    if exe_dir.name.lower() == "runtime":
        return exe_dir.parent
    return Path(__file__).resolve().parent


def main() -> int:
    root = _hub_dir()
    os.environ.setdefault("PS5_RECOMP_HUB_ROOT", str(root))
    project = root / "project"
    for candidate in (project, root):
        if (candidate / "hub" / "__init__.py").is_file():
            s = str(candidate)
            if s not in sys.path:
                sys.path.insert(0, s)
            break

    try:
        from hub.gui import launch_hub

        return launch_hub(sys.argv)
    except Exception:
        log_path = root / "PS5RecompHub-crash.log"
        tb = traceback.format_exc()
        try:
            log_path.write_text(tb, encoding="utf-8")
        except OSError:
            pass
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                f"PS5RecompHub failed to start:\n\n{tb[-1200:]}\n\nLog: {log_path}",
                "PS5RecompHub Error",
                0x10,
            )
        raise


if __name__ == "__main__":
    raise SystemExit(main())
