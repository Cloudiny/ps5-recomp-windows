# ps5-recomp-windows — Conditional RomFS mod manager & GameBanana API v11 stdlib client.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Conditional mod capability detection, safe RomFS staging, and GameBanana v11 browsing."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from hub import APP_NAME, DISTRO, WSL_USER, __version__, data_home
from hub.catalog import PortEntry
from hub.wsl_runtime import decode_wsl, ensure_wsl_7zip

BUILTIN_GAMEBANANA_IDS: dict[str, int] = {
    "bayo2": 6745,
    "bayo3": 17404,
    "totk": 7617,
}

GAMEBANANA_API_BASE = "https://gamebanana.com/apiv11"
USER_AGENT = f"{APP_NAME}/{__version__} (+https://github.com/Cloudiny/ps5-recomp-windows)"

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")
_UNSAFE_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_FORBIDDEN_FILENAMES: frozenset[str] = frozenset(
    {
        "main",
        "main.npdm",
        "rtld",
        "sdk",
        "reshade.ini",
        "dxgi.dll",
        "d3d11.dll",
        "opengl32.dll",
    }
)
_FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".nro",
    ".nso",
    ".npdm",
    ".pchtxt",
    ".ips",
    ".dll",
    ".exe",
)


@dataclass(frozen=True)
class StagedMod:
    """Locally staged, validated RomFS mod ready for PS5 FTP upload."""

    name: str
    port_id: str
    path: Path
    file_count: int
    total_bytes: int
    mod_type: str = "romfs"


@dataclass
class GameBananaMod:
    """Metadata record from GameBanana API v11."""

    mod_id: int
    name: str
    author: str = ""
    summary: str = ""
    version: str = ""
    category: str = ""
    downloads: int = 0
    likes: int = 0
    thumb_url: str = ""
    profile_url: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)


