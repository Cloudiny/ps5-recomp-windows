# ps5-recomp-windows — Unified headless multi-family PS5 build runner & 6-stage mapper.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless Family A/B/C build orchestration across Windows WSL2 and native Linux."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QThread, pyqtSignal

from hub import CODEBERG_BASE_URL, DISTRO, MARKER, MARKER_PATH, SHARED_SDK_LINUX_DIR, WSL_USER, data_home, default_output_root, hub_root
from hub.artwork import source_cover_path, staged_artwork_dir
from hub.catalog import (
    PortEntry,
    cached_appimage_for,
    download_appimage,
    format_resolution_summary,
    get_custom_cover,
    port_supports_fps_hud,
    port_supports_framegen,
    port_supports_hud_position,
    resolve_default_fps_cap,
    resolve_default_fps_hud,
    resolve_default_framegen,
    resolve_default_hud_pos,
    resolve_default_render_res,
    resolve_default_resolution,
    resolve_default_upscaler,
    resolve_latest_appimage,
)
from hub.game_input import FOLDER_LAYOUTS, find_game_root, game_input_problem, resolve_game_input
from hub.ps5_ftp import (
    PS5ConnectionConfig,
    deploy_ffpkg,
    deploy_title,
    inspect_shader_pack_file,
    load_ps5_config,
    resolve_data_slug,
    validate_built_shader_packs,
)
from hub.wsl_entry_bridge import (
    DECRYPTED_CONTAINER_EXTS,
    find_decrypted_dump_dirs,
    find_decrypted_nup_file,
    format_oom_hint,
)
from hub.wsl_runtime import (
    DumpStreamCancelled,
    ExtractedAppImage,
    decode_wsl,
    ensure_linux_ps5_kit,
    extract_appimage_linux,
    extract_appimage_windows,
    stream_dump_to_wsl_cache,
)

BUILD_STAGES: tuple[str, ...] = (
    "Engine",
    "Dump",
    "Build",
    "Shaders",
    "Pack",
    "Deploy",
)

_HUB_PROGRESS_PREFIX = "__HUB_PROGRESS__ "
_HUB_RESULT_PREFIX = "__HUB_RESULT__ "
_HUB_CANCELLED_PREFIX = "__HUB_CANCELLED__ "

_FAMILY_B_IDS: frozenset[str] = frozenset({"orbitals"})
_FAMILY_C_IDS: frozenset[str] = frozenset({"totk"})


@dataclass(frozen=True)
class DiskSpaceEstimate:
    """Pre-build disk space check for loose-files vs single-file .ffpkg output."""

    dump_bytes: int
    required_bytes: int
    available_bytes: int
    enough: bool
    pack_ffpkg: bool
    target_path: Path
    loose_required_bytes: int = 0


def _existing_ancestor_path(path: Path) -> Path:
    cur = path
    while not cur.exists() and cur.parent != cur:
        cur = cur.parent
    return cur


def _measure_dump_bytes(dump_path: Path, *, exclude_dir: Path | None = None) -> int:
    """Fast native byte sum of a decrypted dump file or folder (skips output/.work dirs)."""
    if dump_path.is_file():
        try:
            return dump_path.stat().st_size
        except OSError:
            return 0
    if not dump_path.is_dir():
        return 0
    excl = os.path.normcase(os.path.abspath(str(exclude_dir))) if exclude_dir is not None else ""
    total = 0
    stack: list[Path] = [dump_path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".work"):
                        continue
                    if excl:
                        ep = os.path.normcase(os.path.abspath(entry.path))
                        if ep == excl or ep.startswith(excl + os.sep):
                            continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        try:
                            total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
        except OSError:
            continue
    return total


def estimate_build_disk_space(
    dump_path: Path,
    out_root: Path,
    *,
    pack_ffpkg: bool,
    disk_usage: Any | None = None,
) -> DiskSpaceEstimate:
    """Estimate required vs available disk space for a PS5 build (loose files vs ``.ffpkg``)."""
    gib = 1024**3
    dump_bytes = _measure_dump_bytes(dump_path, exclude_dir=out_root)
    loose_req = int(dump_bytes * 1.15) + 2 * gib
    required = (int(dump_bytes * 2.25) + 3 * gib) if pack_ffpkg else loose_req
    anchor = _existing_ancestor_path(out_root)
    du = disk_usage or shutil.disk_usage
    avail = int(du(anchor).free)
    return DiskSpaceEstimate(
        dump_bytes=dump_bytes,
        required_bytes=required,
        available_bytes=avail,
        enough=avail >= required,
        pack_ffpkg=pack_ffpkg,
        target_path=anchor,
        loose_required_bytes=loose_req,
    )


