# ps5-recomp-windows — Environment Doctor, dump pre-flight checks & ETA formatter.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only diagnostics for PS5RecompHub (Linux & Windows/WSL2) plus transfer/build ETA helper."""

from __future__ import annotations

import os
import platform
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hub import __version__, data_home
from hub.bug_report import _probe_memory_gib, sanitize_text
from hub.game_input import FOLDER_LAYOUTS, GAME_INPUT_SWITCH, find_game_root, game_input_problem


@dataclass(frozen=True)
class CheckItem:
    """Single diagnostic check result for Environment Doctor / Pre-flight."""

    id: str
    label: str
    status: str  # "ok" | "warn" | "fail"
    detail: str
    fix_hint: str = ""


@dataclass
class DoctorReport:
    """Full diagnostic report returned by :func:`run_environment_doctor`."""

    items: list[CheckItem] = field(default_factory=list)
    suggested_workers: int = 2
    ram_total_gib: float | None = None
    ram_avail_gib: float | None = None

    @property
    def overall_status(self) -> str:
        statuses = {it.status for it in self.items}
        if "fail" in statuses:
            return "fail"
        if "warn" in statuses:
            return "warn"
        return "ok"

    def to_markdown(self) -> str:
        lines = [f"## PS5RecompHub v{__version__} — Environment Doctor", ""]
        lines.append(f"- **OS:** `{platform.system()} {platform.release()} ({platform.machine()})`")
        lines.append(f"- **Suggested workers:** `{self.suggested_workers}`")
        lines.append("")
        icon_map = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}
        for it in self.items:
            tag = icon_map.get(it.status, it.status.upper())
            line = f"- **[{tag}] {it.label}:** {sanitize_text(it.detail)}"
            if it.fix_hint:
                line += f" *(Hint: {sanitize_text(it.fix_hint)})*"
            lines.append(line)
        return "\n".join(lines) + "\n"