def resolve_gamebanana_game_id(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> int:
    """Resolve the GameBanana game ID for *port*, honoring ``port_config`` overrides first."""
    if port_config:
        try:
            cfg_id = int(port_config.get("gamebanana_game_id") or 0)
            if cfg_id > 0:
                return cfg_id
        except (TypeError, ValueError):
            pass
    if int(getattr(port, "gamebanana_game_id", 0) or 0) > 0:
        return int(port.gamebanana_game_id)
    return BUILTIN_GAMEBANANA_IDS.get(port.id.strip().lower(), 0)


def port_supports_mods(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> bool:
    """Return True if *port* supports RomFS mods, evaluating overrides in strict priority."""
    if port_config:
        if "supports_mods" in port_config and port_config["supports_mods"] is not None:
            return bool(port_config["supports_mods"])
        try:
            if int(port_config.get("gamebanana_game_id") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass

    if getattr(port, "supports_mods", None) is not None:
        return bool(port.supports_mods)

    if resolve_gamebanana_game_id(port, port_config) > 0:
        return True

    badges = {str(b).strip().lower() for b in getattr(port, "badges", [])}
    return bool(badges & {"mods", "gamebanana"})


def staged_mods_dir(port_id: str) -> Path:
    """Return the local mod staging directory for *port_id*."""
    return data_home() / "mods" / _sanitize_mod_name(port_id)


def _sanitize_mod_name(raw_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw_name).strip()).strip("._-")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError(f"Invalid mod name: {raw_name!r}")
    return cleaned[:96]


def _validate_archive_member_path(member_name: str) -> list[str]:
    if not member_name or _UNSAFE_CHARS_RE.search(member_name):
        raise ValueError(f"Unsafe archive entry path: {member_name!r}")
    if member_name.startswith(("/", "\\")) or _DRIVE_LETTER_RE.match(member_name):
        raise ValueError(f"Absolute or drive-qualified archive path rejected: {member_name!r}")
    if "\\" in member_name:
        # Check raw backslash segments before normalizing to POSIX
        raw_parts = [p for p in member_name.split("\\") if p]
        if any(p in (".", "..") for p in raw_parts):
            raise ValueError(f"Path traversal archive entry rejected: {member_name!r}")
    posix_raw = member_name.replace("\\", "/")
    parts = [seg for seg in posix_raw.split("/") if seg]
    if not parts or any(seg in (".", "..") for seg in parts):
        raise ValueError(f"Path traversal archive entry rejected: {member_name!r}")
    return parts


def _check_forbidden_mod_entry(rel_posix: str) -> None:
    parts = [p.lower() for p in rel_posix.replace("\\", "/").split("/") if p]
    if not parts:
        return
    fname = parts[-1]
    if (
        "exefs" in parts
        or fname in _FORBIDDEN_FILENAMES
        or fname.startswith("subsdk")
        or fname.endswith(_FORBIDDEN_SUFFIXES)
        or "reshade" in rel_posix.lower()
    ):
        raise ValueError(
            f"Incompatible payload '{rel_posix}': PS5 static recompilations support RomFS mods only "
            "(Switch ExeFS patches, NRO/NSO binaries, .pchtxt/.ips, and ReShade DLLs cannot run on PS5)."
        )


def validate_mod_tree(mod_root: Path) -> dict[str, int]:
    """Validate a local mod folder for symlinks and incompatible Switch ExeFS/ReShade payloads."""
    root = Path(mod_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Mod path must be a real directory (not symlink): {root}")

    file_count = 0
    total_bytes = 0
    resolved_root = root.resolve()

    for current, dirs, files in os.walk(root, followlinks=False):
        cur_path = Path(current)
        for dname in dirs:
            dpath = cur_path / dname
            if dpath.is_symlink():
                raise ValueError(f"Symlink directory rejected inside mod tree: {dpath}")
        for fname in files:
            fpath = cur_path / fname
            if fpath.is_symlink():
                raise ValueError(f"Symlink file rejected inside mod tree: {fpath}")
            if not fpath.resolve().is_relative_to(resolved_root):
                raise ValueError(f"Path escape rejected inside mod tree: {fpath}")
            rel = fpath.relative_to(root).as_posix()
            _check_forbidden_mod_entry(rel)
            file_count += 1
            total_bytes += fpath.stat().st_size

    if file_count == 0:
        raise ValueError(f"No mod files found inside {root}")
    return {"file_count": file_count, "total_bytes": total_bytes}


def _extract_zip_safely(zip_path: Path, stage_dir: Path) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError(f"Mod archive is empty: {zip_path}")
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ValueError(f"Symlink entry rejected in ZIP archive: {info.filename!r}")
            if info.is_dir():
                if info.filename.strip("/\\"):
                    _validate_archive_member_path(info.filename)
                continue
            parts = _validate_archive_member_path(info.filename)
            _check_forbidden_mod_entry("/".join(parts))

        resolved_stage = stage_dir.resolve()
        for info in infos:
            if info.is_dir():
                continue
            parts = _validate_archive_member_path(info.filename)
            dest = (stage_dir / Path(*parts)).resolve()
            if not dest.is_relative_to(resolved_stage):
                raise ValueError(f"Zip-Slip path escape rejected: {info.filename!r}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def _parse_7z_slt_blocks(listing_text: str) -> list[dict[str, str]]:
    lines = listing_text.splitlines()
    start_idx = 0
    saw_separator = False
    for idx, raw in enumerate(lines):
        if raw.strip() == "----------":
            start_idx = idx + 1
            saw_separator = True
            break

    blocks: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for raw in lines[start_idx:]:
        stripped = raw.strip()
        if not stripped:
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        if " = " in raw:
            key, val = raw.split(" = ", 1)
            cur[key.strip()] = val.rstrip("\r\n")
        elif raw.rstrip().endswith(" ="):
            cur[raw.rstrip()[:-2].strip()] = ""
    if cur:
        blocks.append(cur)

    if not saw_separator:
        # Filter out archive-level header block if caller omitted the separator line
        blocks = [
            b
            for b in blocks
            if not ("Type" in b and "Physical Size" in b and "Size" not in b and "Mode" not in b and "Attributes" not in b)
        ]
    return blocks


def _validate_7z_slt_listing(listing_text: str, archive_name: str = "") -> None:
    """Validate every member in ``7z l -slt`` output before extracting a single byte."""
    blocks = _parse_7z_slt_blocks(listing_text)
    member_count = 0
    for entry in blocks:
        member_path = entry.get("Path", "").strip()
        if not member_path:
            continue

        mode = entry.get("Mode", "")
        attrs = entry.get("Attributes", "")
        if (
            "l" in mode.lower()
            or "L" in attrs
            or "reparse" in attrs.lower()
            or "Symbolic Link" in entry
        ):
            raise ValueError(f"Symlink entry rejected in 7z archive: {member_path!r}")

        parts = _validate_archive_member_path(member_path)
        _check_forbidden_mod_entry("/".join(parts))
        member_count += 1

    if member_count == 0:
        raise ValueError(f"Mod archive is empty or unreadable: {archive_name}")


def _extract_7z_safely(archive_path: Path, stage_dir: Path) -> None:
    if sys.platform == "win32":
        if not ensure_wsl_7zip():
            raise RuntimeError(
                "7-Zip is unavailable inside WSL2 to extract .7z mod archives. "
                "Re-pack the mod as .zip or extract it to a folder first."
            )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        tool_proc = subprocess.run(
            [
                "wsl.exe",
                "-d",
                DISTRO,
                "-u",
                WSL_USER,
                "--cd",
                "/",
                "--exec",
                "/bin/sh",
                "-c",
                "command -v 7z || command -v 7za || command -v 7zz",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        tool_lines = [ln.strip() for ln in decode_wsl(tool_proc.stdout).splitlines() if ln.strip()]
        if tool_proc.returncode != 0 or not tool_lines:
            raise RuntimeError(
                "7-Zip is unavailable inside WSL2 to extract .7z mod archives. "
                "Re-pack the mod as .zip or extract it to a folder first."
            )
        tool = tool_lines[0]

        arc_proc = subprocess.run(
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
                str(archive_path.resolve()),
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        win_arc = decode_wsl(arc_proc.stdout).strip()
        dst_proc = subprocess.run(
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
                str(stage_dir.resolve()),
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        win_dst = decode_wsl(dst_proc.stdout).strip()

        list_proc = subprocess.run(
            [
                "wsl.exe",
                "-d",
                DISTRO,
                "-u",
                WSL_USER,
                "--cd",
                "/",
                "--exec",
                tool,
                "l",
                "-slt",
                win_arc,
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        _validate_7z_slt_listing(decode_wsl(list_proc.stdout), archive_path.name)

        subprocess.run(
            [
                "wsl.exe",
                "-d",
                DISTRO,
                "-u",
                WSL_USER,
                "--cd",
                "/",
                "--exec",
                tool,
                "x",
                "-y",
                f"-o{win_dst}",
                win_arc,
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return

    tool = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
    if not tool:
        raise RuntimeError(
            "7-Zip (`7z`) is not installed on Linux to extract .7z archives. "
            "Install `p7zip-full` or extract the mod to a folder / .zip first."
        )
    list_proc = subprocess.run([tool, "l", "-slt", str(archive_path)], check=True, capture_output=True)
    _validate_7z_slt_listing(decode_wsl(list_proc.stdout), archive_path.name)
    subprocess.run([tool, "x", "-y", f"-o{stage_dir}", str(archive_path)], check=True, capture_output=True)


def stage_local_mod(
    src_path: Path,
    port_id: str,
    mod_name: str | None = None,
) -> StagedMod:
    """Validate and stage a local RomFS mod (folder, ``.zip``, or ``.7z``) into ``data_home()/mods/<port_id>``."""
    src = Path(src_path)
    if not src.exists():
        raise FileNotFoundError(f"Mod source does not exist: {src}")

    raw_name = mod_name if mod_name is not None else (src.name if src.is_dir() else src.stem)
    safe_name = _sanitize_mod_name(raw_name)

    base_dir = staged_mods_dir(port_id)
    base_dir.mkdir(parents=True, exist_ok=True)
    dest = base_dir / safe_name

    stage_tmp = Path(tempfile.mkdtemp(prefix=f".{safe_name}.", dir=str(base_dir)))
    try:
        if src.is_dir():
            validate_mod_tree(src)
            shutil.copytree(src, stage_tmp, symlinks=False, dirs_exist_ok=True)
        elif src.suffix.lower() == ".zip":
            _extract_zip_safely(src, stage_tmp)
        elif src.suffix.lower() == ".7z":
            _extract_7z_safely(src, stage_tmp)
        else:
            raise ValueError(f"Unsupported mod format '{src.suffix}': select a folder, .zip, or .7z archive.")

        stats = validate_mod_tree(stage_tmp)
        if dest.exists():
            shutil.rmtree(dest)
        stage_tmp.replace(dest)
    except Exception:
        shutil.rmtree(stage_tmp, ignore_errors=True)
        raise

    return StagedMod(
        name=safe_name,
        port_id=port_id,
        path=dest,
        file_count=stats["file_count"],
        total_bytes=stats["total_bytes"],
    )


def list_staged_mods(port_id: str) -> list[StagedMod]:
    """List locally staged RomFS mods for *port_id*."""
    base_dir = staged_mods_dir(port_id)
    if not base_dir.is_dir():
        return []
    mods: list[StagedMod] = []
    for entry in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") or not entry.is_dir() or entry.is_symlink():
            continue
        files = [f for f in entry.rglob("*") if f.is_file() and not f.is_symlink()]
        mods.append(
            StagedMod(
                name=entry.name,
                port_id=port_id,
                path=entry,
                file_count=len(files),
                total_bytes=sum(f.stat().st_size for f in files),
            )
        )
    return mods


def _validate_http_url(url: str) -> str:
    raw = str(url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsafe or invalid URL scheme (only http/https allowed): {raw!r}")
    return raw


def _http_get_json(url: str, *, timeout: float = 12.0) -> Any:
    safe_url = _validate_http_url(url)
    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_gb_record(raw: dict[str, Any]) -> GameBananaMod:
    submitter = raw.get("_aSubmitter") if isinstance(raw.get("_aSubmitter"), dict) else {}
    cat = raw.get("_aRootCategory") if isinstance(raw.get("_aRootCategory"), dict) else {}
    thumb_url = ""
    media = raw.get("_aPreviewMedia")
    if isinstance(media, dict) and isinstance(media.get("_aImages"), list) and media["_aImages"]:
        first_img = media["_aImages"][0]
        if isinstance(first_img, dict) and first_img.get("_sBaseUrl") and first_img.get("_sFile"):
            thumb_url = f"{first_img['_sBaseUrl'].rstrip('/')}/{first_img['_sFile'].lstrip('/')}"
    files = raw.get("_aFiles") if isinstance(raw.get("_aFiles"), list) else []
    return GameBananaMod(
        mod_id=int(raw.get("_idRow") or 0),
        name=str(raw.get("_sName") or "").strip(),
        author=str(submitter.get("_sName") or "").strip(),
        summary=str(raw.get("_sText") or raw.get("_sDescription") or "").strip(),
        version=str(raw.get("_sVersion") or "").strip(),
        category=str(cat.get("_sName") or "").strip(),
        downloads=int(raw.get("_nDownloadCount") or 0),
        likes=int(raw.get("_nLikeCount") or 0),
        thumb_url=thumb_url,
        profile_url=str(raw.get("_sProfileUrl") or "").strip(),
        files=[f for f in files if isinstance(f, dict)],
    )


def fetch_mods_page(
    game_id: int,
    *,
    page: int = 1,
    search: str = "",
    per_page: int = 15,
    api_base: str = GAMEBANANA_API_BASE,
    timeout: float = 12.0,
) -> tuple[list[GameBananaMod], int]:
    """Fetch a paginated list of mods from GameBanana API v11 using pure stdlib ``urllib``."""
    base = _validate_http_url(api_base).rstrip("/")
    params: dict[str, Any] = {
        "_nPage": max(1, int(page)),
        "_nPerpage": max(1, min(50, int(per_page))),
    }
    if search.strip():
        params["_sName"] = search.strip()
    query = urllib.parse.urlencode(params)
    url = f"{base}/Game/{int(game_id)}/Subfeed?{query}"
    data = _http_get_json(url, timeout=timeout)
    if isinstance(data, dict):
        records = data.get("_aRecords") or []
        meta = data.get("_aMetadata") if isinstance(data.get("_aMetadata"), dict) else {}
        total = int(meta.get("_nRecordCount") or len(records))
    elif isinstance(data, list):
        records = data
        total = len(data)
    else:
        return [], 0

    mods = [_parse_gb_record(r) for r in records if isinstance(r, dict)]
    return mods, total


search_gamebanana_mods = fetch_mods_page


def fetch_mod_detail(
    mod_id: int,
    *,
    api_base: str = GAMEBANANA_API_BASE,
    timeout: float = 12.0,
) -> GameBananaMod:
    """Fetch full mod profile and downloadable file list from GameBanana API v11."""
    base = _validate_http_url(api_base).rstrip("/")
    url = f"{base}/Mod/{int(mod_id)}/ProfilePage"
    data = _http_get_json(url, timeout=timeout)
    if not isinstance(data, dict):
        raise ValueError(f"Unexpected GameBanana response for mod {mod_id}")
    return _parse_gb_record(data)


def download_and_stage_mod(
    port_id: str,
    mod_info: GameBananaMod | int,
    *,
    file_index: int = 0,
    progress_cb: Callable[[int, str], None] | None = None,
    api_base: str = GAMEBANANA_API_BASE,
    timeout: float = 60.0,
) -> StagedMod:
    """Download a GameBanana mod archive over validated ``http``/``https`` and stage it safely."""
    mod = fetch_mod_detail(mod_info, api_base=api_base, timeout=timeout) if isinstance(mod_info, int) else mod_info
    if not mod.files:
        mod = fetch_mod_detail(mod.mod_id, api_base=api_base, timeout=timeout)
    if not mod.files or file_index >= len(mod.files):
        raise ValueError(f"No downloadable files found for GameBanana mod '{mod.name}' ({mod.mod_id}).")

    fentry = mod.files[file_index]
    dl_url = _validate_http_url(str(fentry.get("_sDownloadUrl") or ""))
    orig_fname = posixpath.basename(str(fentry.get("_sFile") or f"mod_{mod.mod_id}.zip"))
    suffix = Path(orig_fname).suffix.lower() or ".zip"
    if suffix not in (".zip", ".7z"):
        suffix = ".zip"

    dl_dir = data_home() / "mods" / ".downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)
    tmp_fd, raw_tmp = tempfile.mkstemp(prefix=f"gb_{mod.mod_id}_", suffix=suffix, dir=str(dl_dir))
    os.close(tmp_fd)
    tmp_path = Path(raw_tmp)

    try:
        req = urllib.request.Request(dl_url, headers={"User-Agent": USER_AGENT})
        downloaded = 0
        total = int(fentry.get("_nFilesize") or 0)
        with urllib.request.urlopen(req, timeout=timeout) as resp, tmp_path.open("wb") as out:
            if total <= 0:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total = int(cl)
            while True:
                chunk = resp.read(128 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                downloaded += len(chunk)
                if progress_cb and total > 0:
                    pct = min(90, int(downloaded * 90 / total))
                    progress_cb(pct, f"Downloading {orig_fname}...")
        if downloaded == 0:
            raise RuntimeError(f"Downloaded empty mod archive from {dl_url}")
        if progress_cb:
            progress_cb(95, f"Validating & staging {mod.name}...")
        return stage_local_mod(tmp_path, port_id, mod_name=mod.name or Path(orig_fname).stem)
    finally:
        tmp_path.unlink(missing_ok=True)


download_gamebanana_mod = download_and_stage_mod
