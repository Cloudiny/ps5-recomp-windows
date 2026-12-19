# ps5-recomp-windows — Local timestamped save backup & restore manager.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Archive local game save folders safely before updates/uninstalls without touching PS5 saves."""

from __future__ import annotations

import json
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from hub import data_home


@dataclass(frozen=True)
class SaveBackupEntry:
    """Metadata describing a local save backup archive."""

    zip_path: Path
    port_id: str
    reason: str
    created_utc: str
    size_bytes: int
    file_count: int


def backups_dir(port_id: str) -> Path:
    return data_home() / "save_backups" / port_id


def create_save_backup(
    port_id: str,
    source_dir: Path,
    *,
    reason: str = "manual",
    dest_root: Path | None = None,
) -> SaveBackupEntry:
    """Create a timestamped ``.zip`` archive of a local save folder."""
    src = Path(source_dir)
    if not src.is_dir():
        raise FileNotFoundError(f"Save source directory does not exist: {src}")
    out_dir = Path(dest_root) if dest_root is not None else backups_dir(port_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    ts = now.strftime("%Y%m%d-%H%M%S")
    safe_reason = "".join(c if c.isalnum() or c in "-_" else "-" for c in reason).strip("-") or "manual"
    zip_path = out_dir / f"{port_id}-saves-{safe_reason}-{ts}.zip"
    tmp_path = zip_path.with_suffix(".zip.tmp")
    count = 0
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(src.rglob("*")):
                if item.is_file():
                    zf.write(item, item.relative_to(src).as_posix())
                    count += 1
            meta = {
                "port_id": port_id,
                "reason": safe_reason,
                "created_utc": now.isoformat(),
                "file_count": count,
            }
            zf.writestr("__hub_backup_meta__.json", json.dumps(meta, indent=2))
        tmp_path.replace(zip_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return SaveBackupEntry(
        zip_path=zip_path,
        port_id=port_id,
        reason=safe_reason,
        created_utc=now.isoformat(),
        size_bytes=zip_path.stat().st_size,
        file_count=count,
    )


def list_save_backups(port_id: str, *, dest_root: Path | None = None) -> list[SaveBackupEntry]:
    """List local save backups for *port_id*, newest first."""
    out_dir = Path(dest_root) if dest_root is not None else backups_dir(port_id)
    if not out_dir.is_dir():
        return []
    entries: list[SaveBackupEntry] = []
    for zp in sorted(out_dir.glob(f"{port_id}-saves-*.zip"), reverse=True):
        reason = "manual"
        created = ""
        count = 0
        try:
            with zipfile.ZipFile(zp, "r") as zf:
                if "__hub_backup_meta__.json" in zf.namelist():
                    meta = json.loads(zf.read("__hub_backup_meta__.json").decode("utf-8"))
                    reason = str(meta.get("reason", "manual"))
                    created = str(meta.get("created_utc", ""))
                    count = int(meta.get("file_count", 0))
                else:
                    count = len(zf.namelist())
        except Exception:
            continue
        entries.append(
            SaveBackupEntry(
                zip_path=zp,
                port_id=port_id,
                reason=reason,
                created_utc=created,
                size_bytes=zp.stat().st_size,
                file_count=count,
            )
        )
    return entries


def restore_save_backup(zip_path: Path, dest_dir: Path) -> int:
    """Safely extract a save backup archive into *dest_dir* (with zip-slip protection)."""
    zp = Path(zip_path)
    target = Path(dest_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    restored = 0
    with zipfile.ZipFile(zp, "r") as zf:
        for member in zf.infolist():
            if member.filename == "__hub_backup_meta__.json" or member.is_dir():
                continue
            out = (target / member.filename).resolve()
            if not str(out).startswith(str(target) + os.sep) and out != target:
                raise ValueError(f"Refusing unsafe archive member path: {member.filename!r}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src_f, open(out, "wb") as dst_f:
                dst_f.write(src_f.read())
            restored += 1
    return restored


@dataclass(frozen=True)
class DetectedEmulatorSave:
    """A decrypted Switch save folder discovered in a local PC emulator (read-only scan)."""

    emulator: str
    path: Path
    title_id: str
    file_count: int
    total_bytes: int
    modified_utc: str


# Official Switch Title IDs for ports whose saves can come from Switch 1 emulators
PORT_SWITCH_TITLE_IDS: dict[str, tuple[str, ...]] = {
    "totk": ("0100F2C0115B6000",),
    "eow": ("01008CF01BAAC000",),
    "bayo2": ("01007960049A0000", "010099F00499E000"),
    "bayo3": ("01004A4010FEA000",),
    "xc3n2": ("010074F013262000",),
}

_YUZU_FAMILY_EMUS: tuple[tuple[str, str], ...] = (
    ("Eden", "eden"),
    ("Citron", "citron"),
    ("Sudachi", "sudachi"),
    ("Suyu", "suyu"),
    ("Torzu", "torzu"),
    ("Yuzu", "yuzu"),
)

_RYUJINX_FAMILY_EMUS: tuple[tuple[str, str], ...] = (
    ("Ryujinx", "Ryujinx"),
    ("Ryubing", "Ryubing"),
    ("Kenji-NX", "Kenji-NX"),
)


def _summarize_save_dir(save_dir: Path) -> tuple[int, int, float]:
    count = 0
    total = 0
    newest = 0.0
    try:
        for p in save_dir.rglob("*"):
            if p.is_file() and not p.is_symlink():
                st = p.stat()
                count += 1
                total += st.st_size
                if st.st_mtime > newest:
                    newest = st.st_mtime
    except OSError:
        pass
    return count, total, newest


def _candidate_emulator_roots(extra_roots: list[tuple[str, str, Path]] | None = None) -> list[tuple[str, str, Path]]:
    """Return ``(emulator_name, family, base_dir)`` pairs for installed Switch emulators on Windows/Linux."""
    if extra_roots is not None:
        return list(extra_roots)
    roots: list[tuple[str, str, Path]] = []
    home = Path.home()
    appdata = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None
    localappdata = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else None

    for label, slug in _YUZU_FAMILY_EMUS:
        if appdata is not None:
            roots.append((label, "yuzu", appdata / slug))
        if localappdata is not None:
            roots.append((label, "yuzu", localappdata / slug))
        roots.append((label, "yuzu", home / ".local" / "share" / slug))
        flatpak_base = home / ".var" / "app"
        if flatpak_base.is_dir():
            try:
                for app_dir in flatpak_base.iterdir():
                    if slug in app_dir.name.lower():
                        roots.append((label, "yuzu", app_dir / "data" / slug))
            except OSError:
                pass

    for label, folder in _RYUJINX_FAMILY_EMUS:
        if appdata is not None:
            roots.append((label, "ryujinx", appdata / folder))
        roots.append((label, "ryujinx", home / ".config" / folder))
        roots.append((label, "ryujinx", home / ".local" / "share" / folder))
        flatpak_base = home / ".var" / "app"
        if flatpak_base.is_dir():
            try:
                for app_dir in flatpak_base.iterdir():
                    if folder.lower() in app_dir.name.lower():
                        roots.append((label, "ryujinx", app_dir / "config" / folder))
            except OSError:
                pass

    return roots


def detect_local_emulator_saves(
    port_id: str,
    *,
    extra_roots: list[tuple[str, str, Path]] | None = None,
) -> list[DetectedEmulatorSave]:
    """Read-only auto-detection of decrypted Switch emulator saves (Eden, Ryujinx, Citron, Sudachi, Suyu, Torzu, Yuzu)."""
    tids = {t.upper() for t in PORT_SWITCH_TITLE_IDS.get((port_id or "").strip().lower(), ())}
    if not tids:
        return []

    found: list[tuple[float, DetectedEmulatorSave]] = []
    seen_paths: set[Path] = set()

    for label, family, base in _candidate_emulator_roots(extra_roots):
        if not base.is_dir():
            continue
        if family == "yuzu":
            save_root = base / "nand" / "user" / "save" / "0000000000000000"
            if not save_root.is_dir():
                continue
            try:
                user_dirs = [d for d in save_root.iterdir() if d.is_dir()]
            except OSError:
                continue
            for udir in user_dirs:
                for tid in tids:
                    cand = udir / tid
                    if not cand.is_dir():
                        cand = udir / tid.lower()
                    if not cand.is_dir():
                        continue
                    resolved = cand.resolve()
                    if resolved in seen_paths:
                        continue
                    cnt, sz, mtime = _summarize_save_dir(resolved)
                    if cnt <= 0:
                        continue
                    seen_paths.add(resolved)
                    ts = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if mtime else ""
                    found.append(
                        (
                            mtime,
                            DetectedEmulatorSave(
                                emulator=label,
                                path=resolved,
                                title_id=tid,
                                file_count=cnt,
                                total_bytes=sz,
                                modified_utc=ts,
                            ),
                        )
                    )
        elif family == "ryujinx":
            save_root = base / "bis" / "user" / "save"
            if not save_root.is_dir():
                continue
            try:
                slot_dirs = [d for d in save_root.iterdir() if d.is_dir()]
            except OSError:
                continue
            for sdir in slot_dirs:
                extra_file = None
                for ename in ("ExtraData0", "extraData0"):
                    cand_extra = sdir / ename
                    if cand_extra.is_file():
                        extra_file = cand_extra
                        break
                if extra_file is None:
                    continue
                try:
                    raw = extra_file.read_bytes()
                except OSError:
                    continue
                if len(raw) < 8:
                    continue
                tid = f"{int.from_bytes(raw[:8], 'little'):016X}"
                if tid not in tids:
                    continue
                data_dir = sdir / "0"
                if not data_dir.is_dir():
                    continue
                resolved = data_dir.resolve()
                if resolved in seen_paths:
                    continue
                cnt, sz, mtime = _summarize_save_dir(resolved)
                if cnt <= 0:
                    continue
                seen_paths.add(resolved)
                ts = datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if mtime else ""
                found.append(
                    (
                        mtime,
                        DetectedEmulatorSave(
                            emulator=label,
                            path=resolved,
                            title_id=tid,
                            file_count=cnt,
                            total_bytes=sz,
                            modified_utc=ts,
                        ),
                    )
                )

    found.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in found]
