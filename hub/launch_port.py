# ps5-recomp-windows — Launch any extracted Linux .AppImage natively on Windows 10/11.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bridge any port's PyQt6 GUI (from its Linux .AppImage) to the shared PS5RecompHub-v2 runtime.

This module is invoked in a fresh child process (`python -m hub.launch_port ...`) so each
launched port gets a completely clean `sys.path`, `builder` module tree, and QApplication!
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Any

from hub import DISTRO, MARKER, MARKER_PATH, SHARED_SDK_LINUX_DIR, WSL_USER, hub_root
from hub.wsl_runtime import (
    ExtractedAppImage,
    decode_wsl,
    ensure_shared_sdk,
    ensure_universal_distro,
    extract_appimage_windows,
)


def _bridge_linux_path() -> str:
    """Resolve `hub/wsl_entry_bridge.py` as a Linux path inside PS5RecompHub-v2."""
    bridge_win = (Path(__file__).resolve().parent / "wsl_entry_bridge.py").resolve()
    if sys.platform != "win32":
        return str(bridge_win)
    proc = subprocess.run(
        [
            "wsl.exe",
            "-d",
            DISTRO,
            "-u",
            WSL_USER,
            "--cd",
            "/",
            "--exec",
            "/usr/bin/wslpath",
            "-u",
            str(bridge_win),
        ],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        shell=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "Failed to convert bridge path via wslpath: "
            + decode_wsl(proc.stdout)
            + "\n"
            + decode_wsl(proc.stderr)
        )
    return decode_wsl(proc.stdout).strip()


def _default_output_root() -> Path:
    """Writable output folder for PS5 builds (`<hub_dir>/out` if writable, else ~/PS5RecompBuilds)."""
    candidate = hub_root() / "out"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write_probe"
        probe.write_text("ok", encoding="ascii")
        probe.unlink(missing_ok=True)
        return candidate
    except OSError:
        fallback = Path.home() / "PS5RecompBuilds"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def patch_port_backend(extracted: ExtractedAppImage, *, bridge_linux_path: str) -> Any:
    """Monkey-patch an already-imported port's `builder.wsl_backend` to use PS5RecompHub-v2."""
    import builder
    from builder import wsl_backend

    # Redirect default output folder to a clean user-visible folder (not deep inside AppData).
    out_root = _default_output_root()
    title_id = getattr(builder, "TITLE_ID", "PPSA00000")
    try:
        from builder import ftp_deploy

        ftp_deploy.DEFAULT_TITLE_DIR = out_root / f"{title_id}-vulkan"
    except Exception:
        pass

    try:
        from builder import build_cancel

        cancelled_prefix = getattr(build_cancel, "CANCELLED_PREFIX", None)
        build_cancelled_cls = getattr(build_cancel, "BuildCancelled", RuntimeError)
    except Exception:
        cancelled_prefix = None
        build_cancelled_cls = RuntimeError

    if not cancelled_prefix:
        cancelled_prefix = getattr(wsl_backend, "CANCELLED_PREFIX", "__PS5_CANCELLED__ ")

    # Point backend constants to the shared universal distro.
    wsl_backend.DISTRO = DISTRO
    wsl_backend.USER = WSL_USER
    wsl_backend.MARKER = MARKER
    wsl_backend.MARKER_PATH = MARKER_PATH

    orig_validate = getattr(wsl_backend, "validate_host_path", lambda path, **kw: None)
    orig_live_progress = getattr(wsl_backend, "_live_progress", lambda line, pct: (pct, line))

    def _validate(path: str | Path, *, allowed_distro: str = DISTRO) -> None:
        return orig_validate(path, allowed_distro=DISTRO)

    def _ensure_distro(progress=None, *, emit=None) -> str:
        # Positional arg is the (pct, msg) progress callback (hub _invoke and Bayonetta ports).
        # TOTK passes a one-argument message callback as emit=.
        if emit is not None and progress is None:
            progress = lambda _pct, msg: emit(msg)  # noqa: E731
        ensure_shared_sdk(progress)
        return DISTRO

    def _invoke(action: str, options: dict[str, Any], progress=None, cancel_file: Path | None = None) -> Any:
        for key in getattr(wsl_backend, "_PATH_OPTION_KEYS", ()):
            if options.get(key) is not None:
                _validate(options[key])

        distro = _ensure_distro(progress)
        mode = "supervisor" if cancel_file is not None else "entry"
        command = [
            "wsl.exe",
            "--distribution",
            distro,
            "--user",
            WSL_USER,
            "--cd",
            extracted.linux_project_root,
            "--exec",
            "/usr/bin/env",
            f"PS5_UNIVERSAL_WSL_MARKER={MARKER}",
            f"PS5_UNIVERSAL_WSL_MARKER_PATH={MARKER_PATH}",
            f"PS5_UNIVERSAL_SDK_DIR={SHARED_SDK_LINUX_DIR}",
            "/usr/bin/python3",
            "-u",
            bridge_linux_path,
            mode,
        ]
        if mode == "entry":
            command.append(action)

        serialized_options = {
            k: str(v.absolute()) if isinstance(v, Path) else v for k, v in options.items()
        }
        if cancel_file is not None:
            payload = json.dumps(
                {"action": action, "options": serialized_options, "cancel_file": str(cancel_file)}
            )
        else:
            payload = json.dumps(serialized_options)

        tail: deque[bytes] = deque(maxlen=40)
        cancelled = None
        result = None
        pct = 3
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise RuntimeError(f"Unable to start PS5RecompHub WSL worker: {exc}") from exc

        result_prefix = getattr(wsl_backend, "RESULT", "RESULT ")
        progress_prefix = getattr(wsl_backend, "PROGRESS", "PROGRESS ")

        with proc:
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write((payload + "\n").encode("utf-8"))
                proc.stdin.close()
            except BrokenPipeError:
                pass
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line.startswith(result_prefix):
                    result = json.loads(line[len(result_prefix) :])
                elif cancelled_prefix and line.startswith(cancelled_prefix):
                    cancelled = json.loads(line[len(cancelled_prefix) :])
                elif line.startswith(progress_prefix):
                    next_pct, message = json.loads(line[len(progress_prefix) :])
                    pct = max(pct, int(next_pct))
                    if action in ("build", "ffpkg"):
                        pct, message = orig_live_progress(message, pct)
                    if progress:
                        progress(pct, message)
                elif raw.strip():
                    tail.append(raw)

        if cancelled is not None:
            raise build_cancelled_cls(cancelled)
        if proc.returncode:
            detail = "\n".join(decode_wsl(item) for item in tail)
            raise RuntimeError(detail or f"Universal WSL worker failed (exit {proc.returncode}).")
        return result

    wsl_backend.validate_host_path = _validate
    wsl_backend.ensure_private_distro = _ensure_distro
    wsl_backend._invoke = _invoke
    return wsl_backend


