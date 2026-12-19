# ps5-recomp-windows — WSL ext4 output staging & game dump read cache.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep Windows/WSL builds on the fast WSL ext4 disk instead of the slow drvfs (/mnt/<drive>) bridge.

Runs inside the Hub's WSL distro (stdlib only). Two independent accelerations:

* **Output staging** — when the output folder lives on a Windows drive, every output path is
  remapped to ``~/.cache/ps5recomp-hub/staging/<slug>/`` (same relative layout & basenames)
  and synced back incrementally once the build succeeds. ``.work-*`` scratch dirs stay in
  ext4 as a persistent cache so re-builds are fast.
* **Dump read cache** — a decrypted dump on a Windows drive is copied once into
  ``~/.cache/ps5recomp-hub/dumps/<slug>/`` (validated by a manifest; only changed files are
  re-copied). The source dump is only ever opened for reading.

Never used by the native Linux Hub (``hub_linux`` bridge modes).

Limitations: symlinked directories inside the output or dump are not followed (symlinked
files are copied as regular files).
"""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable

DRVFS_ROOT = "/mnt"
CACHE_ROOT = Path.home() / ".cache" / "ps5recomp-hub"
MANIFEST_SUFFIX = ".manifest.json"
ACTIVE_ENV = "PS5HUB_WSL_ACCEL_ACTIVE"
RESULT_FILE_ENV = "PS5HUB_WSL_ACCEL_RESULT_FILE"

GIB = 1024**3
MIB = 1024**2
DUMP_FREE_MARGIN = 20 * GIB
STAGING_MIN_FREE = 20 * GIB
COPY_BUF = 8 * MIB
_CANCEL_EVERY_CHUNKS = 32
_MTIME_TOLERANCE_S = 2.0  # FAT32/exFAT store mtimes with 2 s resolution

OUTPUT_KEYS: tuple[str, ...] = ("title_dir", "shader_cache_dir", "shaders_dir", "out_ffpkg", "ffpkg_out")
OUTPUT_FLAGS: tuple[str, ...] = ("--out",)
DUMP_FLAGS: tuple[str, ...] = ("--exefs", "--romfs")
STAGE_STATE_NAME = ".hub-stage.json"
MAX_OTHER_STAGES = 12  # keep compile caches (.work*) across all ports; prune bulky synced payloads on older ports
MAX_FULL_OTHER_STAGES = 1  # keep full synced output payload for only 1 other port; prune non-.work files on older ones
SYNC_EXCLUDES: tuple[str, ...] = (
    ".work",
    ".work-*",
    "_work",
    "_work-*",
    "extracted-dumps",
    ".build-session.json",
    ".orbitals-build-session.json",
    "*.hubsync-part",
    STAGE_STATE_NAME,
)

Emit = Callable[[int, str], None]
CancelCheck = Callable[[], bool]
DiskUsage = Callable[[Any], Any]

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")
_UNC_WSL_RE = re.compile(r"^[\\/]{2}(?:wsl\$|wsl\.localhost)[\\/][^\\/]+(.*)$", re.IGNORECASE)


class AccelCancelled(Exception):
    """Raised when the Hub's cancel file appears while caching the game dump."""


class StagingUnavailable(Exception):
    """Output is on a Windows drive but cannot be staged in WSL ext4."""


# ----------------------------------------------------------------------------- paths
def _split(raw: str) -> list[str]:
    return [p for p in re.split(r"[\\/]", raw or "") if p]


def to_linux_path(raw: Any) -> str | None:
    """Return the Linux path for a Windows drive path, WSL UNC path or absolute POSIX path."""
    s = str(raw or "").strip()
    if not s:
        return None
    m = _UNC_WSL_RE.match(s)
    if m:
        return "/" + "/".join(_split(m.group(1)))
    m = _WIN_DRIVE_RE.match(s)
    if m:
        parts = _split(m.group(2) or "")
        base = f"{DRVFS_ROOT.rstrip('/')}/{m.group(1).lower()}"
        return base + ("/" + "/".join(parts) if parts else "")
    if s.startswith("/"):
        return str(PurePosixPath(s))
    return None


def is_drvfs_path(raw: Any) -> bool:
    """True when *raw* resolves to a Windows drive mounted via drvfs (``/mnt/<letter>``)."""
    lp = to_linux_path(raw)
    if lp is None:
        return False
    return re.match(rf"^{re.escape(DRVFS_ROOT.rstrip('/'))}/[A-Za-z](?:/|$)", lp) is not None