def suggest_build_workers(ram_avail_gib: float | None, cpu_cores: int | None = None) -> int:
    """Conservative worker count (768 MiB/worker + 1 GiB headroom) to avoid OOM on low-RAM hosts."""
    cores = max(1, int(cpu_cores or os.cpu_count() or 2))
    if ram_avail_gib is None or ram_avail_gib <= 0:
        return max(1, min(cores, 2))
    usable_mib = max(768.0, (ram_avail_gib * 1024.0) - 1024.0)
    by_ram = max(1, int(usable_mib // 768.0))
    return max(1, min(cores, by_ram))


def _disk_free_gib(path: Path) -> float | None:
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free / float(1024 ** 3)
    except Exception:
        return None


def validate_dump_dir(dump_path: Path | None, game_input: str = GAME_INPUT_SWITCH) -> CheckItem:
    """Lightweight pre-flight check for a user-selected decrypted game dump folder or file."""
    if dump_path is None or not str(dump_path).strip():
        return CheckItem("dump", "Game Dump", "warn", "No dump path selected yet.")
    p = Path(dump_path)
    if not p.exists():
        return CheckItem("dump", "Game Dump", "fail", f"Path does not exist: {p.name}", "Choose a valid dump folder or file.")
    if game_input in FOLDER_LAYOUTS:
        layout = FOLDER_LAYOUTS[game_input]
        if find_game_root(p, game_input) is not None:
            return CheckItem("dump", "Game Dump", "ok", f"Valid {layout.label} layout detected ({layout.example}).")
        return CheckItem(
            "dump", "Game Dump", "fail", f"No {layout.label} game folder found.", game_input_problem(p, game_input)
        )
    if p.is_file():
        ext = p.suffix.lower()
        if ext in (".nup", ".nx", ".ffpkg"):
            size_gib = p.stat().st_size / float(1024 ** 3)
            return CheckItem("dump", "Game Dump", "ok", f"Single decrypted package ({ext}, {size_gib:.2f} GiB).")
        if ext in (".nsp", ".xci", ".nsz", ".xcz"):
            return CheckItem(
                "dump",
                "Game Dump",
                "fail",
                f"Encrypted archive ({ext}) is not supported.",
                "Unpack to a decrypted dump folder (exefs/ + romfs/) or a decrypted .nup / .nx container first.",
            )
        return CheckItem(
            "dump",
            "Game Dump",
            "warn",
            f"Unexpected file type ({ext or 'no extension'}).",
            "Use a decrypted dump folder (exefs/romfs) or a decrypted .nup / .nx container.",
        )
    # Directory checks: case-insensitive & up to 2 levels deep so ExeFS/RomFS or nested dumps pass cleanly.
    from hub.wsl_entry_bridge import find_decrypted_dump_dirs, find_decrypted_nup_file

    exefs_dir, romfs_dir = find_decrypted_dump_dirs(p)
    nup_file = find_decrypted_nup_file(p)
    has_exefs = exefs_dir is not None
    has_romfs = romfs_dir is not None
    has_program = (p / "program").is_dir() or any(c.is_dir() and c.name.lower() == "program" for c in p.iterdir())
    has_nup = nup_file is not None
    if (has_exefs and has_romfs) or has_program or has_nup:
        found = []
        if has_exefs and exefs_dir is not None:
            try:
                found.append(str(exefs_dir.relative_to(p)) if exefs_dir != p else exefs_dir.name)
            except ValueError:
                found.append(exefs_dir.name)
        if has_romfs and romfs_dir is not None:
            try:
                found.append(str(romfs_dir.relative_to(p)) if romfs_dir != p else romfs_dir.name)
            except ValueError:
                found.append(romfs_dir.name)
        if has_program:
            found.append("program/")
        if has_nup and nup_file is not None:
            found.append(nup_file.name)
        return CheckItem("dump", "Game Dump", "ok", f"Valid layout detected ({', '.join(found)}).")
    return CheckItem(
        "dump",
        "Game Dump",
        "warn",
        "Could not find exefs/ + romfs/, program/, or a decrypted .nup / .nx container.",
        "Make sure you selected the decrypted game dump root folder or .nup / .nx file.",
    )


def run_environment_doctor(
    *,
    dump_dir: Path | None = None,
    game_input: str = GAME_INPUT_SWITCH,
    out_dir: Path | None = None,
    engine_dir: Path | None = None,
    ps5_host: str = "",
    ps5_port: int = 2121,
    check_ps5_ftp: bool = False,
) -> DoctorReport:
    """Run fast, read-only diagnostics on host RAM, disks, toolchain, dump, and optional PS5 FTP."""
    items: list[CheckItem] = []

    total_gib, avail_gib = _probe_memory_gib()
    workers = suggest_build_workers(avail_gib)
    if total_gib is None:
        items.append(CheckItem("ram", "Memory (RAM)", "warn", "Unable to detect RAM size."))
    else:
        avail_txt = f"{avail_gib:.1f} GiB free" if avail_gib is not None else "availability unknown"
        status = "ok" if (avail_gib or total_gib) >= 6.0 else "warn"
        if status != "ok":
            hint = "Close heavy apps before building; low-RAM safe mode will cap workers."
        elif os.name == "nt" and total_gib <= 16.5:
            hint = "WSL2 defaults to 50% of host RAM; for heavy shader builds, set memory=10GB and swap=8GB in %USERPROFILE%\\.wslconfig."
        else:
            hint = ""
        items.append(CheckItem("ram", "Memory (RAM)", status, f"{total_gib:.1f} GiB total ({avail_txt}) · suggested workers: {workers}", hint))

    # Disk space: engine/data disk + output disk (if distinct).
    eng_probe = Path(engine_dir) if engine_dir is not None else data_home()
    eng_free = _disk_free_gib(eng_probe)
    if eng_free is None:
        items.append(CheckItem("disk_engine", "Engine / Data Disk", "warn", "Could not read free disk space."))
    else:
        st = "ok" if eng_free >= 25.0 else ("warn" if eng_free >= 10.0 else "fail")
        hint = "" if st == "ok" else "Free up space or move the build engine to a larger SSD."
        items.append(CheckItem("disk_engine", "Engine / Data Disk", st, f"{eng_free:.1f} GiB free", hint))

    if out_dir is not None:
        out_free = _disk_free_gib(Path(out_dir))
        if out_free is not None:
            st = "ok" if out_free >= 25.0 else ("warn" if out_free >= 10.0 else "fail")
            hint = "" if st == "ok" else "Choose an output drive with more free space."
            items.append(CheckItem("disk_out", "Output Disk", st, f"{out_free:.1f} GiB free", hint))

    # Host toolchain quick probe (Windows uses WSL2 distro).
    if os.name == "nt":
        wsl_bin = shutil.which("wsl") or shutil.which("wsl.exe")
        if wsl_bin:
            items.append(CheckItem("wsl", "WSL2 Runtime", "ok", "wsl.exe found on PATH."))
        else:
            items.append(CheckItem("wsl", "WSL2 Runtime", "fail", "wsl.exe not found.", "Enable WSL2 in Windows Features and restart."))
    else:
        found_tools = [t for t in ("gcc", "g++", "ninja", "zstd", "tar", "dotnet") if shutil.which(t)]
        clang_ok = bool(shutil.which("clang") or shutil.which("clang-20"))
        ar_ok = bool(shutil.which("llvm-ar") or shutil.which("ar"))
        if clang_ok:
            found_tools.append("clang")
        if ar_ok:
            found_tools.append("ar")
        missing = [t for t in ("ninja", "zstd", "tar") if t not in found_tools]
        if not clang_ok and "gcc" not in found_tools:
            missing.append("clang/gcc")
        if not ar_ok:
            missing.append("ar/llvm-ar")
        if missing:
            items.append(CheckItem("tools", "Host Toolchain", "warn", f"Missing: {', '.join(missing)}", "Install the missing packages before building."))
        else:
            items.append(CheckItem("tools", "Host Toolchain", "ok", f"Ready ({', '.join(found_tools)})."))

        import importlib.util

        missing_py = [pkg for pkg in ("unicorn", "capstone") if importlib.util.find_spec(pkg) is None]
        if missing_py:
            items.append(
                CheckItem(
                    "py_lifter",
                    "Python Lifter Deps",
                    "warn",
                    f"Optional/port-specific missing: {', '.join(missing_py)}",
                    f"Install with: python3 -m pip install --user {' '.join(missing_py)} (needed by EoW / HW:AoI).",
                )
            )
        else:
            items.append(CheckItem("py_lifter", "Python Lifter Deps", "ok", "Ready (unicorn, capstone)."))

    if dump_dir is not None:
        items.append(validate_dump_dir(dump_dir, game_input))

    if check_ps5_ftp and ps5_host.strip():
        import socket

        try:
            with socket.create_connection((ps5_host.strip(), int(ps5_port)), timeout=2.5):
                items.append(CheckItem("ps5_ftp", "PS5 FTP", "ok", f"Reachable on port {int(ps5_port)}."))
        except Exception as exc:
            items.append(
                CheckItem(
                    "ps5_ftp",
                    "PS5 FTP",
                    "warn",
                    f"Not reachable on port {int(ps5_port)} ({type(exc).__name__}).",
                    "Confirm PS5 is awake and the FTP payload is running.",
                )
            )

    return DoctorReport(
        items=items,
        suggested_workers=workers,
        ram_total_gib=total_gib,
        ram_avail_gib=avail_gib,
    )


def format_eta(seconds: float | None) -> str:
    """Format a duration in seconds as a compact human ETA (e.g. '45s', '3m 12s', '1h 05m')."""
    if seconds is None or seconds < 0 or seconds != seconds:  # NaN guard
        return "--"
    secs = int(round(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem:02d}s"
    hrs, rmins = divmod(mins, 60)
    return f"{hrs}h {rmins:02d}m"


def estimate_build_minutes(dump_gib: float, workers: int, *, pack_ffpkg: bool = False) -> tuple[int, int]:
    """Return conservative ``(min_minutes, max_minutes)`` estimate from dump size, workers & FFPKG mode."""
    w = max(1, int(workers))
    size = max(0.0, float(dump_gib))
    # Rough empirical baseline: codegen/link ~8-14 min scaled by worker count + ~0.4-0.9 min/GiB copy/pack.
    base = 12.0 * (4.0 / min(w, 8.0))
    io_part = size * 0.55
    ffpkg_lo = (2.0 + size * 0.30) if pack_ffpkg else 0.0
    ffpkg_hi = (5.0 + size * 0.55) if pack_ffpkg else 0.0
    lo = max(3, int(round((base * 0.65) + (io_part * 0.6) + ffpkg_lo)))
    hi = max(lo + 2, int(round((base * 1.25) + (io_part * 1.2) + ffpkg_hi)))
    return lo, hi


def build_logs_dir() -> Path:
    """Return the persistent directory holding timestamped build history text logs."""
    return data_home() / "build_logs"


def save_build_log_history(port_id: str, text: str, *, out_dir: Path | None = None) -> Path | None:
    """Save a non-empty build console log to ``build_logs/<port_id>_<YYYYMMDD-HHMMSS>.txt``."""
    body = (text or "").strip()
    if not body:
        return None
    from datetime import datetime, timezone

    root = Path(out_dir) if out_dir is not None else build_logs_dir()
    root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in (port_id or "port"))
    path = root / f"{safe_id}_{ts}.txt"
    path.write_text(body + "\n", encoding="utf-8")
    return path


def list_build_log_history(port_id: str | None = None, *, out_dir: Path | None = None) -> list[Path]:
    """Return saved build log history files, newest first."""
    root = Path(out_dir) if out_dir is not None else build_logs_dir()
    if not root.is_dir():
        return []
    pattern = f"{port_id}_*.txt" if port_id else "*.txt"
    return sorted(root.glob(pattern), reverse=True)


class EtaTracker:
    """Rolling speed & ETA calculator for file copies, compiles, and FTP uploads."""

    def __init__(self, total: float = 0.0) -> None:
        self.total = float(total)
        self._start = time.monotonic()
        self._last_done = 0.0

    def update(self, done: float, *, now: float | None = None) -> tuple[float, float | None]:
        """Return ``(rate_per_sec, eta_seconds)``."""
        t = time.monotonic() if now is None else float(now)
        elapsed = max(1e-6, t - self._start)
        d = max(0.0, float(done))
        self._last_done = d
        rate = d / elapsed
        if self.total <= 0 or rate <= 0 or d >= self.total:
            return rate, (0.0 if self.total > 0 and d >= self.total else None)
        return rate, max(0.0, (self.total - d) / rate)

    def format_progress(self, done: float, *, unit: str = "MiB", now: float | None = None) -> str:
        rate, eta = self.update(done, now=now)
        if self.total > 0:
            pct = min(100, int((done / self.total) * 100))
            return f"{done:.1f}/{self.total:.1f} {unit} ({pct}%) · {rate:.1f} {unit}/s · ETA {format_eta(eta)}"
        return f"{done:.1f} {unit} · {rate:.1f} {unit}/s"