@dataclass
class BuildRequest:
    """Parameters describing a headless build, readiness check, or FFPKG pack run."""

    port: PortEntry
    action: str = "build"  # "check" | "build" | "ffpkg" | "artwork"
    game_path: Path | None = None
    out_root: Path | None = None
    exefs_dir: Path | None = None
    romfs_dir: Path | None = None
    res: str = "2560x1440"
    hz: int = 60
    frame_gen: str = "off"
    fps_limit: str = "60"
    scale: str = "75"
    lang: str = "en-US"
    fps_hud: bool = True
    fps_hud_pos: str = "top_right"
    include_shaders: bool = True
    include_prompts: bool = True
    prompts_layout: str = "western"
    storage_root: str = "/data"
    pack_ffpkg: bool = False
    eboot_only: bool = False
    jobs: int | None = None
    auto_deploy: bool = False
    fast_update: bool = False
    use_contract_defaults: bool = False
    ps5_config: PS5ConnectionConfig | None = None
    extra_options: dict[str, Any] = field(default_factory=dict)
    appimage_path: Path | None = None
    extracted: ExtractedAppImage | None = None


def classify_build_stage(pct: int, message: str) -> int:
    """Map builder percentage and log message onto the 6-stage pipeline index (0..5)."""
    lower = (message or "").lower()

    # Hub WSL acceleration lines carry user paths (which may contain any token), so match first.
    # "[staging]" lines are preparation notes emitted right after the dump cache: map them to
    # Dump (1) so a path containing "ftp"/"deploy"/"pack" can never jump the badge ahead.
    if "[staging]" in lower:
        return 1
    if "[sync]" in lower:
        return 4
    if "[cache]" in lower:
        return 1
    if any(tok in lower for tok in ("deploy", "ps5_ftp", "uploading to ps5", "ftp")):
        return 5
    if any(
        tok in lower
        for tok in ("[appimage]", "[sdk]", "[wsl]", "appimage", "wsl2", "ps5-kit", "readiness", "engine")
    ):
        return 0
    # Compiler/lifter lines (e.g. "[12/45] CC .../nvn_shaders.cpp") belong to Build (2),
    # never Shaders (3) even if the C/C++ filename contains "shader".
    if re.match(r"^\[\d+/\d+\]\s+(?:cc|cxx|ar|link|as)\b", lower) or any(
        tok in lower for tok in ("[gen]", "[lift]", "[lifted]", "[runtime]", "[link]", "lifting ")
    ):
        return 2
    if any(tok in lower for tok in ("shader", "spirv", "spir-v", "pretranslat")):
        return 3
    if any(tok in lower for tok in ("ffpkg", "sce_sys", "artwork", "bc7", ".dds")) or (
        "pack" in lower and "unpack" not in lower
    ):
        return 4
    if any(
        tok in lower
        for tok in (
            "[lift]",
            "[lifted]",
            "lifting ",
            "cross-compil",
            "tus (built=",
            "recomp",
            "clang",
            "compile",
            "link",
            "eboot",
            "ninja",
        )
    ):
        return 2
    if any(
        tok in lower
        for tok in ("resolving game dump", "game dump", "game source", "decompressing", "extract", "romfs", "exefs", ".nup")
    ):
        return 1

    val = int(pct)
    if val < 10:
        return 0
    if val < 25:
        return 1
    if val < 65:
        return 2
    if val < 82:
        return 3
    return 4


# Display-percent window for each build stage (Engine, Dump, Build, Shaders, Pack, Deploy).
# Builders often report one coarse static pct (e.g. 15%) for their whole pipeline, so the
# Hub derives an honest, monotonic display percent from the detected stage instead.
STAGE_PCT_WINDOWS: tuple[tuple[int, int], ...] = (
    (0, 5),
    (5, 10),
    (10, 80),
    (80, 86),
    (86, 96),
    (96, 99),
)


