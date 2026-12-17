# ps5-recomp-windows — Universal Linux-side WSL2 entry bridge.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Executed inside PS5RecompHub-v2 to bridge ANY port's builder.wsl_entry / wsl_supervisor.

Why this exists:
Existing port AppImages hardcode per-port WSL2 distro markers (e.g.
`/etc/fefw-builder-image`) and expect `ps5-kit-v1.tar.zst` next to `PROJECT_ROOT`.
This thin bridge runs inside `PS5RecompHub-v2` with cwd=<extracted port project root>,
injects `_pydeps/` into `sys.path`/`PYTHONPATH`, overrides the marker & shared SDK
resolver to point to `PS5RecompHub-v2` (`/etc/ps5recomp-hub-v2`) and `/home/ps5builder/.cache/ps5-kit-v1`,
and then delegates unmodified to the port's own `builder.wsl_entry` or `builder.wsl_supervisor`.

Works 100% backwards-compatibly with EVERY existing Cloudiny Linux `.AppImage`!
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

UNIVERSAL_MARKER = os.environ.get("PS5_UNIVERSAL_WSL_MARKER", "ps5recomp-hub-v2")
UNIVERSAL_MARKER_PATH = Path(os.environ.get("PS5_UNIVERSAL_WSL_MARKER_PATH", "/etc/ps5recomp-hub-v2"))
UNIVERSAL_SDK_DIR = Path(
    os.environ.get("PS5_UNIVERSAL_SDK_DIR", str(Path.home() / ".cache" / "ps5-kit-v1"))
)


def _prepare_port_env(project_root: Path) -> None:
    """Expose the extracted AppImage's project root & _pydeps to Python and child scripts."""
    pydeps = project_root / "_pydeps"
    for candidate in (project_root, pydeps):
        if candidate.is_dir():
            s = str(candidate)
            if s not in sys.path:
                sys.path.insert(0, s)

    existing_pp = os.environ.get("PYTHONPATH", "")
    parts = [str(project_root)]
    if pydeps.is_dir():
        parts.append(str(pydeps))
    if existing_pp:
        parts.append(existing_pp)
    os.environ["PYTHONPATH"] = ":".join(parts)

    if UNIVERSAL_SDK_DIR.is_dir():
        os.environ["PS5_SDK_SRC"] = str(UNIVERSAL_SDK_DIR)
        os.environ["PS5_UNIVERSAL_SDK_DIR"] = str(UNIVERSAL_SDK_DIR)


def _patch_port_modules() -> tuple[Any, Any]:
    """Patch the port's builder.wsl_entry & builder.bundled_sdk in-memory for universal execution."""
    import builder
    from builder import bundled_sdk, wsl_backend, wsl_entry

    env_prefix = getattr(builder, "ENV_PREFIX", "")
    if env_prefix and UNIVERSAL_SDK_DIR.is_dir():
        os.environ[f"{env_prefix}_PS5_SDK_SRC"] = str(UNIVERSAL_SDK_DIR)
        os.environ[f"{env_prefix}_APPIMAGE_ROOT"] = str(Path.cwd())

    # Override marker validation so PS5RecompHub-v2 is accepted by any port AppImage.
    wsl_backend.MARKER = UNIVERSAL_MARKER
    wsl_backend.MARKER_PATH = str(UNIVERSAL_MARKER_PATH)
    wsl_entry.MARKER = UNIVERSAL_MARKER
    wsl_entry.IMAGE_MARKER_PATH = UNIVERSAL_MARKER_PATH

    def _shared_sdk() -> Path | None:
        if (UNIVERSAL_SDK_DIR / "tools" / "bin" / "clang").is_file():
            return UNIVERSAL_SDK_DIR
        return None

    bundled_sdk.installed_sdk = _shared_sdk
    wsl_entry.installed_sdk = _shared_sdk
    return wsl_backend, wsl_entry


def run_entry(action: str, payload: dict[str, Any]) -> int:
    _prepare_port_env(Path.cwd())
    wsl_backend, wsl_entry = _patch_port_modules()
    result = wsl_entry.dispatch(action, payload)
    print(wsl_backend.RESULT + json.dumps(result), flush=True)
    return 0


def run_supervisor(data: dict[str, Any], bridge_script: Path) -> int:
    _prepare_port_env(Path.cwd())
    _patch_port_modules()
    from builder import wsl_supervisor

    action = str(data.get("action", "build"))
    child_cmd = [
        sys.executable,
        "-u",
        str(bridge_script),
        "entry",
        action,
    ]
    kwargs: dict[str, Any] = {"child_command": child_cmd}
    parameters = inspect.signature(wsl_supervisor.supervise).parameters
    if "action" in parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        kwargs["action"] = action

    return int(wsl_supervisor.supervise(data["options"], data["cancel_file"], **kwargs))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("[err] Usage: wsl_entry_bridge.py <entry|supervisor> [action]", flush=True)
        return 2

    mode = args[0]
    raw_line = sys.stdin.readline()
    if not raw_line.strip():
        print("[err] Empty JSON request on stdin", flush=True)
        return 2

    try:
        payload = json.loads(raw_line)
        if mode == "entry":
            if len(args) < 2:
                raise ValueError("Missing action argument for entry mode")
            return run_entry(args[1], payload)
        if mode == "supervisor":
            return run_supervisor(payload, Path(__file__).resolve())
        raise ValueError(f"Unknown bridge mode: {mode!r}")
    except Exception as exc:
        tb_lines = [ln for ln in traceback.format_exc().strip().splitlines() if ln.strip()]
        tail_tb = "\n".join(tb_lines[-8:])
        print(f"[err] {type(exc).__name__}: {exc}", flush=True)
        if tail_tb:
            print(tail_tb, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