def _relative_to(linux_path: str | None, root: Path) -> PurePosixPath | None:
    """Relative path of *linux_path* under *root* (case-insensitive for Windows drive paths)."""
    if linux_path is None:
        return None
    path, base = PurePosixPath(linux_path), PurePosixPath(str(root))
    try:
        return path.relative_to(base)
    except ValueError:
        pass
    if not (is_drvfs_path(str(base)) and is_drvfs_path(str(path))) or len(path.parts) < len(base.parts):
        return None
    if all(a.casefold() == b.casefold() for a, b in zip(path.parts, base.parts)):
        return PurePosixPath(*path.parts[len(base.parts) :])
    return None


def wsl_unc(linux_path: Path | str, distro: str) -> str:
    """Windows-style UNC form of a path inside *distro*; every port's converter accepts it."""
    return "\\\\wsl.localhost\\" + distro + str(linux_path).replace("/", "\\")


def _user_form(linux_path: Path, windows_style: bool) -> str:
    if not windows_style:
        return str(linux_path)
    rel = _relative_to(str(linux_path), Path(DRVFS_ROOT))
    if rel is None or not rel.parts:
        return str(linux_path)
    drive, rest = rel.parts[0], rel.parts[1:]
    return f"{drive.upper()}:\\" + "\\".join(rest)


def safe_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(raw or "").strip().lower()).strip(".-")
    return slug or "port"


def _disk_usage(path: Any) -> Any:
    """``shutil.disk_usage`` of the nearest existing ancestor of *path*."""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p)


def _free_bytes(disk_usage: DiskUsage, path: Path) -> int:
    return int(disk_usage(path)[2])