class BuildProgressTracker:
    """Monotonic, stage-weighted display progress for a local build (deploy is stage 5, handled apart)."""

    def __init__(self) -> None:
        self.stage = 0
        self.percent = 0
        self._lift_modules: set[str] = set()
        self._archives_ok = 0
        self._lifted_seen = False
        self._eboot_done = False
        self._ninja_frac = 0.0

    def _observe_build_detail(self, lower: str) -> None:
        m = re.search(r"\[lift\]\s+(?:lifting|cached)\s+([a-z0-9_]+)", lower)
        if m:
            self._lift_modules.add(m.group(1))
        if "[lifted]" in lower or "cross-compil" in lower:
            self._lifted_seen = True
        if lower.startswith("[ok]") and "tus (built=" in lower:
            self._archives_ok += 1
        nm = re.match(r"^\[(\d+)/(\d+)\]\s+(?:cc|cxx|ar|link|as)\b", lower)
        if nm:
            cur, tot = int(nm.group(1)), int(nm.group(2))
            if tot > 0:
                self._ninja_frac = max(self._ninja_frac, min(1.0, cur / float(tot)))
        if "eboot" in lower and ("built" in lower or "signed" in lower):
            self._eboot_done = True

    def _build_fraction(self) -> float:
        if self._eboot_done:
            return 1.0
        total = max(1, len(self._lift_modules))
        lift = 1.0 if self._lifted_seen else len(self._lift_modules) / float(total + 1)
        compile_frac = max(min(1.0, self._archives_ok / float(total)), self._ninja_frac)
        return min(1.0, 0.35 * lift + 0.65 * compile_frac)

    def update(self, builder_pct: int, message: str) -> int:
        lower = (message or "").strip().lower()
        if lower:
            self._observe_build_detail(lower)
            next_stage = classify_build_stage(int(builder_pct), message)
            if self.stage < next_stage < 5:
                self.stage = next_stage
        lo, hi = STAGE_PCT_WINDOWS[self.stage]
        frac = self._build_fraction() if self.stage == 2 else 0.0
        computed = lo + frac * (hi - lo)
        candidate = max(float(self.percent), computed, float(min(int(builder_pct), hi)))
        self.percent = int(min(99, candidate))
        return self.percent


def _detect_port_family(port: PortEntry, port_config: dict[str, Any] | None = None) -> str:
    cfg = port_config or {}
    explicit = str(cfg.get("family") or "").strip().upper()
    if explicit in ("A", "B", "C"):
        return explicit
    pid = port.id.strip().lower()
    tid = port.title_id.strip().upper()
    if pid in _FAMILY_B_IDS or tid == "PPSA99201":
        return "B"
    if pid in _FAMILY_C_IDS or tid == "PPSA99199":
        return "C"
    return "A"


