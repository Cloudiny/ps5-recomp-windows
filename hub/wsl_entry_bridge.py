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

import builtins
import importlib
import inspect
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import traceback
import types
from pathlib import Path
from typing import Any

try:  # imported as ``hub.wsl_entry_bridge`` (tests) or run as a script inside WSL
    from hub import wsl_accel
except ImportError:  # pragma: no cover - script mode: hub/ itself is sys.path[0]
    import wsl_accel  # type: ignore[no-redef]

UNIVERSAL_MARKER = os.environ.get("PS5_UNIVERSAL_WSL_MARKER", "ps5recomp-hub-v2")
UNIVERSAL_MARKER_PATH = Path(os.environ.get("PS5_UNIVERSAL_WSL_MARKER_PATH", "/etc/ps5recomp-hub-v2"))
UNIVERSAL_SDK_DIR = Path(
    os.environ.get("PS5_UNIVERSAL_SDK_DIR", str(Path.home() / ".cache" / "ps5-kit-v1"))
)

HUB_PROGRESS_PREFIX = "__HUB_PROGRESS__ "
HUB_RESULT_PREFIX = "__HUB_RESULT__ "
HUB_CANCELLED_PREFIX = "__HUB_CANCELLED__ "

_INTERACTIVE_PROMPT_MARKERS = (
    "enter number",
    "select game archive",
    "choose an option",
    "select dump",
)


def _prepare_port_env(project_root: Path) -> None:
    """Expose the extracted AppImage's project root, pydeps/_pydeps & ABI-compatible site-packages."""
    cur_py = f"python{sys.version_info.major}.{sys.version_info.minor}"
    front_dirs: list[Path] = [d for d in (project_root / "_pydeps", project_root / "pydeps") if d.is_dir()]
    fallback_dirs: list[Path] = []
    for base in (project_root / "python" / "lib", project_root.parent.parent / "lib"):
        if base.is_dir():
            for sp in sorted(base.glob("python*/site-packages")):
                if not sp.is_dir():
                    continue
                if sp.parent.name == cur_py:
                    if sp not in front_dirs:
                        front_dirs.append(sp)
                elif sp not in fallback_dirs:
                    # Different CPython minor ABI (e.g. 3.13 wheel on Ubuntu 3.12):
                    # append after system dist-packages so native .so modules like zstandard
                    # are never shadowed by an ABI-incompatible wheel.
                    fallback_dirs.append(sp)
    for candidate in (project_root, *front_dirs):
        if candidate.is_dir():
            s = str(candidate)
            if s not in sys.path:
                sys.path.insert(0, s)
    for candidate in fallback_dirs:
        s = str(candidate)
        if s not in sys.path:
            sys.path.append(s)

    existing_pp = os.environ.get("PYTHONPATH", "")
    parts = [str(project_root), *(str(d) for d in front_dirs)]
    if existing_pp:
        parts.append(existing_pp)
    parts.extend(str(d) for d in fallback_dirs)
    os.environ["PYTHONPATH"] = ":".join(parts)

    if UNIVERSAL_SDK_DIR.is_dir():
        os.environ["PS5_SDK_SRC"] = str(UNIVERSAL_SDK_DIR)
        os.environ["PS5_UNIVERSAL_SDK_DIR"] = str(UNIVERSAL_SDK_DIR)

    # Expose unversioned host clang/clang++/lld/llvm-ar from system LLVM first (so clang and
    # clang++ always match versions), with ps5-kit/tools/bin as fallback.
    extra_bins = (
        Path("/usr/lib/llvm-20/bin"),
        Path("/usr/lib/llvm-19/bin"),
        Path("/usr/lib/llvm-18/bin"),
        UNIVERSAL_SDK_DIR / "tools" / "bin",
    )
    cur_path_parts = [p for p in os.environ.get("PATH", "").split(":") if p]
    for bdir in extra_bins:
        sdir = str(bdir)
        if bdir.is_dir() and sdir not in cur_path_parts:
            cur_path_parts.append(sdir)
    os.environ["PATH"] = ":".join(cur_path_parts)
    if not os.environ.get("PS5_SHADER_WORKERS"):
        avail_gib = read_linux_mem_available_gib()
        if avail_gib is not None and avail_gib < 16.0:
            os.environ["PS5_SHADER_WORKERS"] = str(compute_safe_shader_workers(avail_gib))
    _ensure_backports_zstd_compat()


def read_linux_mem_available_gib(meminfo_path: Path = Path("/proc/meminfo")) -> float | None:
    """Return available (or total fallback) Linux/WSL2 RAM in GiB from ``/proc/meminfo``."""
    try:
        raw = meminfo_path.read_text(encoding="ascii", errors="ignore")
    except OSError:
        return None
    avail_kb: int | None = None
    total_kb: int | None = None
    for line in raw.splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                avail_kb = int(parts[1])
        elif line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                total_kb = int(parts[1])
    chosen = avail_kb if avail_kb is not None else total_kb
    if chosen is None or chosen <= 0:
        return None
    return chosen / float(1024 * 1024)