def _tree_size(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


# ----------------------------------------------------------------------------- copy
def _copy_file(
    src: Path,
    dst: Path,
    st: os.stat_result,
    cancel_check: CancelCheck | None,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    """Copy with large buffered writes to a temp name, preserve mtime, then atomically replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.hubsync-part")
    total_sz = st.st_size
    written = 0
    last_cb = time.monotonic()
    try:
        with open(src, "rb", buffering=0) as fsrc, open(tmp, "wb", buffering=COPY_BUF) as fdst:
            n = 0
            while True:
                chunk = fsrc.read(COPY_BUF)
                if not chunk:
                    break
                fdst.write(chunk)
                written += len(chunk)
                n += 1
                if cancel_check is not None and n % _CANCEL_EVERY_CHUNKS == 0 and cancel_check():
                    raise AccelCancelled()
                if on_progress is not None and total_sz >= 32 * MIB:
                    now = time.monotonic()
                    if now - last_cb >= 1.5:
                        last_cb = now
                        on_progress(written, total_sz)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, dst)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _excluded(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _walk_files(
    root: Path,
    *,
    excludes: tuple[str, ...] = (),
    skip_dirs: frozenset[str] = frozenset(),
    dirs_out: list[PurePosixPath] | None = None,
    cancel_check: CancelCheck | None = None,
) -> list[tuple[PurePosixPath, Path, os.stat_result]]:
    """Files under *root* (symlinked directories are listed but not followed)."""
    out: list[tuple[PurePosixPath, Path, os.stat_result]] = []
    seen = 0
    for dirpath, dirs, files in os.walk(root):
        if cancel_check and cancel_check():
            raise AccelCancelled()
        dirs[:] = sorted(
            d for d in dirs if not _excluded(d, excludes) and os.path.join(dirpath, d) not in skip_dirs
        )
        if dirs_out is not None:
            for d in dirs:
                if not os.path.islink(os.path.join(dirpath, d)):
                    dirs_out.append(PurePosixPath((Path(dirpath) / d).relative_to(root).as_posix()))
        for name in sorted(files):
            if _excluded(name, excludes):
                continue
            seen += 1
            if cancel_check and (seen & 255) == 0 and cancel_check():
                raise AccelCancelled()
            full = Path(dirpath) / name
            try:
                st = full.stat()
            except OSError:
                continue
            out.append((PurePosixPath(full.relative_to(root).as_posix()), full, st))
    return out


@dataclass
class SyncStats:
    total: int = 0
    copied: int = 0
    skipped: int = 0
    kept_newer: int = 0
    bytes_copied: int = 0
    cancelled: bool = False


def sync_tree(
    src: Path,
    dst: Path,
    *,
    emit: Emit,
    label: str,
    cancel_check: CancelCheck | None = None,
    excludes: tuple[str, ...] = SYNC_EXCLUDES,
    keep_newer_than: float | None = None,
    built_since: float | None = None,
) -> SyncStats:
    """Incrementally mirror *src* into *dst* (skip same size+mtime, never delete in *dst*).

    With *keep_newer_than* (time of the last successful sync), a destination file modified
    after that time is never overwritten by a staged file that this build did not produce
    (staged mtime older than *built_since*).
    """
    stats = SyncStats()
    pending: list[tuple[PurePosixPath, Path, os.stat_result]] = []
    src_dirs: list[PurePosixPath] = []
    for rel, full, st in _walk_files(src, excludes=excludes, dirs_out=src_dirs):
        stats.total += 1
        target = dst / rel
        try:
            dst_st = target.stat()
            if dst_st.st_size == st.st_size and abs(dst_st.st_mtime - st.st_mtime) <= _MTIME_TOLERANCE_S:
                stats.skipped += 1
                continue
            if (
                keep_newer_than is not None
                and dst_st.st_mtime > keep_newer_than + _MTIME_TOLERANCE_S
                and (built_since is None or st.st_mtime < built_since - _MTIME_TOLERANCE_S)
            ):
                stats.kept_newer += 1
                emit(86, f"[sync] kept newer {rel} in {label} (changed outside this build)")
                continue
        except OSError:
            pass
        pending.append((rel, full, st))
    for rel_dir in src_dirs:
        (dst / rel_dir).mkdir(parents=True, exist_ok=True)

    total_bytes = sum(st.st_size for _r, _f, st in pending)
    if not pending:
        emit(95, f"[sync] Build output already up to date in {label} ({stats.skipped} files unchanged).")
        return stats

    emit(86, f"[sync] Copying build output to {label} ({len(pending)} files, {total_bytes / MIB:.1f} MiB)...")
    last_emit = time.monotonic()
    try:
        for idx, (rel, full, st) in enumerate(pending, 1):
            if cancel_check is not None and cancel_check():
                raise AccelCancelled()
            base_copied = stats.bytes_copied

            def _intra(done_b: int, file_b: int, _name: str = rel.name, _base: int = base_copied) -> None:
                frac_all = (_base + done_b) / total_bytes if total_bytes else idx / len(pending)
                file_pct = min(99, int(done_b * 100 / max(1, file_b)))
                emit(
                    86 + int(frac_all * 9),
                    f"[sync] Copying {_name}: {done_b / GIB:.2f} / {file_b / GIB:.2f} GiB ({file_pct}%)",
                )

            _copy_file(full, dst / rel, st, cancel_check, on_progress=_intra)
            stats.copied += 1
            stats.bytes_copied += st.st_size
            now = time.monotonic()
            if now - last_emit >= 2.0 or idx == len(pending):
                last_emit = now
                frac = stats.bytes_copied / total_bytes if total_bytes else idx / len(pending)
                emit(
                    86 + int(frac * 9),
                    f"[sync] {idx}/{len(pending)} files ({stats.bytes_copied / MIB:.1f}/{total_bytes / MIB:.1f} MiB)",
                )
    except AccelCancelled:
        stats.cancelled = True
        emit(95, f"[sync] Cancelled after {stats.copied} of {len(pending)} files.")
        return stats

    kept = f", {stats.kept_newer} newer kept" if stats.kept_newer else ""
    emit(95, f"[sync] Done: {stats.copied} copied, {stats.skipped} unchanged{kept} -> {label}")
    return stats


# ----------------------------------------------------------------------------- staging
@dataclass
class StagingPlan:
    """Mapping between the user's Windows-drive output root and its WSL ext4 mirror."""

    user_root: str
    real_root: Path
    stage_root: Path
    distro: str
    windows_style: bool
    synced_at: float = 0.0
    build_started: float = 0.0

    def ref(self, linux_path: Path) -> str:
        return wsl_unc(linux_path, self.distro)

    def to_user(self, value: str) -> str:
        rel = _relative_to(to_linux_path(value), self.stage_root)
        if rel is None:
            return value
        if not rel.parts:
            return self.user_root
        sep = "\\" if self.windows_style else "/"
        return self.user_root.rstrip("\\/") + sep + sep.join(rel.parts)


# Stage state (``<stage_root>/.hub-stage.json``): which real output folder the stage mirrors,
# the time of the last successful sync and whether a direct (non-staged) build ran since.
def load_stage_state(stage_root: Path) -> dict[str, Any]:
    return _load_manifest(stage_root / STAGE_STATE_NAME)


def save_stage_state(stage_root: Path, state: dict[str, Any]) -> None:
    stage_root.mkdir(parents=True, exist_ok=True)
    _write_manifest(stage_root / STAGE_STATE_NAME, state)


def mark_direct_build(slug: str) -> None:
    """Record that output was written directly (not via the stage) so the stage is stale."""
    stage_root = CACHE_ROOT / "staging" / safe_slug(slug)
    state = load_stage_state(stage_root)
    if state:
        state["mode"] = "direct"
        save_stage_state(stage_root, state)


def _is_work_cache_name(name: str) -> bool:
    return (
        name == ".work"
        or name.startswith(".work-")
        or name == "_work"
        or name.startswith("_work-")
    )


def _dir_has_work_cache(root: Path) -> bool:
    if not root.is_dir():
        return False
    for dirpath, dirnames, _ in os.walk(root):
        if any(_is_work_cache_name(d) for d in dirnames):
            return True
    return False


def _clear_stage(stage_root: Path) -> None:
    """Remove bulky staged outputs while preserving all ``.work*`` / ``_work*`` compile caches (top-level & nested)."""
    if not stage_root.is_dir():
        return
    for child in list(stage_root.iterdir()):
        if _is_work_cache_name(child.name) or child.name == STAGE_STATE_NAME:
            continue
        if child.is_dir() and not child.is_symlink():
            if _dir_has_work_cache(child):
                _clear_stage(child)
                try:
                    if not any(child.iterdir()):
                        child.rmdir()
                except OSError:
                    pass
            else:
                shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def _stage_has_output(stage_root: Path) -> bool:
    if not stage_root.is_dir():
        return False
    for child in stage_root.iterdir():
        if _is_work_cache_name(child.name) or child.name == STAGE_STATE_NAME:
            continue
        if child.is_dir() and not child.is_symlink():
            if _stage_has_output(child):
                return True
        else:
            return True
    return False


def _evict_old_stages(current: Path, emit: Emit) -> None:
    """Keep compile caches (.work*) across all ports while pruning bulky synced outputs from older ports."""
    base = current.parent
    if not base.is_dir():
        return

    def last_used(d: Path) -> float:
        state = load_stage_state(d)
        try:
            return float(state.get("last_used") or d.stat().st_mtime)
        except (OSError, TypeError, ValueError):
            return 0.0

    others = sorted((d for d in base.iterdir() if d.is_dir() and d != current), key=last_used, reverse=True)
    # 1) For ports beyond the single most recent other port, prune bulky already-synced payloads
    #    (romfs/data_*/shader_cache/.ffpkg) while preserving .work* Ninja/lifted compile caches so
    #    Fast Updates stay ~30-60s instead of recompiling all lifted C chunks from scratch.
    for d in others[MAX_FULL_OTHER_STAGES:MAX_OTHER_STAGES]:
        if _dir_has_work_cache(d):
            if _stage_has_output(d):
                _clear_stage(d)
                emit(9, f"[staging] Pruned synced outputs for {d.name} (kept .work compile cache for Fast Updates).")
        else:
            emit(9, f"[staging] Evicted staged build cache for {d.name} (keeping the most recent ports only).")
            shutil.rmtree(d, ignore_errors=True)
    # 2) Evict entire stages beyond MAX_OTHER_STAGES.
    for d in others[MAX_OTHER_STAGES:]:
        emit(9, f"[staging] Evicted staged build cache for {d.name} (keeping the most recent ports only).")
        shutil.rmtree(d, ignore_errors=True)


def _sweep_partial_copies(root: Path) -> None:
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.startswith(".") and name.endswith(".hubsync-part"):
                try:
                    os.unlink(os.path.join(dirpath, name))
                except OSError:
                    pass


def _cli_flag_value(cli: list[str] | None, flag: str) -> str | None:
    if not cli:
        return None
    for i, arg in enumerate(cli):
        if arg == flag and i + 1 < len(cli):
            return str(cli[i + 1])
        if arg.startswith(flag + "="):
            return arg[len(flag) + 1 :]
    return None


def _map_cli(cli: list[str], flags: tuple[str, ...], mapper: Callable[[str, str], str | None]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(cli):
        arg = str(cli[i])
        if arg in flags and i + 1 < len(cli):
            new = mapper(arg, str(cli[i + 1]))
            out.extend([arg, new if new is not None else str(cli[i + 1])])
            i += 2
            continue
        flag = next((f for f in flags if arg.startswith(f + "=")), None)
        if flag is not None:
            new = mapper(flag, arg[len(flag) + 1 :])
            out.append(f"{flag}={new}" if new is not None else arg)
        else:
            out.append(arg)
        i += 1
    return out


def output_root_raw(options: dict[str, Any], cli: list[str] | None) -> str | None:
    """User-facing output root: the ``--out`` flag or the parent of ``title_dir``."""
    out_flag = _cli_flag_value(cli, "--out")
    if out_flag:
        return out_flag
    title = options.get("title_dir")
    if not title:
        return None
    lp = to_linux_path(title)
    if lp is None:
        return None
    parent = PurePosixPath(lp).parent
    return _user_form(Path(str(parent)), bool(_WIN_DRIVE_RE.match(str(title))))


def plan_output_staging(
    options: dict[str, Any],
    cli: list[str] | None,
    *,
    slug: str,
    distro: str,
    staging_base: Path | None = None,
) -> tuple[dict[str, Any], StagingPlan | None]:
    """Remap output option paths under a drvfs output root to the WSL ext4 staging mirror."""
    root_raw = output_root_raw(options, cli)
    if not root_raw or not is_drvfs_path(root_raw):
        return dict(options), None
    if not distro:
        raise StagingUnavailable("the WSL distribution name is unknown")
    real_root = Path(str(to_linux_path(root_raw)))
    windows_style = bool(_WIN_DRIVE_RE.match(root_raw))
    plan = StagingPlan(
        user_root=_user_form(real_root, windows_style),
        real_root=real_root,
        stage_root=(staging_base or CACHE_ROOT / "staging") / safe_slug(slug),
        distro=distro,
        windows_style=windows_style,
    )

    def remap(value: str) -> str | None:
        rel = _relative_to(to_linux_path(value), real_root)
        return None if rel is None else plan.ref(plan.stage_root / rel)

    new = copy.deepcopy(options)
    for key in OUTPUT_KEYS:
        val = new.get(key)
        if isinstance(val, str) and val:
            mapped = remap(val)
            if mapped is not None:
                new[key] = mapped
    if cli is not None:
        new["cli_args"] = _map_cli([str(a) for a in cli], OUTPUT_FLAGS, lambda _f, v: remap(v))
    return new, plan


def _rewrite(obj: Any, plan: StagingPlan) -> Any:
    if isinstance(obj, str):
        return plan.to_user(obj)
    if isinstance(obj, list):
        return [_rewrite(x, plan) for x in obj]
    if isinstance(obj, dict):
        return {k: _rewrite(v, plan) for k, v in obj.items()}
    return obj


def rewrite_result_payload(payload: dict[str, Any], plan: StagingPlan) -> dict[str, Any]:
    """Map every staging path in a Hub result payload back to the user-facing output path."""
    out = _rewrite(payload, plan)
    if "port_config" in payload:
        out["port_config"] = payload["port_config"]
    return out


# ----------------------------------------------------------------------------- dump cache
def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_manifest(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def dump_manifest_path(slug: str) -> Path:
    """Manifest lives beside (not inside) the cached dump so builders never see it."""
    return CACHE_ROOT / "dumps" / f".{safe_slug(slug)}{MANIFEST_SUFFIX}"


def prepare_dump_cache(
    entries: list[tuple[Path, str]],
    *,
    slug: str,
    emit: Emit,
    disk_usage: DiskUsage | None = None,
    cancel_check: CancelCheck | None = None,
    skip_dirs: tuple[Path, ...] = (),
    margin: int = DUMP_FREE_MARGIN,
) -> dict[str, Path] | None:
    """Mirror decrypted dump sources into the single-slot WSL dump cache.

    *entries* are ``(source, relative_destination)`` pairs (``"."`` = cache root). Returns the
    cached path per destination, or ``None`` when the dump must be read directly.
    """
    disk_usage = disk_usage or _disk_usage
    base = CACHE_ROOT / "dumps"
    cache = base / safe_slug(slug)
    manifest_path = dump_manifest_path(slug)
    sources = {rel: str(src) for src, rel in entries}
    skip = frozenset(str(p) for p in skip_dirs)

    files: dict[str, tuple[Path, os.stat_result]] = {}
    src_dirs: set[str] = set()
    emit(6, "[cache] Scanning game dump...")
    for src, rel in entries:
        if cancel_check and cancel_check():
            raise AccelCancelled()
        if src.is_file():
            files[str(PurePosixPath(rel))] = (src, src.stat())
        elif src.is_dir():
            sub_dirs: list[PurePosixPath] = []
            if rel != ".":
                src_dirs.add(str(PurePosixPath(rel)))
            for sub, full, st in _walk_files(src, skip_dirs=skip, dirs_out=sub_dirs, cancel_check=cancel_check):
                files[str(PurePosixPath(rel) / sub)] = (full, st)
            src_dirs.update(str(PurePosixPath(rel) / d) for d in sub_dirs)
        else:
            emit(6, f"[cache] Game dump not found ({src}); reading it directly.")
            return None
    total_bytes = sum(st.st_size for _p, st in files.values())

    manifest = _load_manifest(manifest_path)
    known = manifest.get("files", {}) if manifest.get("sources") == sources else {}
    to_copy: list[str] = []
    for rel, (_src, st) in files.items():
        entry = known.get(rel)
        dest = cache / rel
        if (
            isinstance(entry, list)
            and entry == [st.st_size, st.st_mtime_ns]
            and dest.is_file()
            and dest.stat().st_size == st.st_size
        ):
            continue
        to_copy.append(rel)
    copy_bytes = sum(files[r][1].st_size for r in to_copy)

    reclaimable = 0
    others = [d for d in base.iterdir() if d.is_dir() and d.name != cache.name] if base.is_dir() else []
    for d in others:
        reclaimable += _tree_size(d)
    free = _free_bytes(disk_usage, base)
    needed = copy_bytes + margin
    if free + reclaimable < needed:
        emit(
            6,
            f"[cache] Not enough free space on the WSL disk to cache the game dump "
            f"({needed / GIB:.1f} GiB needed incl. {margin / GIB:.0f} GiB margin, "
            f"{(free + reclaimable) / GIB:.1f} GiB free); reading it directly from Windows.",
        )
        return None

    for d in others:
        emit(6, f"[cache] Evicting cached game dump for {d.name}...")
        dump_manifest_path(d.name).unlink(missing_ok=True)
        shutil.rmtree(d, ignore_errors=True)

    cache.mkdir(parents=True, exist_ok=True)
    if not known and any(cache.iterdir()):
        # Different sources than the cached copy: start from a clean slot.
        for child in cache.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()

    removed = 0
    for rel, full, _st in _walk_files(cache):
        if str(rel) not in files:
            full.unlink()
            removed += 1
    for dirpath, _dirs, _files in sorted(os.walk(cache), key=lambda t: len(t[0]), reverse=True):
        rel_dir = Path(dirpath).relative_to(cache).as_posix()
        if dirpath != str(cache) and rel_dir not in src_dirs and not os.listdir(dirpath):
            os.rmdir(dirpath)
    for rel_dir in src_dirs:  # mirror empty source directories too
        (cache / rel_dir).mkdir(parents=True, exist_ok=True)

    valid = {r: [files[r][1].st_size, files[r][1].st_mtime_ns] for r in files if r not in set(to_copy)}

    def save() -> None:
        _write_manifest(manifest_path, {"version": 1, "slug": slug, "sources": sources, "files": valid})

    if not to_copy:
        save()
        emit(9, f"[cache] Using cached game dump ({len(files)} files, {total_bytes / GIB:.2f} GiB, up to date).")
    else:
        emit(
            6,
            f"[cache] Copying game dump into WSL cache ({len(to_copy)} files, {copy_bytes / MIB:.1f} MiB; "
            f"{len(files) - len(to_copy)} already cached, {removed} removed)...",
        )
        done = 0
        last_emit = time.monotonic()
        try:
            for idx, rel in enumerate(to_copy, 1):
                if cancel_check is not None and cancel_check():
                    raise AccelCancelled()
                src, st = files[rel]
                _copy_file(src, cache / rel, st, cancel_check)
                valid[rel] = [st.st_size, st.st_mtime_ns]
                done += st.st_size
                now = time.monotonic()
                if now - last_emit >= 2.0 or idx == len(to_copy):
                    last_emit = now
                    emit(
                        6 + int(3 * done / max(1, copy_bytes)),
                        f"[cache] {idx}/{len(to_copy)} files ({done / MIB:.1f}/{copy_bytes / MIB:.1f} MiB)",
                    )
        finally:
            save()
        emit(9, f"[cache] Game dump cached in WSL ({len(files)} files, {total_bytes / GIB:.2f} GiB).")
    return {rel: cache / rel for _src, rel in entries}


# ----------------------------------------------------------------------------- orchestration
@dataclass
class AccelContext:
    payload: dict[str, Any]
    plan: StagingPlan | None = None
    cancel_path: Path | None = None
    dump_cache: dict[str, Path] = field(default_factory=dict)

    def cancel_requested(self) -> bool:
        return self.cancel_path is not None and self.cancel_path.is_file()


def _dump_entries(options: dict[str, Any], cli: list[str] | None) -> list[tuple[Path, str]]:
    entries: list[tuple[Path, str]] = []
    for flag in DUMP_FLAGS:
        val = _cli_flag_value(cli, flag)
        if val and is_drvfs_path(val):
            entries.append((Path(str(to_linux_path(val))), flag[2:]))
    if entries:
        return entries
    raw = options.get("game_dir") or options.get("game_input")
    if raw and is_drvfs_path(raw):
        p = Path(str(to_linux_path(raw)))
        if p.is_dir():
            return [(p, ".")]
        if p.is_file():
            return [(p, p.name)]
    return []


def _apply_dump_cache(
    payload: dict[str, Any],
    options: dict[str, Any],
    cli: list[str] | None,
    entries: list[tuple[Path, str]],
    cached: dict[str, Path],
    distro: str,
) -> list[str] | None:
    """Point dump options/flags at the cached copy; returns the updated CLI args (if any)."""
    by_src = {str(src): cached[rel] for src, rel in entries}

    def lookup(value: str) -> str | None:
        lp = to_linux_path(value)
        if lp is None:
            return None
        if lp in by_src:
            return wsl_unc(by_src[lp], distro)
        # Family C: game_dir is the parent of the cached exefs/romfs folders.
        kids = [src for src, rel in entries if rel in ("exefs", "romfs") and str(src.parent) == lp]
        if kids:
            return wsl_unc(cached["exefs" if "exefs" in cached else "romfs"].parent, distro)
        return None

    for key in ("game_dir", "game_input"):
        val = options.get(key)
        if isinstance(val, str) and val:
            mapped = lookup(val)
            if mapped is not None:
                options[key] = mapped
    if cli is None:
        return None
    new_cli = _map_cli([str(a) for a in cli], DUMP_FLAGS, lambda _f, v: lookup(v))
    if isinstance(payload.get("cli_args"), list):
        payload["cli_args"] = list(new_cli)
    if "cli_args" in options:
        options["cli_args"] = list(new_cli)
    return new_cli


def accelerate_payload(
    action: str,
    payload: dict[str, Any],
    *,
    slug: str,
    distro: str,
    emit: Emit,
    disk_usage: DiskUsage | None = None,
) -> AccelContext:
    """Return a copy of the bridge payload with dump cache + output staging applied when useful."""
    if action not in ("build", "ffpkg"):
        if action == "artwork":
            opts = payload.get("options") if isinstance(payload.get("options"), dict) else payload
            root_raw = output_root_raw(opts, None)
            if root_raw and is_drvfs_path(root_raw):
                mark_direct_build(slug)  # artwork writes straight into the real output folder
        return AccelContext(payload=payload)
    disk_usage = disk_usage or _disk_usage
    new_payload = copy.deepcopy(payload)
    has_options = isinstance(new_payload.get("options"), dict)
    options: dict[str, Any] = new_payload["options"] if has_options else new_payload
    opts_had_cli = "cli_args" in options
    cli_raw = new_payload.get("cli_args") if isinstance(new_payload.get("cli_args"), list) else options.get("cli_args")
    cli = [str(a) for a in cli_raw] if isinstance(cli_raw, list) else None
    cancel_lp = to_linux_path(new_payload.get("cancel_file")) if new_payload.get("cancel_file") else None
    ctx = AccelContext(payload=new_payload, cancel_path=Path(cancel_lp) if cancel_lp else None)

    # 1. Dump read cache (stage 1 "Dump"); packaging-only runs never need it.
    skip_wsl_dump_cache = bool(options.pop("_hub_skip_wsl_dump_cache", False))
    entries = _dump_entries(options, cli) if (action == "build" and not skip_wsl_dump_cache) else []
    if entries:
        if not distro:
            emit(6, "[cache] WSL distribution name unknown; reading the game dump directly.")
        else:
            out_raw = output_root_raw(options, cli)
            out_lp = to_linux_path(out_raw) if out_raw else None
            try:
                cached = prepare_dump_cache(
                    entries,
                    slug=slug,
                    emit=emit,
                    disk_usage=disk_usage,
                    cancel_check=ctx.cancel_requested,
                    skip_dirs=(Path(out_lp),) if out_lp else (),
                )
            except OSError as exc:
                emit(6, f"[cache] Could not cache the game dump ({exc}); reading it directly.")
                cached = None
            if cached:
                ctx.dump_cache = cached
                cli = _apply_dump_cache(new_payload, options, cli, entries, cached, distro)

    # 2. Output staging.
    root_raw = output_root_raw(options, cli)
    if not root_raw or not is_drvfs_path(root_raw):
        return ctx
    try:
        staged, plan = plan_output_staging(options, cli, slug=slug, distro=distro)
        if plan is None:
            return ctx
        free = _free_bytes(disk_usage, plan.stage_root)
        if free < STAGING_MIN_FREE:
            raise StagingUnavailable(
                f"only {free / GIB:.1f} GiB free on the WSL disk, {STAGING_MIN_FREE / GIB:.0f} GiB needed"
            )
        state = load_stage_state(plan.stage_root)
        same_root = state.get("real_root") == str(plan.real_root)
        current = same_root and state.get("mode") in ("staged", "building")
        if action == "ffpkg":
            title_rel = _relative_to(to_linux_path(options.get("title_dir")), plan.real_root)
            if not (same_root and state.get("mode") == "staged"):
                raise StagingUnavailable("the staged build is missing or out of date for this output folder")
            if title_rel is not None and not (plan.stage_root / title_rel / "eboot.bin").is_file():
                raise StagingUnavailable("no staged build to package yet")
        if not current and _stage_has_output(plan.stage_root):
            emit(
                9,
                "[staging] Output folder changed or a direct build ran since the last staged build; "
                "clearing stale staged files (compile caches kept).",
            )
            _clear_stage(plan.stage_root)
        now = time.time()
        plan.synced_at = float(state.get("synced_at") or 0.0) if same_root else 0.0
        plan.build_started = now
        save_stage_state(
            plan.stage_root,
            {
                "version": 1,
                "real_root": str(plan.real_root),
                "mode": "building",
                "synced_at": plan.synced_at,
                "build_started": now,
                "last_used": now,
            },
        )
        _evict_old_stages(plan.stage_root, emit)
    except (StagingUnavailable, OSError) as exc:
        mark_direct_build(slug)
        emit(9, f"[staging] Building directly in {root_raw} ({exc}).")
        return ctx

    new_cli = staged.get("cli_args") if cli is not None else None
    if not opts_had_cli:
        staged.pop("cli_args", None)
    options.clear()
    options.update(staged)
    if new_cli is not None and isinstance(new_payload.get("cli_args"), list):
        new_payload["cli_args"] = list(new_cli)
    ctx.plan = plan
    emit(
        9,
        f"[staging] Building on the fast WSL disk ({plan.stage_root}); "
        f"output is copied to {plan.user_root} when the build finishes.",
    )
    return ctx


def finish_staging(ctx: AccelContext, *, emit: Emit) -> bool:
    """Sync the staged output back to the user's output folder. False if cancelled."""
    plan = ctx.plan
    if plan is None:
        return True
    plan.real_root.mkdir(parents=True, exist_ok=True)
    _sweep_partial_copies(plan.real_root)
    stats = sync_tree(
        plan.stage_root,
        plan.real_root,
        emit=emit,
        label=plan.user_root,
        cancel_check=ctx.cancel_requested,
        keep_newer_than=plan.synced_at,
        built_since=plan.build_started,
    )
    if stats.cancelled:
        return False
    now = time.time()
    save_stage_state(
        plan.stage_root,
        {
            "version": 1,
            "real_root": str(plan.real_root),
            "mode": "staged",
            "synced_at": now,
            "build_started": plan.build_started,
            "last_used": now,
        },
    )
    return True