def _default_build_out_root(port_id: str) -> Path:
    base = default_output_root() / port_id
    try:
        base.mkdir(parents=True, exist_ok=True)
        return base
    except OSError:
        fallback = data_home() / "builds" / port_id
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def normalize_port_options(
    request: BuildRequest,
    port_config: dict[str, Any] | None = None,
    *,
    custom_cover: Path | None = None,
) -> dict[str, Any]:
    """Normalize ``BuildRequest`` options for Family A, Family B (orbitals), and Family C (totk)."""
    family = _detect_port_family(request.port, port_config)
    out_root = Path(request.out_root) if request.out_root is not None else _default_build_out_root(request.port.id)
    title_id = request.port.title_id.strip().upper() or "PPSA00000"
    action = str(request.action or "build").strip().lower()
    game_input = resolve_game_input(request.port, port_config)
    game_path = request.game_path
    if game_path is not None and game_input in FOLDER_LAYOUTS and action in ("build", "ffpkg"):
        game_root = find_game_root(Path(game_path), game_input)
        if game_root is None:
            raise ValueError(game_input_problem(Path(game_path), game_input))
        game_path = game_root
    game_str = str(game_path) if game_path is not None else None
    if request.game_path is not None and request.game_path.suffix.lower() in (".nsp", ".xci", ".nsz", ".xcz"):
        raise ValueError(
            "Encrypted console package files (.nsp / .xci / .nsz / .xcz) are not supported. "
            "Select your already-decrypted game dump folder (exefs/ + romfs/)."
        )

    cover = (
        custom_cover
        if custom_cover is not None
        else (source_cover_path(request.port.id) or get_custom_cover(request.port.id))
    )
    cover_str = str(cover) if cover is not None and Path(cover).is_file() else None

    storage_root = str(
        (request.ps5_config.storage_root if request.ps5_config is not None else "")
        or request.storage_root
        or "/data"
    ).strip()
    if storage_root not in ("/data", "/mnt/ext1"):
        storage_root = "/data"

    supports_fg = port_supports_framegen(request.port, port_config)
    supports_hud = port_supports_fps_hud(request.port, port_config)
    supports_hud_pos = port_supports_hud_position(request.port, port_config)

    if request.use_contract_defaults:
        eff_res = resolve_default_resolution(request.port, port_config)
        eff_render_res = resolve_default_render_res(request.port, port_config)
        eff_upscaler = resolve_default_upscaler(request.port, port_config)
        eff_hz = resolve_default_fps_cap(request.port, port_config)
        raw_fg = resolve_default_framegen(request.port, port_config)
        eff_fps_hud = resolve_default_fps_hud(request.port, port_config)
        norm_hud_pos = resolve_default_hud_pos(request.port, port_config)
    else:
        eff_res = str(request.res)
        eff_render_res = ""
        eff_upscaler = ""
        eff_hz = int(request.hz)
        raw_fg = str(request.frame_gen or "off").strip().lower()
        eff_fps_hud = bool(request.fps_hud)
        norm_hud_pos = str(request.fps_hud_pos or "top_right").strip().lower().replace("-", "_")

    if not supports_fg:
        norm_fg = "off"
    elif raw_fg in ("2x", "on", "true", "1", "fsr3"):
        norm_fg = "fsr3"
    else:
        norm_fg = "off"

    if family == "B":
        # Orbitals rejects action="ffpkg", requires title_dir.name == "PPSA99201" even for "check",
        # unpacks **options directly into cli.run_full_build(), and reads game_input + shader_cache_dir.
        norm_action = "build" if action == "ffpkg" else action
        pack_ffpkg = bool(request.pack_ffpkg or action == "ffpkg")
        res_map = {"3840x2160": "2160", "2560x1440": "1440", "1920x1080": "1080", "1280x720": "720"}
        orb_res = res_map.get(str(eff_res).strip().lower(), "1080")
        orb_fps = 30 if int(eff_hz) <= 30 else 60
        opts: dict[str, Any] = {
            "family": "B",
            "action": norm_action,
            "title_dir": str(out_root / title_id),
            "shader_cache_dir": str(out_root / "shader_cache"),
            "game_input": game_str,
            "resolution": orb_res,
            "ue_fps": orb_fps,
            "framegen": norm_fg != "off",
            "build_shaders": bool(request.include_shaders),
            "pack_ffpkg": pack_ffpkg,
            "eboot_only": bool(request.eboot_only),
            "storage_root": storage_root,
            "out_ffpkg": str(out_root / f"{title_id}.ffpkg"),
            "jobs": request.jobs,
        }
    elif family == "C":
        title_dir = out_root / title_id
        cli_args: list[str]
        if action == "check":
            cli_args = ["--check"]
        else:
            cli_args = ["--out", str(out_root)]
            gp = Path(request.game_path) if request.game_path is not None else None
            if request.exefs_dir is not None:
                cli_args.extend(["--exefs", str(request.exefs_dir)])
                if request.romfs_dir is not None:
                    cli_args.extend(["--romfs", str(request.romfs_dir)])
            elif gp is not None:
                if gp.suffix.lower() in DECRYPTED_CONTAINER_EXTS and not gp.is_dir():
                    cli_args.extend(["--nup", str(gp)])
                elif gp.is_file():
                    raise ValueError(
                        f"Unsupported game dump file '{gp.name}' ({gp.suffix or 'no extension'}). "
                        "Select your already-decrypted game dump folder (exefs/ + romfs/) or a decrypted .nup / .nx container."
                    )
                else:
                    found_exefs, found_romfs = find_decrypted_dump_dirs(gp)
                    if found_exefs is not None:
                        cli_args.extend(["--exefs", str(found_exefs)])
                        if request.romfs_dir is not None:
                            cli_args.extend(["--romfs", str(request.romfs_dir)])
                        elif found_romfs is not None:
                            cli_args.extend(["--romfs", str(found_romfs)])
                    else:
                        found_nup = find_decrypted_nup_file(gp)
                        if found_nup is not None:
                            cli_args.extend(["--nup", str(found_nup)])
                        elif gp.exists():
                            raise ValueError(
                                f"Could not find a decrypted 'exefs/' folder or single .nup/.nx container inside '{gp}'. "
                                "Select your already-decrypted game dump folder (exefs/ + romfs/) or a decrypted .nup / .nx container."
                            )
                        elif request.romfs_dir is not None:
                            cli_args.extend(["--romfs", str(request.romfs_dir)])
            elif request.romfs_dir is not None:
                cli_args.extend(["--romfs", str(request.romfs_dir)])
            cli_args.extend(
                [
                    "--res",
                    str(eff_res),
                    "--hz",
                    str(int(eff_hz)),
                    "--frame-gen",
                    norm_fg,
                    "--fps-limit",
                    str(eff_hz if request.use_contract_defaults else request.fps_limit),
                    "--scale",
                    str(request.scale),
                    "--lang",
                    str(request.lang),
                ]
            )
            if not request.include_prompts:
                cli_args.append("--no-prompts")
            if request.eboot_only:
                cli_args.append("--eboot-only")
            elif request.include_shaders:
                cli_args.append("--pretranslate-shaders")
            if request.jobs:
                cli_args.extend(["--jobs", str(int(request.jobs))])
            art_dir = staged_artwork_dir(request.port.id)
            if (art_dir / "icon0.png").is_file():
                cli_args.extend(["--art-dir", str(art_dir)])

        opts = {
            "family": "C",
            "action": action,
            "title_dir": str(title_dir),
            "game_dir": game_str,
            "game_input": game_str,
            "cli_args": cli_args,
        }
    else:
        # Family A: 7 ports requiring <TITLE_ID>-vulkan and pack_ffpkg
        pack_ffpkg = bool(request.pack_ffpkg or action == "ffpkg")
        ffpkg_path = str(out_root / f"{title_id}.ffpkg")
        shader_dir = str(out_root / "shader_cache")
        opts = {
            "family": "A",
            "action": action,
            "title_dir": str(out_root / f"{title_id}-vulkan"),
            "game_dir": game_str,
            "game_input": game_str,
            "shader_cache_dir": shader_dir,
            "shaders_dir": shader_dir,
            "res": str(eff_res),
            "hz": int(eff_hz),
            "frame_gen": norm_fg,
            "include_shaders": bool(request.include_shaders),
            "include_prompts": bool(request.include_prompts),
            "prompts_layout": str(request.prompts_layout),
            "storage_root": storage_root,
            "pack_ffpkg": pack_ffpkg,
            "out_ffpkg": ffpkg_path,
            "ffpkg_out": ffpkg_path,
            "eboot_only": bool(request.eboot_only),
            "jobs": request.jobs,
        }
        if supports_hud:
            opts["fps_hud"] = bool(eff_fps_hud)
        if supports_hud_pos:
            opts["fps_hud_pos"] = norm_hud_pos if eff_fps_hud else "off"
        if eff_upscaler:
            opts["upscaler"] = eff_upscaler
        if eff_render_res:
            opts["render_res"] = eff_render_res

    if cover_str is not None:
        opts["cover_image"] = cover_str
        opts["logo_image"] = None

    if request.extra_options:
        for k, v in request.extra_options.items():
            if k != "family":
                opts[k] = str(v) if isinstance(v, Path) else v
    return opts