def compute_safe_shader_workers(avail_gib: float | None, cpu_cores: int | None = None) -> int:
    """Cap parallel ``ps5_shader_prep`` workers by both CPU cores and available RAM (~1.8 GiB/worker)."""
    cores = max(1, int(cpu_cores or os.cpu_count() or 4))
    by_cpu = min(8, max(2, cores // 2))
    if avail_gib is None or avail_gib <= 0:
        return min(by_cpu, 2)
    by_ram = max(1, int(avail_gib // 1.8))
    return max(1, min(by_cpu, by_ram))


def format_oom_hint(detail: str, *, is_windows: bool | None = None) -> str:
    """Append an actionable OOM/WSL2 ``.wslconfig`` hint when a build dies from ``SIGKILL`` (rc -9 / 137)."""
    txt = str(detail or "")
    low = txt.lower()
    is_oom = any(
        tok in low
        for tok in (
            "sigkill",
            "signals.sigkill",
            "returncode -9",
            "rc=-9",
            "exit code -9",
            "exit code 137",
            "rc=137",
            "out of memory",
        )
    )
    if not is_oom or ".wslconfig" in low or "out-of-memory (sigkill)" in low:
        return txt
    win = (sys.platform == "win32") if is_windows is None else bool(is_windows)
    if win:
        hint = (
            "\n\n[Hint] Out-of-memory (SIGKILL: 9) inside WSL2 — WSL2 defaults to 50% of Windows RAM. "
            "Close heavy apps, add to %USERPROFILE%\\.wslconfig:\n"
            "  [wsl2]\n  memory=10GB\n  swap=8GB\n"
            "then run 'wsl --shutdown' in PowerShell and retry the build."
        )
    else:
        hint = (
            "\n\n[Hint] Out-of-memory (SIGKILL: 9) during build — close heavy apps, add swap space, "
            "or set PS5_SHADER_WORKERS=2 before launching PS5RecompHub."
        )
    return txt + hint


def _ensure_backports_zstd_compat() -> None:
    """Expose ``backports.zstd`` on native Linux hosts (e.g. SteamOS/Arch Python 3.13/3.14).

    Ports such as ``orbitals`` import ``from backports import zstd`` inside ``builder/wsl_entry.py``.
    On Python 3.14+, ``compression.zstd`` provides the exact same PEP 784 stdlib API; on older
    Pythons without the ``backports.zstd`` wheel, fall back to ``zstandard`` or the ``zstd`` CLI.
    """
    try:
        importlib.import_module("backports.zstd")
        return
    except ImportError:
        pass

    zstd_mod: Any = None
    try:
        zstd_mod = importlib.import_module("compression.zstd")
    except ImportError:
        zstd_mod = None

    if zstd_mod is None:
        try:
            import zstandard as _zstandard

            shim = types.ModuleType("backports.zstd")
            shim.compress = lambda data, level=3: _zstandard.ZstdCompressor(level=level).compress(data)  # type: ignore[attr-defined]
            shim.decompress = lambda data: _zstandard.ZstdDecompressor().decompress(data)  # type: ignore[attr-defined]
            shim.open = _zstandard.open  # type: ignore[attr-defined]
            shim.ZstdCompressor = _zstandard.ZstdCompressor  # type: ignore[attr-defined]
            shim.ZstdDecompressor = _zstandard.ZstdDecompressor  # type: ignore[attr-defined]
            zstd_mod = shim
        except ImportError:
            zstd_mod = None

    if zstd_mod is None and shutil.which("zstd"):
        shim = types.ModuleType("backports.zstd")

        def _cli_compress(data: bytes, level: int = 3) -> bytes:
            res = subprocess.run(
                ["zstd", f"-{int(level)}", "-q", "-c"],
                input=data,
                capture_output=True,
                check=True,
            )
            return res.stdout

        def _cli_decompress(data: bytes) -> bytes:
            res = subprocess.run(
                ["zstd", "-d", "-q", "-c"],
                input=data,
                capture_output=True,
                check=True,
            )
            return res.stdout

        shim.compress = _cli_compress  # type: ignore[attr-defined]
        shim.decompress = _cli_decompress  # type: ignore[attr-defined]
        zstd_mod = shim

    if zstd_mod is None:
        return

    bp_pkg = sys.modules.get("backports")
    if bp_pkg is None:
        try:
            bp_pkg = importlib.import_module("backports")
        except ImportError:
            bp_pkg = types.ModuleType("backports")
            bp_pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules["backports"] = bp_pkg
    setattr(bp_pkg, "zstd", zstd_mod)
    sys.modules["backports.zstd"] = zstd_mod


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


def _read_port_config(project_root: Path) -> dict[str, Any]:
    cfg_path = project_root / "port_config.json"
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            pass
    return {}


def _ensure_native_marker_file() -> Path:
    if UNIVERSAL_MARKER_PATH.is_file():
        try:
            if UNIVERSAL_MARKER_PATH.read_text(encoding="ascii").strip() == UNIVERSAL_MARKER:
                return UNIVERSAL_MARKER_PATH
        except OSError:
            pass
    tmp_dir = Path(tempfile.gettempdir())
    marker_file = tmp_dir / "ps5recomp-hub-v2-marker"
    tmp_marker = tmp_dir / f".ps5recomp-hub-v2-marker.{os.getpid()}.tmp"
    tmp_marker.write_text(f"{UNIVERSAL_MARKER}\n", encoding="ascii")
    os.replace(tmp_marker, marker_file)
    os.environ["PS5_UNIVERSAL_WSL_MARKER"] = UNIVERSAL_MARKER
    os.environ["PS5_UNIVERSAL_WSL_MARKER_PATH"] = str(marker_file)
    return marker_file


def _patch_port_modules_hub(*, native_linux: bool = False) -> tuple[Any, Any, Any]:
    """Patch any port family's ``builder`` modules in-memory for headless Hub execution."""
    import builder
    from builder import bundled_sdk, wsl_backend, wsl_entry

    env_prefix = getattr(builder, "ENV_PREFIX", "")
    if env_prefix and UNIVERSAL_SDK_DIR.is_dir():
        os.environ[f"{env_prefix}_PS5_SDK_SRC"] = str(UNIVERSAL_SDK_DIR)
        os.environ[f"{env_prefix}_APPIMAGE_ROOT"] = str(Path.cwd())

    marker_path = _ensure_native_marker_file() if native_linux else UNIVERSAL_MARKER_PATH

    if hasattr(wsl_backend, "MARKER"):
        wsl_backend.MARKER = UNIVERSAL_MARKER
    if hasattr(wsl_backend, "MARKER_PATH"):
        wsl_backend.MARKER_PATH = str(marker_path)
    if hasattr(wsl_entry, "MARKER"):
        wsl_entry.MARKER = UNIVERSAL_MARKER
    if hasattr(wsl_entry, "MARKER_PATH"):
        wsl_entry.MARKER_PATH = str(marker_path)
    if hasattr(wsl_entry, "IMAGE_MARKER_PATH"):
        wsl_entry.IMAGE_MARKER_PATH = Path(marker_path)

    def _shared_sdk(**_kwargs: Any) -> Path | None:
        if (UNIVERSAL_SDK_DIR / "tools" / "bin" / "clang").is_file():
            return UNIVERSAL_SDK_DIR
        return None

    bundled_sdk.installed_sdk = _shared_sdk
    if hasattr(wsl_entry, "installed_sdk"):
        wsl_entry.installed_sdk = _shared_sdk

    if native_linux:
        platform.release = lambda: "6.8.0-microsoft-standard-WSL2"  # type: ignore[assignment]
        platform.machine = lambda: "x86_64"  # type: ignore[assignment]
        if hasattr(wsl_entry, "convert"):
            wsl_entry.convert = lambda _direction, path: str(path)
        if hasattr(wsl_entry, "convert_win_to_wsl"):
            wsl_entry.convert_win_to_wsl = lambda path, **_kw: str(path)
        if hasattr(wsl_entry, "convert_cli_args"):
            wsl_entry.convert_cli_args = lambda args, **_kw: list(args)
        try:
            from builder import wsl_supervisor

            if hasattr(wsl_supervisor, "linux_path"):
                wsl_supervisor.linux_path = lambda path: Path(path)
        except ImportError:
            pass

    return builder, wsl_backend, wsl_entry


def _detect_cancelled_prefixes(wsl_backend: Any) -> tuple[str, ...]:
    prefixes: list[str] = []
    try:
        from builder import build_cancel

        for attr in ("CANCELLED_PREFIX", "CANCELLED"):
            val = getattr(build_cancel, attr, None)
            if isinstance(val, str) and val and val not in prefixes:
                prefixes.append(val)
    except ImportError:
        pass
    for attr in ("CANCELLED_PREFIX", "CANCELLED"):
        val = getattr(wsl_backend, attr, None)
        if isinstance(val, str) and val and val not in prefixes:
            prefixes.append(val)
    if "__PS5_CANCELLED__ " not in prefixes:
        prefixes.append("__PS5_CANCELLED__ ")
    return tuple(prefixes)


def _normalize_result_payload(
    raw: Any,
    *,
    options: dict[str, Any],
    port_config: dict[str, Any],
) -> dict[str, Any]:
    title_dir = str(options.get("title_dir") or "")
    ffpkg_path: str | None = None
    if isinstance(raw, str):
        if raw.lower().endswith(".ffpkg"):
            ffpkg_path = raw
        elif raw.lower().endswith("eboot.bin") and not title_dir:
            title_dir = str(Path(raw).parent)
        elif not title_dir and raw:
            title_dir = raw
    if ffpkg_path is None and options.get("pack_ffpkg") and options.get("out_ffpkg"):
        cand = str(options["out_ffpkg"])
        if Path(cand).is_file():
            ffpkg_path = cand
    return {
        "ok": True,
        "title_dir": title_dir,
        "ffpkg_path": ffpkg_path,
        "port_config": port_config,
        "raw": raw,
    }


def _estimate_cli_pct(line: str, current_pct: int) -> int:
    lower = line.lower()
    if any(tok in lower for tok in ("ffpkg", "sce_sys", "artwork", "pack")):
        return max(current_pct, 85)
    if any(tok in lower for tok in ("shader", "spirv", "pipeline")):
        return max(current_pct, 70)
    if any(tok in lower for tok in ("clang", "compile", "link", "eboot", "recomp")):
        return max(current_pct, 40)
    if any(tok in lower for tok in ("dump", "extract", "romfs", "exefs", "keys")):
        return max(current_pct, 15)
    return min(95, max(current_pct + 2, 10))


class _HubLineTranslator:
    """Line-buffered stdout interceptor normalizing legacy Family A/B/C lines to ``__HUB_*__``."""

    def __init__(
        self,
        target: Any,
        *,
        progress_prefix: str | None = None,
        result_prefix: str | None = None,
        cancelled_prefixes: tuple[str, ...] = (),
        options: dict[str, Any] | None = None,
        port_config: dict[str, Any] | None = None,
        cancel_file: Path | None = None,
        family_c: bool = False,
    ) -> None:
        self._target = target
        self._progress_prefix = progress_prefix
        self._result_prefix = result_prefix
        self._cancelled_prefixes = cancelled_prefixes
        self._options = options or {}
        self._port_config = port_config or {}
        self._cancel_file = cancel_file
        self._family_c = family_c
        self._buf = ""
        self._pct = 5
        self.interactive_prompt_error: str | None = None
        self.result_emitted = False

    def write(self, data: str) -> int:
        if not data:
            return 0
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._emit_line(line.rstrip("\r"))
        return len(data)

    def flush(self) -> None:
        if self._buf:
            self._emit_line(self._buf.rstrip("\r"))
            self._buf = ""
        self._target.flush()

    def _read_cancel_mode(self) -> str:
        if self._cancel_file is not None and self._cancel_file.is_file():
            try:
                raw = self._cancel_file.read_text(encoding="ascii").strip()
                if raw in ("keep", "discard", "clean"):
                    return "clean" if raw == "discard" else raw
            except OSError:
                pass
        return "keep"

    def _emit_line(self, line: str) -> None:
        if line.startswith((HUB_PROGRESS_PREFIX, HUB_RESULT_PREFIX, HUB_CANCELLED_PREFIX)):
            if line.startswith(HUB_RESULT_PREFIX):
                self.result_emitted = True
            self._target.write(line + "\n")
            self._target.flush()
            return

        if self._progress_prefix and line.startswith(self._progress_prefix):
            try:
                pct, msg = json.loads(line[len(self._progress_prefix) :])
                self._pct = max(self._pct, int(pct))
                self._target.write(
                    HUB_PROGRESS_PREFIX + json.dumps({"pct": int(pct), "message": str(msg)}) + "\n"
                )
                self._target.flush()
                return
            except Exception:
                pass

        if self._result_prefix and line.startswith(self._result_prefix):
            try:
                raw = json.loads(line[len(self._result_prefix) :])
                norm = _normalize_result_payload(
                    raw, options=self._options, port_config=self._port_config
                )
                self.result_emitted = True
                self._target.write(HUB_RESULT_PREFIX + json.dumps(norm) + "\n")
                self._target.flush()
                return
            except Exception:
                pass

        for cp in self._cancelled_prefixes:
            if line.startswith(cp):
                raw_msg: Any
                try:
                    raw_msg = json.loads(line[len(cp) :])
                except Exception:
                    raw_msg = line[len(cp) :]
                msg = raw_msg.get("message", str(raw_msg)) if isinstance(raw_msg, dict) else str(raw_msg)
                self._target.write(
                    HUB_CANCELLED_PREFIX
                    + json.dumps({"mode": self._read_cancel_mode(), "message": msg})
                    + "\n"
                )
                self._target.flush()
                return

        if self._family_c:
            lower = line.lower()
            if any(marker in lower for marker in _INTERACTIVE_PROMPT_MARKERS):
                self.interactive_prompt_error = (
                    f"Interactive prompt detected ({line}). Open Classic Builder ↗ to run this step interactively."
                )
            elif line.strip():
                self._pct = _estimate_cli_pct(line, self._pct)
                self._target.write(
                    HUB_PROGRESS_PREFIX + json.dumps({"pct": self._pct, "message": line}) + "\n"
                )

        if line:
            self._target.write(line + "\n")
            self._target.flush()


def _has_main_binary(exefs_dir: Path) -> bool:
    try:
        for child in exefs_dir.iterdir():
            if child.is_file() and child.name.lower() == "main":
                return True
    except OSError:
        return False
    return False


def _find_child_ci(parent: Path, name_lower: str) -> Path | None:
    try:
        for child in sorted(parent.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name.lower() == name_lower:
                return child
    except OSError:
        return None
    return None


def find_decrypted_dump_dirs(root: Path, *, max_depth: int = 2) -> tuple[Path | None, Path | None]:
    """Locate decrypted ``exefs`` and ``romfs`` folders case-insensitively up to *max_depth* levels.

    Handles common Windows/NxDumpTool/Ryujinx casings (``ExeFS`` / ``RomFS``) on case-sensitive
    Linux/WSL2 ext4 filesystems, nested ``<title_id>/ExeFS`` folders, ``updates/<ver>/exefs``
    overlays, and users accidentally pointing directly at ``exefs/``.
    """
    if not root.exists() or not root.is_dir():
        return None, None

    # User pointed directly at exefs/ (e.g. .../ExeFS)
    if root.name.lower() == "exefs" and _has_main_binary(root):
        return root, _find_child_ci(root.parent, "romfs")

    # Depth 0 (direct children of root)
    direct_exefs = _find_child_ci(root, "exefs")
    direct_romfs = _find_child_ci(root, "romfs")
    if direct_exefs is not None and (_has_main_binary(direct_exefs) or direct_romfs is not None):
        return direct_exefs, direct_romfs

    # BFS up to max_depth intermediate folder levels below root (e.g. <title_id>/ExeFS or updates/<ver>/ExeFS)
    exefs_candidates: list[tuple[int, int, int, Path]] = []
    romfs_candidates: list[tuple[int, str, Path]] = []

    def _walk(cur: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            low = child.name.lower()
            if low == "exefs":
                has_main = 1 if _has_main_binary(child) else 0
                in_updates = 1 if any(p.lower() == "updates" for p in child.relative_to(root).parts[:-1]) else 0
                # Prefer: has_main (desc), updates/ (desc), shallow depth (asc), highest version path (desc via sort)
                exefs_candidates.append((has_main, in_updates, -depth, child))
            elif low == "romfs":
                romfs_candidates.append((depth, str(child), child))
            elif depth < max_depth:
                _walk(child, depth + 1)

    _walk(root, 0)

    chosen_exefs: Path | None = direct_exefs
    if exefs_candidates:
        # Sort by: has_main desc, in_updates desc, -depth desc (shallower wins), name desc (higher update ver wins)
        exefs_candidates.sort(key=lambda t: (t[0], t[1], t[2], str(t[3]).lower()), reverse=True)
        chosen_exefs = exefs_candidates[0][3]

    chosen_romfs: Path | None = direct_romfs
    if chosen_romfs is None and chosen_exefs is not None:
        sib = _find_child_ci(chosen_exefs.parent, "romfs")
        if sib is not None:
            chosen_romfs = sib
    if chosen_romfs is None and romfs_candidates:
        romfs_candidates.sort(key=lambda t: (t[0], t[1].lower()))
        chosen_romfs = romfs_candidates[0][2]

    return chosen_exefs, chosen_romfs


DECRYPTED_CONTAINER_EXTS: tuple[str, ...] = (".nup", ".nx")


def find_decrypted_nup_file(root: Path) -> Path | None:
    """Return a decrypted ``.nup`` / ``.nx`` container file from *root* (file or single-container dir)."""
    if not root.is_dir():
        if root.suffix.lower() in DECRYPTED_CONTAINER_EXTS:
            return root
        return None
    try:
        matches = sorted(
            (
                child
                for child in root.iterdir()
                if child.is_file() and child.suffix.lower() in DECRYPTED_CONTAINER_EXTS
            ),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        return None
    return matches[0] if len(matches) == 1 else None


def _derive_family_c_cli_args(action: str, options: dict[str, Any]) -> list[str]:
    if action == "check":
        return ["--check"]
    args: list[str] = []
    title_dir = options.get("title_dir")
    if title_dir:
        args.extend(["--out", str(Path(str(title_dir)).parent)])
    gp_raw = options.get("game_dir") or options.get("game_input")
    gp = Path(str(gp_raw)) if gp_raw else None
    exefs_opt = options.get("exefs_dir")
    romfs_opt = options.get("romfs_dir")

    if exefs_opt:
        args.extend(["--exefs", str(exefs_opt)])
        if romfs_opt:
            args.extend(["--romfs", str(romfs_opt)])
    elif gp is not None:
        if gp.suffix.lower() in DECRYPTED_CONTAINER_EXTS and not gp.is_dir():
            args.extend(["--nup", str(gp)])
        elif gp.is_file():
            if not options.get("deploy_only"):
                raise RuntimeError(
                    f"Unsupported game dump file '{gp.name}' ({gp.suffix or 'no extension'}). "
                    "Select a decrypted game dump folder containing 'exefs/' + 'romfs/' "
                    "(case-insensitive, e.g. ExeFS/ + RomFS/) or a decrypted .nup / .nx container. "
                    "Encrypted .nsp/.xci/.nsz files and .zip archives must be unpacked first."
                )
        else:
            found_exefs, found_romfs = find_decrypted_dump_dirs(gp)
            exefs_val = str(found_exefs) if found_exefs is not None else None
            romfs_val = romfs_opt or (str(found_romfs) if found_romfs is not None else None)
            if exefs_val:
                args.extend(["--exefs", str(exefs_val)])
                if romfs_val:
                    args.extend(["--romfs", str(romfs_val)])
            else:
                found_nup = find_decrypted_nup_file(gp)
                if found_nup is not None:
                    args.extend(["--nup", str(found_nup)])
                elif gp.exists() and not options.get("deploy_only"):
                    raise RuntimeError(
                        f"Could not find a decrypted 'exefs/' folder or single .nup/.nx container inside '{gp}'. "
                        "Select the decrypted game dump folder containing 'exefs/' (with 'main') and 'romfs/' "
                        "(case-insensitive, e.g. ExeFS/ + RomFS/), or a decrypted .nup / .nx file. "
                        "Encrypted .nsp/.xci/.nsz files must be unpacked first."
                    )
                elif romfs_val:
                    args.extend(["--romfs", str(romfs_val)])
    elif romfs_opt:
        args.extend(["--romfs", str(romfs_opt)])
    if options.get("res"):
        args.extend(["--res", str(options["res"])])
    if options.get("hz"):
        args.extend(["--hz", str(options["hz"])])
    if options.get("frame_gen"):
        args.extend(["--frame-gen", str(options["frame_gen"])])
    if options.get("eboot_only"):
        args.append("--eboot-only")
    elif options.get("include_shaders"):
        args.append("--pretranslate-shaders")
    if not options.get("include_prompts", True):
        args.append("--no-prompts")
    if options.get("jobs"):
        args.extend(["--jobs", str(options["jobs"])])
    return args


def run_hub_entry(action: str, payload: dict[str, Any], *, native_linux: bool = False) -> int:
    _prepare_port_env(Path.cwd())
    builder, wsl_backend, wsl_entry = _patch_port_modules_hub(native_linux=native_linux)
    port_config = _read_port_config(Path.cwd())

    options = dict(payload.get("options") if isinstance(payload.get("options"), dict) else payload)
    sig = inspect.signature(wsl_entry.dispatch)
    is_family_c = "cli_args" in sig.parameters

    # Family B (orbitals) maps Hub 'ffpkg' requests to 'build' + pack_ffpkg=True
    # and unpacks **options directly into cli.run_full_build / cli.collect_readiness.
    port_slug = str(port_config.get("slug") or getattr(builder, "PORT_SLUG", "") or "").lower()
    title_id = str(port_config.get("title_id") or getattr(builder, "TITLE_ID", "") or "").upper()
    is_family_b = not is_family_c and (port_slug == "orbitals" or title_id == "PPSA99201")
    if is_family_b:
        if action == "ffpkg":
            action = "build"
            options["pack_ffpkg"] = True
        for meta_key in ("family", "action", "ffpkg_out"):
            options.pop(meta_key, None)
        try:
            from builder import cli as port_cli  # type: ignore[import-not-found]

            target_fn = (
                getattr(port_cli, "collect_readiness", None)
                if action == "check"
                else getattr(port_cli, "run_full_build", None)
            )
            if callable(target_fn):
                params = inspect.signature(target_fn).parameters
                has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                if has_varkw:
                    options = {k: v for k, v in options.items() if v is not None}
                else:
                    accepted = set(params.keys())
                    # Keep title_dir because orbitals wsl_entry reads options["title_dir"] before dispatching
                    accepted.add("title_dir")
                    options = {k: v for k, v in options.items() if k in accepted and v is not None}
        except Exception:
            pass

    progress_prefix = getattr(wsl_backend, "PROGRESS", None)
    result_prefix = getattr(wsl_backend, "RESULT", None)
    cancelled_prefixes = _detect_cancelled_prefixes(wsl_backend)

    translator = _HubLineTranslator(
        sys.stdout,
        progress_prefix=progress_prefix,
        result_prefix=result_prefix,
        cancelled_prefixes=cancelled_prefixes,
        options=options,
        port_config=port_config,
        family_c=is_family_c,
    )

    def _deny_input(prompt: str = "") -> str:
        if prompt:
            translator.write(prompt + "\n")
        raise RuntimeError(
            "Interactive terminal prompt requested; open Classic Builder ↗ to configure this dump."
        )

    orig_stdout = sys.stdout
    orig_stdin = sys.stdin
    orig_input = builtins.input
    sys.stdout = translator  # type: ignore[assignment]
    sys.stdin = io.StringIO("")
    builtins.input = _deny_input
    try:
        if is_family_c:
            raw_cli = payload.get("cli_args") or options.get("cli_args")
            cli_args = [str(x) for x in raw_cli] if isinstance(raw_cli, list) else _derive_family_c_cli_args(action, options)
            rc = int(wsl_entry.dispatch(cli_args))
            translator.flush()
            if translator.interactive_prompt_error:
                raise RuntimeError(translator.interactive_prompt_error)
            if rc != 0:
                raise RuntimeError(f"Port builder exited with code {rc}")
            norm = _normalize_result_payload(
                {"returncode": rc}, options=options, port_config=port_config
            )
            orig_stdout.write(HUB_RESULT_PREFIX + json.dumps(norm) + "\n")
            orig_stdout.flush()
            return 0

        raw_res = wsl_entry.dispatch(action, options)
        translator.flush()
        if not translator.result_emitted:
            norm = _normalize_result_payload(raw_res, options=options, port_config=port_config)
            orig_stdout.write(HUB_RESULT_PREFIX + json.dumps(norm) + "\n")
            orig_stdout.flush()
        return 0
    finally:
        sys.stdout = orig_stdout
        sys.stdin = orig_stdin
        builtins.input = orig_input


def run_hub_supervisor(
    action: str,
    payload: dict[str, Any],
    bridge_script: Path,
    *,
    native_linux: bool = False,
) -> int:
    _prepare_port_env(Path.cwd())
    builder, wsl_backend, wsl_entry = _patch_port_modules_hub(native_linux=native_linux)
    port_config = _read_port_config(Path.cwd())

    options = dict(payload.get("options") if isinstance(payload.get("options"), dict) else payload)
    cancel_file_raw = payload.get("cancel_file")
    sig_entry = inspect.signature(wsl_entry.dispatch)
    is_family_c = "cli_args" in sig_entry.parameters

    # Family C or check/artwork or missing cancel_file runs directly via run_hub_entry
    if is_family_c or not cancel_file_raw or action not in ("build", "ffpkg"):
        return run_hub_entry(action, payload, native_linux=native_linux)

    try:
        from builder import wsl_supervisor
    except ImportError:
        return run_hub_entry(action, payload, native_linux=native_linux)

    sig_sup = inspect.signature(wsl_supervisor.supervise)
    supports_action = "action" in sig_sup.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_sup.parameters.values()
    )
    effective_action = action
    if not supports_action and action == "ffpkg":
        effective_action = "build"
        options["pack_ffpkg"] = True

    child_mode = "hub_linux_entry" if native_linux else "hub_entry"
    child_cmd = [sys.executable, "-u", str(bridge_script), child_mode, effective_action]

    if not native_linux and hasattr(wsl_supervisor, "linux_path"):
        cancel_path = Path(wsl_supervisor.linux_path(str(cancel_file_raw)))
    else:
        cancel_path = Path(str(cancel_file_raw))
    translator = _HubLineTranslator(
        sys.stdout,
        progress_prefix=getattr(wsl_backend, "PROGRESS", None),
        result_prefix=getattr(wsl_backend, "RESULT", None),
        cancelled_prefixes=_detect_cancelled_prefixes(wsl_backend),
        options=options,
        port_config=port_config,
        cancel_file=cancel_path,
        family_c=False,
    )

    sup_kwargs: dict[str, Any] = {"child_command": child_cmd}
    if native_linux and "convert" in sig_sup.parameters:
        sup_kwargs["convert"] = lambda p: Path(p)
    if supports_action:
        sup_kwargs["action"] = effective_action

    orig_stdout = sys.stdout
    sys.stdout = translator  # type: ignore[assignment]
    try:
        rc = int(wsl_supervisor.supervise(options, str(cancel_file_raw), **sup_kwargs))
        translator.flush()
        return rc
    finally:
        sys.stdout = orig_stdout


class _AccelStdout:
    """Line-buffered stdout wrapper that withholds ``__HUB_RESULT__`` until output sync finished."""

    def __init__(self, target: Any, result_file: Path | None = None) -> None:
        self._target = target
        self._result_file = result_file
        self._buf = ""
        self.result_line: str | None = None
        self.cancelled = False

    def write(self, data: str) -> int:
        if not data:
            return 0
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._line(line.rstrip("\r"))
        return len(data)

    def flush(self) -> None:
        self._target.flush()

    def finish(self) -> None:
        if self._buf:
            self._line(self._buf.rstrip("\r"))
            self._buf = ""
        self._target.flush()

    def _line(self, line: str) -> None:
        if line.startswith(HUB_RESULT_PREFIX):
            self.result_line = line
            if self._result_file is not None:
                tmp = self._result_file.with_name(self._result_file.name + ".tmp")
                tmp.write_text(line, encoding="utf-8")
                os.replace(tmp, self._result_file)
            return
        if line.startswith(HUB_CANCELLED_PREFIX):
            self.cancelled = True
        self._target.write(line + "\n")
        self._target.flush()


def _run_accelerated(
    action: str,
    payload: dict[str, Any],
    run_fn: Any,
    *,
    port_slug: str,
) -> int:
    """Windows/WSL only: run *run_fn* with dump cache + ext4 output staging, then sync back."""
    out = sys.stdout
    if os.environ.get(wsl_accel.ACTIVE_ENV) == "1":
        # Nested child (spawned by a port supervisor): hand the result to the outer bridge.
        result_file = os.environ.get(wsl_accel.RESULT_FILE_ENV, "")
        if not result_file:
            return int(run_fn(payload))
        capture = _AccelStdout(out, Path(result_file))
        sys.stdout = capture  # type: ignore[assignment]
        try:
            return int(run_fn(payload))
        finally:
            capture.finish()
            sys.stdout = out

    def emit(pct: int, msg: str) -> None:
        out.write(HUB_PROGRESS_PREFIX + json.dumps({"pct": int(pct), "message": msg}) + "\n")
        out.flush()

    try:
        ctx = wsl_accel.accelerate_payload(
            action,
            payload,
            slug=port_slug,
            distro=os.environ.get("WSL_DISTRO_NAME", ""),
            emit=emit,
        )
    except wsl_accel.AccelCancelled:
        out.write(
            HUB_CANCELLED_PREFIX
            + json.dumps({"mode": "keep", "message": "Build cancelled while caching the game dump; no output changed."})
            + "\n"
        )
        out.flush()
        return 0

    saved_env = {k: os.environ.get(k) for k in (wsl_accel.ACTIVE_ENV, wsl_accel.RESULT_FILE_ENV)}
    os.environ[wsl_accel.ACTIVE_ENV] = "1"
    if ctx.plan is None:
        try:
            return int(run_fn(ctx.payload))
        finally:
            _restore_env(saved_env)

    fd, result_name = tempfile.mkstemp(prefix="ps5hub-result-", suffix=".txt")
    os.close(fd)
    result_file = Path(result_name)
    result_file.unlink()
    os.environ[wsl_accel.RESULT_FILE_ENV] = str(result_file)
    holder = _AccelStdout(out)
    sys.stdout = holder  # type: ignore[assignment]
    try:
        rc = int(run_fn(ctx.payload))
    finally:
        holder.finish()
        sys.stdout = out
        _restore_env(saved_env)
        nested_line: str | None = None
        if result_file.is_file():
            nested_line = result_file.read_text(encoding="utf-8").strip()
            result_file.unlink(missing_ok=True)

    result_line = holder.result_line or nested_line
    if result_line is not None:
        try:
            raw = json.loads(result_line[len(HUB_RESULT_PREFIX) :])
            if isinstance(raw, dict):
                raw = wsl_accel.rewrite_result_payload(raw, ctx.plan)
            result_line = HUB_RESULT_PREFIX + json.dumps(raw)
        except ValueError:
            pass

    if rc != 0 or holder.cancelled or result_line is None:
        if result_line is not None and not holder.cancelled:
            out.write(result_line + "\n")
            out.flush()
        return rc

    try:
        synced = wsl_accel.finish_staging(ctx, emit=emit)
    except Exception as exc:
        out.write(f"[err] Copying the build output to {ctx.plan.user_root} failed: {exc}\n")
        out.flush()
        return 1
    if not synced:
        out.write(
            HUB_CANCELLED_PREFIX
            + json.dumps(
                {
                    "mode": "keep",
                    "message": (
                        "Build finished but copying the output was cancelled. The complete build is kept "
                        "in the WSL cache and is copied on the next build."
                    ),
                }
            )
            + "\n"
        )
        out.flush()
        return 0
    out.write(result_line + "\n")
    out.flush()
    return 0


def _restore_env(saved: dict[str, str | None]) -> None:
    for key, val in saved.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val


def _accel_port_slug() -> str:
    cfg = _read_port_config(Path.cwd())
    return str(cfg.get("slug") or cfg.get("title_id") or Path.cwd().name)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "[err] Usage: wsl_entry_bridge.py <entry|supervisor|hub_entry|hub_supervisor|hub_linux> [action]",
            flush=True,
        )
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
        if mode == "hub_entry":
            action = args[1] if len(args) >= 2 else str(payload.get("action", "build"))
            return _run_accelerated(
                action,
                payload,
                lambda p: run_hub_entry(action, p, native_linux=False),
                port_slug=_accel_port_slug(),
            )
        if mode == "hub_linux_entry":
            action = args[1] if len(args) >= 2 else str(payload.get("action", "build"))
            return run_hub_entry(action, payload, native_linux=True)
        if mode == "hub_supervisor":
            action = args[1] if len(args) >= 2 else str(payload.get("action", "build"))
            return _run_accelerated(
                action,
                payload,
                lambda p: run_hub_supervisor(action, p, Path(__file__).resolve(), native_linux=False),
                port_slug=_accel_port_slug(),
            )
        if mode == "hub_linux":
            action = args[1] if len(args) >= 2 else str(payload.get("action", "build"))
            return run_hub_supervisor(action, payload, Path(__file__).resolve(), native_linux=True)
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