def launch_extracted_appimage(
    extracted: ExtractedAppImage,
    *,
    check_only: bool = False,
    gui_args: list[str] | None = None,
) -> int:
    """Import the port's `builder`, patch its WSL backend, and either run check or launch GUI."""
    win_root = str(extracted.windows_project_root.resolve())
    if win_root not in sys.path:
        sys.path.insert(0, win_root)
    scripts_dir = extracted.windows_project_root / "scripts"
    if scripts_dir.is_dir():
        s = str(scripts_dir.resolve())
        if s not in sys.path:
            sys.path.append(s)

    os.environ["PS5_UNIVERSAL_WSL_DISTRO"] = DISTRO
    os.environ["PS5_UNIVERSAL_WSL_USER"] = WSL_USER
    os.environ["PS5_UNIVERSAL_SDK_DIR"] = SHARED_SDK_LINUX_DIR

    bridge_path = _bridge_linux_path()
    wsl_backend = patch_port_backend(extracted, bridge_linux_path=bridge_path)

    if check_only:
        res = wsl_backend._invoke(
            "check",
            {},
            progress=lambda pct, msg: print(f"[{pct}%] {msg}", flush=True),
        )
        print(json.dumps(res, indent=2), flush=True)
        return 0

    import inspect
    from builder import gui as port_gui

    for fn_name in ("launch_gui", "run_gui", "main"):
        fn = getattr(port_gui, fn_name, None)
        if callable(fn):
            sig = inspect.signature(fn)
            if len(sig.parameters) == 0:
                return int(fn() or 0)
            return int(fn(gui_args or []) or 0)
    raise RuntimeError(f"No GUI entry function (launch_gui/run_gui/main) found in {port_gui.__file__}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Launch an extracted Linux .AppImage on Windows via PS5RecompHub.")
    parser.add_argument("--appimage", type=Path, help="Path to a Linux .AppImage to extract and launch.")
    parser.add_argument("--linux-root", default="", help="Pre-extracted Linux project root inside PS5RecompHub-v2.")
    parser.add_argument("--win-root", type=Path, default=None, help="Pre-extracted Windows GUI mirror root.")
    parser.add_argument("--check-only", action="store_true", help="Run WSL2 readiness check and exit (JSON output).")
    args, extra = parser.parse_known_args(argv)

    if args.win_root and args.linux_root:
        extracted = ExtractedAppImage(
            cache_id=args.win_root.parent.name,
            appimage_sha256="",
            slug=args.win_root.parent.name,
            linux_project_root=args.linux_root,
            windows_project_root=args.win_root,
            port_config={},
        )
    elif args.appimage:
        if sys.platform != "win32":
            # Native Linux convenience: just execute the AppImage directly!
            os.chmod(args.appimage, args.appimage.stat().st_mode | 0o111)
            return subprocess.call([str(args.appimage), *extra])
        extracted = extract_appimage_windows(
            args.appimage,
            progress=lambda pct, msg: print(f"[{pct}%] {msg}", flush=True),
        )
    else:
        parser.error("Provide --appimage or both --win-root and --linux-root")
        return 2

    return launch_extracted_appimage(extracted, check_only=args.check_only, gui_args=extra)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        from hub import data_home

        tb = traceback.format_exc()
        log_path = data_home() / "last-launch-error.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(tb, encoding="utf-8")
        except OSError:
            pass
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                f"Failed to launch port builder:\n\n{tb[-1200:]}\n\nLog: {log_path}",
                "PS5RecompHub Launch Error",
                0x10,
            )
        raise