def _resolve_bridge_path_for_wsl() -> str:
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


def _write_cancel_file(cancel_file: Path, mode: str) -> None:
    cancel_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cancel_file.with_suffix(".tmp")
    tmp.write_text(mode, encoding="ascii")
    os.replace(tmp, cancel_file)


class EngineBuildWorker(QThread):
    """Background worker orchestrating AppImage prep, headless build, cancel, and Stage 6 deploy."""

    stage_changed = pyqtSignal(int, str)
    progress = pyqtSignal(int, str)
    log_line = pyqtSignal(str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal(str)

    def __init__(self, request: BuildRequest, parent: Any = None) -> None:
        super().__init__(parent)
        self.request = request
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._proc_done_event: threading.Event | None = None
        self._cancel_file: Path | None = None
        self._cancel_requested = False
        self._cancel_mode = "keep"
        self._cancel_event = threading.Event()
        self._aux_procs: list[subprocess.Popen[Any]] = []

    def _set_aux_procs(self, procs: list[subprocess.Popen[Any]]) -> None:
        with self._lock:
            self._aux_procs = list(procs)
            cancelled = self._cancel_requested
        if cancelled:
            for p in procs:
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                    except OSError:
                        pass

    def request_cancel(self, mode: str = "keep") -> None:
        """Cancel the running build safely (``mode``: ``'keep'`` or ``'clean'``)."""
        norm_mode = "clean" if mode in ("clean", "discard") else "keep"
        file_mode = "discard" if norm_mode == "clean" else "keep"
        self._cancel_event.set()
        with self._lock:
            self._cancel_requested = True
            self._cancel_mode = norm_mode
            cfile = self._cancel_file
            proc = self._proc
            done_evt = self._proc_done_event
            aux = list(self._aux_procs)

        for p in aux:
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass

        if cfile is not None:
            try:
                _write_cancel_file(cfile, file_mode)
            except OSError:
                pass

        if sys.platform != "win32" and proc is not None and proc.poll() is None:
            self._terminate_linux_process_group(proc.pid, done_evt)
        elif sys.platform == "win32" and proc is not None and proc.poll() is None:
            self._escalate_windows_cancel(proc, done_evt)

    @staticmethod
    def _escalate_windows_cancel(
        proc: subprocess.Popen[Any], done_event: threading.Event | None
    ) -> None:
        """If the WSL bridge does not exit within 5s of cancel.flag, force-terminate it."""

        def _escalate() -> None:
            if done_event is not None:
                if done_event.wait(5.0):
                    return
            else:
                time.sleep(5.0)
            if proc.poll() is not None:
                return
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                subprocess.run(
                    [
                        "wsl.exe",
                        "--distribution",
                        DISTRO,
                        "--user",
                        WSL_USER,
                        "--cd",
                        "/",
                        "--exec",
                        "/usr/bin/pkill",
                        "-9",
                        "-f",
                        "wsl_entry_bridge.py",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass

        threading.Thread(target=_escalate, daemon=True).start()

    def cancel(self, mode: str = "keep") -> None:
        self.request_cancel(mode)

    @staticmethod
    def _terminate_linux_process_group(pid: int, done_event: threading.Event | None) -> None:
        """Send SIGTERM to process group and escalate to SIGKILL after 3s (Linux only)."""
        if sys.platform == "win32":
            return
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            return

        def _escalate() -> None:
            if done_event is not None:
                if done_event.wait(3.0):
                    return
            else:
                time.sleep(3.0)
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass

        threading.Thread(target=_escalate, daemon=True).start()

    def _resolve_extracted(self) -> ExtractedAppImage:
        if self.request.extracted is not None:
            return self.request.extracted

        port = self.request.port
        if port.local_project_root:
            lroot = port.local_project_root.strip()
            cfg: dict[str, Any] = {}
            lpath = Path(lroot)
            cfg_file = lpath / "port_config.json"
            if cfg_file.is_file():
                try:
                    loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        cfg = loaded
                except Exception:
                    cfg = {}
            self.progress.emit(4, f"[Engine] Using local dev port: {lroot}")
            return ExtractedAppImage(
                cache_id=f"local-{port.id}",
                appimage_sha256="local-dev",
                slug=str(cfg.get("slug") or port.id),
                linux_project_root=lroot,
                windows_project_root=lpath,
                port_config=cfg,
            )

        appimage = self.request.appimage_path
        if appimage is None and port.local_appimage:
            cand = Path(port.local_appimage)
            if not cand.is_file():
                raise FileNotFoundError(f"Configured local_appimage not found: {cand}")
            appimage = cand
        if appimage is None:
            cached = cached_appimage_for(port.id)
            if port.repo:
                self.progress.emit(3, f"[Engine] Checking latest release for {port.repo}...")
                try:
                    asset = resolve_latest_appimage(
                        port.repo,
                        fallback_repo=(port.fallback_repo or None),
                        timeout=6.0,
                    )
                    if asset.url.startswith(CODEBERG_BASE_URL):
                        self.progress.emit(
                            3,
                            f"[Engine] GitHub unreachable — using Codeberg fallback mirror for {port.repo} ({asset.tag}).",
                        )
                    if cached is not None and cached[0] != asset.tag:
                        self.progress.emit(
                            3,
                            f"[Engine] Updating {port.id} engine {cached[0]} -> {asset.tag}...",
                        )
                    appimage = download_appimage(
                        port.id,
                        asset,
                        progress_cb=lambda p, m: self.progress.emit(max(2, min(4, 2 + int(p) // 50)), m),
                    )
                except Exception as net_exc:
                    if cached is not None:
                        self.progress.emit(
                            3,
                            f"[Engine] Offline fallback: using cached {cached[1].name} ({cached[0]})",
                        )
                        appimage = cached[1]
                    else:
                        raise RuntimeError(
                            f"Could not fetch latest .AppImage from GitHub or Codeberg for {port.repo}: {net_exc}"
                        ) from net_exc
            elif cached is not None:
                appimage = cached[1]
            else:
                raise RuntimeError(f"Port {port.id} has no GitHub repository configured.")

        if sys.platform == "win32":
            return extract_appimage_windows(
                appimage,
                progress=lambda p, m: self.progress.emit(max(2, min(5, 2 + int(p) // 32)), m),
            )

        ensure_linux_ps5_kit(progress=lambda p, m: self.progress.emit(max(2, min(4, 2 + int(p) // 50)), m))
        return extract_appimage_linux(
            appimage,
            progress=lambda p, m: self.progress.emit(max(2, min(5, 2 + int(p) // 32)), m),
        )

    def run(self) -> None:
        current_stage = 0
        self.stage_changed.emit(0, BUILD_STAGES[0])
        self.progress.emit(2, f"[Engine] Preparing {self.request.port.name}...")

        cancel_tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        done_evt: threading.Event | None = None
        try:
            extracted = self._resolve_extracted()
            norm = normalize_port_options(self.request, extracted.port_config)
            action = str(norm["action"])
            if action in ("build", "ffpkg"):
                cfg_res = resolve_default_resolution(self.request.port, extracted.port_config) if self.request.use_contract_defaults else self.request.res
                cfg_up = resolve_default_upscaler(self.request.port, extracted.port_config) if self.request.use_contract_defaults else ""
                cfg_rres = resolve_default_render_res(self.request.port, extracted.port_config) if self.request.use_contract_defaults else ""
                cfg_res_lbl = format_resolution_summary(cfg_res, cfg_up, cfg_rres)
                cfg_hz = resolve_default_fps_cap(self.request.port, extracted.port_config) if self.request.use_contract_defaults else self.request.hz
                cfg_fg = (
                    resolve_default_framegen(self.request.port, extracted.port_config)
                    if self.request.use_contract_defaults
                    else self.request.frame_gen
                )
                self.log_line.emit(
                    f"[config] Port defaults: {cfg_res_lbl} · {cfg_hz} Hz · FrameGen={cfg_fg} "
                    f"(adjustable anytime in the in-game PS5 menu)"
                )

            cancel_tmp_dir = tempfile.TemporaryDirectory(prefix="ps5hub-cancel-")
            cancel_file = Path(cancel_tmp_dir.name) / "cancel.flag"
            with self._lock:
                self._cancel_file = cancel_file
                already_cancelled = self._cancel_requested
                cancel_mode = self._cancel_mode

            if already_cancelled:
                self.cancelled.emit("Build cancelled before starting.")
                return

            if sys.platform == "win32" and action == "build":
                current_stage = 1
                self.stage_changed.emit(1, BUILD_STAGES[1])
                slug = str(extracted.slug or self.request.port.id or "port")

                def _on_cache_progress(pct: int, msg: str) -> None:
                    self.progress.emit(pct, msg)
                    if msg:
                        self.log_line.emit(msg)

                try:
                    norm = stream_dump_to_wsl_cache(
                        norm,
                        slug=slug,
                        progress_cb=_on_cache_progress,
                        cancel_event=self._cancel_event,
                        register_procs=self._set_aux_procs,
                    )
                except DumpStreamCancelled as exc:
                    self.cancelled.emit(str(exc) or "Build cancelled while caching game dump.")
                    return

            if sys.platform == "win32":
                bridge_path = _resolve_bridge_path_for_wsl()
                mode = "hub_supervisor" if action in ("build", "ffpkg") else "hub_entry"
                cmd = [
                    "wsl.exe",
                    "--distribution",
                    DISTRO,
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
                    bridge_path,
                    mode,
                    action,
                ]
                proc_env = None
                proc_cwd = None
            else:
                bridge_path = str((Path(__file__).resolve().parent / "wsl_entry_bridge.py").resolve())
                kit_dir = ensure_linux_ps5_kit()
                cmd = [
                    sys.executable,
                    "-u",
                    bridge_path,
                    "hub_linux",
                    action,
                ]
                proc_env = os.environ.copy()
                proc_env["PS5_SDK_SRC"] = str(kit_dir)
                proc_env["PS5_UNIVERSAL_SDK_DIR"] = str(kit_dir)
                hub_parent = str(Path(__file__).resolve().parents[1])
                existing_pp = proc_env.get("PYTHONPATH", "")
                proc_env["PYTHONPATH"] = f"{hub_parent}:{existing_pp}" if existing_pp else hub_parent
                proc_cwd = extracted.linux_project_root

            stdin_payload = json.dumps(
                {
                    "action": action,
                    "options": norm,
                    "cancel_file": str(cancel_file),
                    "cli_args": norm.get("cli_args"),
                }
            )

            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "shell": False,
            }
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                popen_kwargs["start_new_session"] = True
                popen_kwargs["cwd"] = proc_cwd
                popen_kwargs["env"] = proc_env

            proc = subprocess.Popen(cmd, **popen_kwargs)
            done_evt = threading.Event()
            with self._lock:
                self._proc = proc
                self._proc_done_event = done_evt
                if self._cancel_requested:
                    _write_cancel_file(
                        cancel_file, "discard" if cancel_mode == "clean" else "keep"
                    )
                    if sys.platform != "win32":
                        self._terminate_linux_process_group(proc.pid, done_evt)

            tail: deque[str] = deque(maxlen=60)
            tracker = BuildProgressTracker()
            tracker.stage = current_stage
            last_builder_pct = 0
            result_payload: dict[str, Any] | None = None
            cancelled_payload: dict[str, Any] | None = None

            with proc:
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    proc.stdin.write((stdin_payload + "\n").encode("utf-8"))
                    proc.stdin.close()
                except BrokenPipeError:
                    pass

                for raw in proc.stdout:
                    line = decode_wsl(raw) if sys.platform == "win32" else raw.decode("utf-8", errors="replace").rstrip()
                    if not line:
                        continue
                    if line.startswith(_HUB_PROGRESS_PREFIX):
                        try:
                            pinfo = json.loads(line[len(_HUB_PROGRESS_PREFIX) :])
                            pct = max(0, min(99, int(pinfo.get("pct", 0))))
                            msg = str(pinfo.get("message", ""))
                            last_builder_pct = pct
                            shown = tracker.update(pct, msg)
                            if tracker.stage > current_stage:
                                current_stage = tracker.stage
                                self.stage_changed.emit(current_stage, BUILD_STAGES[current_stage])
                            self.progress.emit(shown, msg)
                            if msg:
                                self.log_line.emit(msg)
                        except (ValueError, TypeError):
                            pass
                    elif line.startswith(_HUB_RESULT_PREFIX):
                        try:
                            result_payload = json.loads(line[len(_HUB_RESULT_PREFIX) :])
                        except ValueError:
                            pass
                    elif line.startswith(_HUB_CANCELLED_PREFIX):
                        try:
                            cancelled_payload = json.loads(line[len(_HUB_CANCELLED_PREFIX) :])
                        except ValueError:
                            cancelled_payload = {"mode": self._cancel_mode, "message": "Build cancelled."}
                    else:
                        tail.append(line)
                        self.log_line.emit(line)
                        prev_shown = tracker.percent
                        shown = tracker.update(last_builder_pct, line)
                        if tracker.stage > current_stage:
                            current_stage = tracker.stage
                            self.stage_changed.emit(current_stage, BUILD_STAGES[current_stage])
                        if shown != prev_shown:
                            self.progress.emit(shown, "")

                proc.wait(timeout=15)
                done_evt.set()
            with self._lock:
                self._proc = None
                self._proc_done_event = None
                was_cancelled = self._cancel_requested

            if cancelled_payload is not None or was_cancelled:
                msg = (
                    str(cancelled_payload.get("message") or "Build cancelled.")
                    if cancelled_payload
                    else "Build cancelled by user."
                )
                self.cancelled.emit(msg)
                return

            if proc.returncode != 0 or result_payload is None:
                detail = "\n".join(tail) or f"Builder failed with exit code {proc.returncode}."
                self.failed.emit(format_oom_hint(detail))
                return

            if action in ("build", "ffpkg") and not self.request.eboot_only and self.request.include_shaders:
                chk_slug = resolve_data_slug(
                    self.request.port,
                    result_payload.get("port_config") or extracted.port_config,
                )
                chk_tdir_raw = result_payload.get("title_dir") or norm.get("title_dir")
                chk_tdir = Path(str(chk_tdir_raw)) if chk_tdir_raw else None
                pack_err = validate_built_shader_packs(chk_tdir, data_slug=chk_slug)
                if pack_err:
                    self.log_line.emit(f"[ERROR] {pack_err}")
                    self.failed.emit(pack_err)
                    return

            if self.request.auto_deploy and action in ("build", "ffpkg"):
                ps5_cfg = self.request.ps5_config or load_ps5_config()
                self.stage_changed.emit(5, BUILD_STAGES[5])
                self.progress.emit(95, "[Deploy] Uploading build to PS5 via FTP...")
                data_slug = resolve_data_slug(
                    self.request.port,
                    result_payload.get("port_config") or extracted.port_config,
                )
                ffpkg_candidate: Path | None = None
                ffpkg_raw = result_payload.get("ffpkg_path")
                if ffpkg_raw and Path(str(ffpkg_raw)).is_file():
                    ffpkg_candidate = Path(str(ffpkg_raw))
                elif norm.get("pack_ffpkg") and norm.get("out_ffpkg"):
                    host_cand = Path(str(norm["out_ffpkg"]))
                    if host_cand.is_file():
                        ffpkg_candidate = host_cand

                if ffpkg_candidate is not None:
                    summary = deploy_ffpkg(
                        ps5_cfg,
                        self.request.port.title_id,
                        ffpkg_candidate,
                        progress_cb=lambda m: self.log_line.emit(f"[ftp] {m}"),
                    )
                else:
                    tdir_raw = result_payload.get("title_dir")
                    tdir = (
                        Path(str(tdir_raw))
                        if tdir_raw and Path(str(tdir_raw)).is_dir()
                        else Path(str(norm["title_dir"]))
                    )
                    summary = deploy_title(
                        ps5_cfg,
                        self.request.port.title_id,
                        data_slug,
                        tdir,
                        fast_update=self.request.fast_update,
                        progress_cb=lambda m: self.log_line.emit(f"[ftp] {m}"),
                    )
                result_payload["deploy_summary"] = summary
                try:
                    from hub.catalog import cached_appimage_for
                    from hub.ps5_ftp import write_ps5_installed_version
                    from hub.updater import extract_tag_from_appimage_name

                    cached = cached_appimage_for(self.request.port.id)
                    dep_tag = (
                        (extract_tag_from_appimage_name(cached[0]) if cached else None)
                        or (cached[0] if cached else None)
                    )
                    dep_mode = "ffpkg" if self.request.pack_ffpkg else "loose"
                    if dep_tag:
                        write_ps5_installed_version(
                            ps5_cfg,
                            self.request.port.title_id,
                            dep_tag,
                            install_mode=dep_mode,
                        )
                        result_payload["deployed_version"] = dep_tag
                    result_payload["deployed_mode"] = dep_mode
                except Exception:
                    pass

            self.progress.emit(100, "Complete")
            self.finished_ok.emit(result_payload)
        except Exception as exc:
            self.failed.emit(format_oom_hint(str(exc)))
        finally:
            if done_evt is not None:
                done_evt.set()
            with self._lock:
                self._proc = None
                self._proc_done_event = None
                self._cancel_file = None
            if cancel_tmp_dir is not None:
                cancel_tmp_dir.cleanup()


EngineRunner = EngineBuildWorker
