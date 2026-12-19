# ps5-recomp-windows — Catalog loader, GitHub Release AppImage resolver & verified downloader.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fetch Cloudiny PS5 port catalog, resolve latest Linux .AppImage releases, and manage cache."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from hub import APP_NAME, CATALOG_URL, GITHUB_OWNER, HUB_ROOT, __version__, config_home, data_home, urlopen_tls

FALLBACK_CATALOG_PATH = HUB_ROOT / "hub" / "data" / "ports_fallback.json"
USER_AGENT = f"{APP_NAME}/{__version__} (+https://github.com/Cloudiny/ps5-recomp-windows)"
_YT_ID_RE = re.compile(r"[A-Za-z0-9_-]{6,20}")


@dataclass
class PortEntry:
    id: str
    title_id: str
    name: str
    series: str
    repo: str | None
    status: str
    resolution: str
    fps: str
    accent: str
    accent2: str
    summary_en: str = ""
    summary_es: str = ""
    highlights_en: list[str] = field(default_factory=list)
    highlights_es: list[str] = field(default_factory=list)
    youtube_id: str = ""
    badges: list[str] = field(default_factory=list)
    release_soon: bool = False
    data_slug: str = ""
    gamebanana_game_id: int = 0
    supports_mods: bool | None = None
    supports_framegen: bool | None = None
    supports_fps_hud: bool | None = None
    supports_hud_position: bool | None = None
    default_res: str = ""
    default_fps_cap: int = 0
    default_hud_pos: str = ""
    default_framegen: str = ""
    default_fps_hud: bool | None = None
    has_gui: bool | None = None
    local_appimage: str = ""
    local_project_root: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PortEntry:
        port_id = str(raw.get("id", "")).strip()
        raw_slug = str(raw.get("data_slug") or "").strip()
        data_slug = raw_slug or (f"{port_id}-ps5" if port_id else "")
        raw_gb = raw.get("gamebanana_game_id")
        try:
            gamebanana_game_id = int(raw_gb) if raw_gb not in (None, "", False) else 0
        except (TypeError, ValueError):
            gamebanana_game_id = 0
        caps = raw.get("capabilities") if isinstance(raw.get("capabilities"), dict) else {}

        def _opt_bool(key: str, cap_key: str) -> bool | None:
            v = raw.get(key)
            if v is None:
                v = caps.get(cap_key)
            return None if v is None else bool(v)

        supports_mods = _opt_bool("supports_mods", "mods")
        supports_framegen = _opt_bool("supports_framegen", "framegen")
        supports_fps_hud = _opt_bool("supports_fps_hud", "fps_hud")
        supports_hud_position = _opt_bool("supports_hud_position", "hud_position")
        default_res = str(
            raw.get("default_res")
            or raw.get("default_resolution")
            or caps.get("default_res")
            or caps.get("default_resolution")
            or ""
        ).strip()
        raw_fps_cap = (
            raw.get("default_fps_cap")
            if raw.get("default_fps_cap") is not None
            else (
                raw.get("default_hz")
                if raw.get("default_hz") is not None
                else caps.get("default_fps_cap", caps.get("default_hz"))
            )
        )
        try:
            default_fps_cap = int(raw_fps_cap) if raw_fps_cap not in (None, "", False) else 0
        except (TypeError, ValueError):
            default_fps_cap = 0
        default_hud_pos = str(raw.get("default_hud_pos") or caps.get("default_hud_pos") or "").strip()
        default_framegen = str(
            raw.get("default_framegen")
            or raw.get("default_frame_gen")
            or caps.get("default_framegen")
            or caps.get("default_frame_gen")
            or ""
        ).strip().lower()
        raw_def_hud = raw.get("default_fps_hud")
        if raw_def_hud is None:
            raw_def_hud = caps.get("default_fps_hud")
        default_fps_hud: bool | None = None if raw_def_hud is None else bool(raw_def_hud)
        raw_gui = raw.get("has_gui")
        if raw_gui is None and raw.get("headless") is True:
            has_gui: bool | None = False
        else:
            has_gui = None if raw_gui is None else bool(raw_gui)
        return cls(
            id=port_id,
            title_id=str(raw.get("title_id", "")).strip(),
            name=str(raw.get("name", "")).strip(),
            series=str(raw.get("series", "")).strip(),
            repo=(str(raw["repo"]).strip() if raw.get("repo") else None),
            status=str(raw.get("status", "playable")).strip().lower(),
            resolution=str(raw.get("resolution", "")).strip(),
            fps=str(raw.get("fps", "")).strip(),
            accent=str(raw.get("accent", "#1a75ff")).strip(),
            accent2=str(raw.get("accent2", "#f5c542")).strip(),
            summary_en=str(raw.get("summary_en", "")).strip(),
            summary_es=str(raw.get("summary_es", "")).strip(),
            highlights_en=[str(x) for x in raw.get("highlights_en", [])],
            highlights_es=[str(x) for x in raw.get("highlights_es", [])],
            youtube_id=str(raw.get("youtube_id", "")).strip(),
            badges=[str(x) for x in raw.get("badges", [])],
            release_soon=bool(raw.get("release_soon", False)),
            data_slug=data_slug,
            gamebanana_game_id=gamebanana_game_id,
            supports_mods=supports_mods,
            supports_framegen=supports_framegen,
            supports_fps_hud=supports_fps_hud,
            supports_hud_position=supports_hud_position,
            default_res=default_res,
            default_fps_cap=default_fps_cap,
            default_hud_pos=default_hud_pos,
            default_framegen=default_framegen,
            default_fps_hud=default_fps_hud,
            has_gui=has_gui,
            local_appimage=str(raw.get("local_appimage") or "").strip(),
            local_project_root=str(raw.get("local_project_root") or "").strip(),
        )


SUPPORTED_HUD_POSITIONS: tuple[tuple[str, str], ...] = (
    ("top_right", "Top-Right"),
    ("top_center", "Top-Center"),
    ("top_left", "Top-Left"),
    ("bottom_left", "Bottom-Left"),
    ("bottom_right", "Bottom-Right"),
)

BUILTIN_FRAMEGEN_PORTS: frozenset[str] = frozenset({"totk", "dkb", "orbitals", "hwai"})
BUILTIN_HUD_POSITION_PORTS: frozenset[str] = frozenset({"bayo2", "bayo3", "fefw", "xc3n2", "eow", "hwai", "dkb", "totk"})
BUILTIN_DEFAULT_HUD_POS: dict[str, str] = {
    "bayo2": "top_right",
    "bayo3": "top_right",
    "fefw": "top_right",
    "totk": "top_right",
    "xc3n2": "bottom_left",
    "eow": "bottom_left",
    "hwai": "top_left",
    "orbitals": "top_left",
    "dkb": "top_center",
}
BUILTIN_DEFAULT_RES: dict[str, str] = {
    "hwai": "1920x1080",
}
BUILTIN_DEFAULT_FPS_CAP: dict[str, int] = {
    "orbitals": 30,
    "dkb": 30,
}
_DEFAULT_FRAMEGEN_ON_PORTS: frozenset[str] = frozenset({"orbitals", "hwai", "dkb", "totk"})

_RES_ALIASES: dict[str, str] = {
    "3840x2160": "3840x2160",
    "2160": "3840x2160",
    "2160p": "3840x2160",
    "4k": "3840x2160",
    "2560x1440": "2560x1440",
    "1440": "2560x1440",
    "1440p": "2560x1440",
    "1920x1080": "1920x1080",
    "1080": "1920x1080",
    "1080p": "1920x1080",
    "1280x720": "1280x720",
    "720": "1280x720",
    "720p": "1280x720",
}


def resolve_default_resolution(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> str:
    """Return canonical default PS5 output resolution ('2560x1440', '1920x1080', etc.) for *port*."""
    caps = (port_config or {}).get("capabilities") if isinstance((port_config or {}).get("capabilities"), dict) else {}
    for cand in (
        (port_config or {}).get("default_res"),
        (port_config or {}).get("default_resolution"),
        caps.get("default_res"),
        caps.get("default_resolution"),
        getattr(port, "default_res", ""),
        BUILTIN_DEFAULT_RES.get(port.id.strip().lower(), ""),
    ):
        norm = _RES_ALIASES.get(str(cand or "").strip().lower())
        if norm:
            return norm
    return "2560x1440"


def resolve_default_fps_cap(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> int:
    """Return canonical default FPS/Hz target (30, 60, or 120) for *port*."""
    caps = (port_config or {}).get("capabilities") if isinstance((port_config or {}).get("capabilities"), dict) else {}
    for cand in (
        (port_config or {}).get("default_fps_cap"),
        (port_config or {}).get("default_hz"),
        caps.get("default_fps_cap"),
        caps.get("default_hz"),
        getattr(port, "default_fps_cap", 0) or None,
        BUILTIN_DEFAULT_FPS_CAP.get(port.id.strip().lower()),
    ):
        if cand in (None, "", False):
            continue
        try:
            v = int(cand)
        except (TypeError, ValueError):
            continue
        if v <= 30:
            return 30
        if v >= 120:
            return 120
        return 60
    return 60


def resolve_default_fps_hud(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> bool:
    """Return default FPS HUD enabled state for *port*."""
    if not port_supports_fps_hud(port, port_config):
        return False
    caps = (port_config or {}).get("capabilities") if isinstance((port_config or {}).get("capabilities"), dict) else {}
    for cand in (
        (port_config or {}).get("default_fps_hud"),
        caps.get("default_fps_hud"),
        getattr(port, "default_fps_hud", None),
    ):
        if cand is not None:
            return bool(cand)
    return True


def port_supports_framegen(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> bool:
    """Return True if *port* supports Frame Generation (strict priority: port_config > catalog > builtin)."""
    if port_config:
        caps = port_config.get("capabilities") if isinstance(port_config.get("capabilities"), dict) else {}
        for v in (port_config.get("supports_framegen"), caps.get("framegen")):
            if v is not None:
                return bool(v)
    if getattr(port, "supports_framegen", None) is not None:
        return bool(port.supports_framegen)
    return port.id.strip().lower() in BUILTIN_FRAMEGEN_PORTS


def port_supports_hud_position(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> bool:
    """Return True if *port* supports configurable FPS HUD corner placement."""
    if port_config:
        caps = port_config.get("capabilities") if isinstance(port_config.get("capabilities"), dict) else {}
        for v in (port_config.get("supports_hud_position"), caps.get("hud_position")):
            if v is not None:
                return bool(v)
        if str(port_config.get("default_hud_pos") or "").strip():
            return True
    if getattr(port, "supports_hud_position", None) is not None:
        return bool(port.supports_hud_position)
    if str(getattr(port, "default_hud_pos", "") or "").strip():
        return True
    return port.id.strip().lower() in BUILTIN_HUD_POSITION_PORTS


def port_supports_fps_hud(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> bool:
    """Return True if *port* accepts the FPS HUD toggle option."""
    if port_config:
        caps = port_config.get("capabilities") if isinstance(port_config.get("capabilities"), dict) else {}
        for v in (port_config.get("supports_fps_hud"), caps.get("fps_hud")):
            if v is not None:
                return bool(v)
    if getattr(port, "supports_fps_hud", None) is not None:
        return bool(port.supports_fps_hud)
    return port_supports_hud_position(port, port_config)


def resolve_default_framegen(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> str:
    """Return default FrameGen value ('fsr3' or 'off') for *port*."""
    if not port_supports_framegen(port, port_config):
        return "off"
    valid = {"off", "fsr3"}
    caps = (port_config or {}).get("capabilities") if isinstance((port_config or {}).get("capabilities"), dict) else {}
    for cand in (
        (port_config or {}).get("default_framegen"),
        (port_config or {}).get("default_frame_gen"),
        caps.get("default_framegen"),
        caps.get("default_frame_gen"),
        getattr(port, "default_framegen", None),
    ):
        val = str(cand or "").strip().lower()
        if val in valid:
            return val
        if val in ("on", "true", "1", "2x"):
            return "fsr3"
    if (port.id or "").lower() in _DEFAULT_FRAMEGEN_ON_PORTS:
        return "fsr3"
    return "off"


def resolve_default_hud_pos(
    port: PortEntry,
    port_config: dict[str, Any] | None = None,
) -> str:
    """Return the canonical snake_case default FPS HUD position for *port*."""
    valid = {k for k, _ in SUPPORTED_HUD_POSITIONS}
    for cand in (
        (port_config or {}).get("default_hud_pos"),
        ((port_config or {}).get("capabilities") or {}).get("default_hud_pos")
        if isinstance((port_config or {}).get("capabilities"), dict)
        else None,
        getattr(port, "default_hud_pos", ""),
        BUILTIN_DEFAULT_HUD_POS.get(port.id.strip().lower(), ""),
    ):
        norm = str(cand or "").strip().lower().replace("-", "_")
        if norm in valid:
            return norm
    return "top_right"


@dataclass
class ReleaseAsset:
    tag: str
    name: str
    url: str
    size: int
    sha256_url: str | None = None


_PREFS_LOCK = threading.Lock()


def prefs_path() -> Path:
    return config_home() / "prefs.json"


def _load_prefs_unlocked() -> dict[str, Any]:
    try:
        p = prefs_path()
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def load_prefs() -> dict[str, Any]:
    with _PREFS_LOCK:
        return _load_prefs_unlocked()


def _write_prefs_unlocked(data: dict[str, Any]) -> None:
    tmp_path: Path | None = None
    try:
        p = prefs_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(
            prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent)
        )
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp_path, p)
        tmp_path = None
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def save_prefs(**updates: Any) -> None:
    with _PREFS_LOCK:
        data = _load_prefs_unlocked()
        for k, v in updates.items():
            if v is not None:
                data[k] = v
        _write_prefs_unlocked(data)


def _update_prefs(mutator: Callable[[dict[str, Any]], None]) -> None:
    """Atomically read-modify-write ``prefs.json`` while holding ``_PREFS_LOCK``."""
    with _PREFS_LOCK:
        data = _load_prefs_unlocked()
        mutator(data)
        _write_prefs_unlocked(data)


def get_custom_cover(port_id: str) -> Path | None:
    covers = load_prefs().get("covers", {})
    if isinstance(covers, dict):
        raw = str(covers.get(port_id, "")).strip()
        if raw:
            p = Path(raw)
            if p.is_file():
                return p
    return None


def set_custom_cover(port_id: str, cover_path: Path | None) -> None:
    def _mutate(data: dict[str, Any]) -> None:
        raw_covers = data.get("covers")
        covers = dict(raw_covers) if isinstance(raw_covers, dict) else {}
        if cover_path is None:
            covers.pop(port_id, None)
        else:
            covers[port_id] = str(cover_path)
        data["covers"] = covers

    _update_prefs(_mutate)


DEFAULT_PS5_STORAGE = "/data"
ALLOWED_PS5_STORAGE_ROOTS: tuple[str, ...] = ("/data", "/mnt/ext1")


def normalize_ps5_storage(raw: str | None) -> str:
    """Normalize stored PS5 drive selection to Internal SSD (``/data``) or M.2 SSD (``/mnt/ext1``)."""
    val = str(raw or "").strip()
    if not val or val.lower() == "auto":
        return DEFAULT_PS5_STORAGE
    norm = "/" + val.strip("/")
    return norm if norm in ALLOWED_PS5_STORAGE_ROOTS else DEFAULT_PS5_STORAGE


def get_ps5_prefs() -> dict[str, Any]:
    """Return global PS5 FTP connection settings from ``prefs.json``."""
    prefs = load_prefs()
    ip = str(prefs.get("ps5_ip", "") or "").strip()
    raw_port = prefs.get("ps5_port", 2121)
    try:
        port = int(raw_port) if raw_port not in (None, "", False) else 2121
    except (TypeError, ValueError):
        port = 2121
    if port <= 0 or port > 65535:
        port = 2121
    storage = normalize_ps5_storage(prefs.get("ps5_storage"))
    return {
        "ps5_ip": ip,
        "ps5_port": port,
        "ps5_storage": storage,
    }


def set_ps5_prefs(
    ip: str | None = None,
    port: int | None = None,
    storage: str | None = None,
) -> None:
    """Atomically update global PS5 FTP connection settings in ``prefs.json``."""

    def _mutate(data: dict[str, Any]) -> None:
        if ip is not None:
            data["ps5_ip"] = str(ip).strip()
        if port is not None:
            data["ps5_port"] = int(port)
        if storage is not None:
            data["ps5_storage"] = normalize_ps5_storage(storage)

    _update_prefs(_mutate)


def get_port_paths(port_id: str) -> dict[str, str]:
    """Return saved decrypted dump/output paths for *port_id*."""
    all_paths = load_prefs().get("port_paths", {})
    entry = all_paths.get(port_id, {}) if isinstance(all_paths, dict) else {}
    if not isinstance(entry, dict):
        entry = {}
    return {
        "dump_path": str(entry.get("dump_path", "") or ""),
        "out_root": str(entry.get("out_root", "") or ""),
    }


def set_port_paths(
    port_id: str,
    *,
    dump_path: str | None = None,
    out_root: str | None = None,
) -> None:
    """Atomically update saved decrypted dump/output paths for *port_id*."""

    def _mutate(data: dict[str, Any]) -> None:
        raw_all = data.get("port_paths")
        all_paths = dict(raw_all) if isinstance(raw_all, dict) else {}
        raw_entry = all_paths.get(port_id)
        entry = dict(raw_entry) if isinstance(raw_entry, dict) else {}
        if dump_path is not None:
            entry["dump_path"] = str(dump_path)
        if out_root is not None:
            entry["out_root"] = str(out_root)
        entry.pop("keys_path", None)
        all_paths[port_id] = entry
        data["port_paths"] = all_paths

    _update_prefs(_mutate)


def get_start_fullscreen() -> bool:
    """Return whether the Hub should launch in fullscreen mode by default."""
    return bool(load_prefs().get("start_fullscreen", True))


def set_start_fullscreen(enabled: bool) -> None:
    """Persist the default fullscreen startup preference."""
    save_prefs(start_fullscreen=bool(enabled))


def appimage_cache_dir() -> Path:
    d = data_home() / "appimages"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cached_appimage_for(port_id: str) -> tuple[str, Path] | None:
    """Return (tag, path) of the most recently cached .AppImage for a port, if present."""
    installed = load_prefs().get("installed_appimages", {})
    if isinstance(installed, dict) and port_id in installed:
        entry = installed[port_id]
        if isinstance(entry, dict):
            p = Path(str(entry.get("path", "")))
            if p.is_file():
                return str(entry.get("tag", "")), p
    return None


def record_cached_appimage(port_id: str, tag: str, path: Path) -> None:
    def _mutate(data: dict[str, Any]) -> None:
        raw_inst = data.get("installed_appimages")
        installed = dict(raw_inst) if isinstance(raw_inst, dict) else {}
        installed[port_id] = {"tag": tag, "path": str(path)}
        data["installed_appimages"] = installed

    _update_prefs(_mutate)


def _http_get_json(url: str, *, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen_tls(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cached_repo_stars() -> dict[str, int]:
    """Return cached `{full_name_lower: stars}` mapping from user preferences."""
    raw = load_prefs().get("repo_stars", {})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k).lower()] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def fetch_repo_stars(owner: str = GITHUB_OWNER, *, timeout: float = 6.0) -> dict[str, int]:
    """Fetch public repository star counts for *owner*, falling back to cached values on error."""
    safe_owner = urllib.parse.quote(owner, safe="")
    url = f"https://api.github.com/users/{safe_owner}/repos?per_page=100"
    try:
        raw = _http_get_json(url, timeout=timeout)
        if not isinstance(raw, list):
            return cached_repo_stars()
        stars: dict[str, int] = {}
        for r in raw:
            if isinstance(r, dict) and r.get("full_name"):
                stars[str(r["full_name"]).lower()] = int(r.get("stargazers_count") or 0)
        if stars:
            save_prefs(repo_stars=stars)
            return stars
        return cached_repo_stars()
    except Exception:
        return cached_repo_stars()


def youtube_thumb_cache_dir() -> Path:
    """Return writable cache directory for YouTube thumbnail JPEGs."""
    d = data_home() / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def youtube_thumb_cache_path(youtube_id: str) -> Path | None:
    """Validate *youtube_id* against safe characters and return its cache file path."""
    if not isinstance(youtube_id, str) or _YT_ID_RE.fullmatch(youtube_id) is None:
        return None
    return youtube_thumb_cache_dir() / f"{youtube_id}.jpg"


def fetch_youtube_thumb(youtube_id: str, *, timeout: float = 8.0) -> Path | None:
    """Download and cache a YouTube `hqdefault.jpg` thumbnail if valid JPEG, or return None."""
    dest = youtube_thumb_cache_path(youtube_id)
    if dest is None:
        return None
    try:
        if dest.is_file():
            with dest.open("rb") as fp:
                if fp.read(2) == b"\xff\xd8":
                    return dest
    except Exception:
        pass

    url = f"https://i.ytimg.com/vi/{youtube_id}/hqdefault.jpg"
    part = dest.with_name(f"{dest.name}.part")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen_tls(req, timeout=timeout) as resp:
            data = resp.read(5 * 1024 * 1024)
        if len(data) < 2 or data[:2] != b"\xff\xd8":
            part.unlink(missing_ok=True)
            return None
        part.write_bytes(data)
        os.replace(part, dest)
        return dest
    except Exception:
        part.unlink(missing_ok=True)
        return None


def local_ports_path() -> Path:
    """Path to optional private/unreleased developer ports overlay (``local_ports.json``)."""
    return config_home() / "local_ports.json"


def load_local_ports(path: Path | None = None) -> list[PortEntry]:
    """Load optional developer-local ports from ``local_ports.json`` (never published)."""
    target = path if path is not None else local_ports_path()
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        entries: list[PortEntry] = []
        for item in raw:
            if not isinstance(item, dict) or not str(item.get("id", "")).strip():
                continue
            entry = PortEntry.from_dict(item)
            if "LOCAL DEV" not in entry.badges:
                entry.badges.append("LOCAL DEV")
            entries.append(entry)
        return entries
    except Exception:
        return []


def _merge_local_ports(base: list[PortEntry], local_entries: list[PortEntry]) -> list[PortEntry]:
    if not local_entries:
        return base
    by_id: dict[str, int] = {e.id: i for i, e in enumerate(base)}
    merged = list(base)
    for loc in local_entries:
        if loc.id in by_id:
            merged[by_id[loc.id]] = loc
        else:
            by_id[loc.id] = len(merged)
            merged.append(loc)
    return merged


def load_catalog(*, prefer_live: bool = True, timeout: float = 6.0) -> tuple[list[PortEntry], bool]:
    """Load catalog entries from cloudiny.github.io (falling back to bundled offline JSON)
    and overlay any private developer ports from ``local_ports.json``.

    Returns ``(entries, is_live)``.
    """
    entries: list[PortEntry] = []
    is_live = False
    if prefer_live:
        try:
            raw = _http_get_json(CATALOG_URL, timeout=timeout)
            if isinstance(raw, list) and raw:
                entries = [PortEntry.from_dict(item) for item in raw if isinstance(item, dict)]
                is_live = True
        except Exception:
            pass
    if not entries and FALLBACK_CATALOG_PATH.is_file():
        raw = json.loads(FALLBACK_CATALOG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            entries = [PortEntry.from_dict(item) for item in raw if isinstance(item, dict)]
    return _merge_local_ports(entries, load_local_ports()), is_live


def filter_ports(entries: list[PortEntry], query: str) -> list[PortEntry]:
    """Case-insensitive filter matching Title ID, game name, series, or slug."""
    q = query.strip().lower()
    if not q:
        return list(entries)
    out: list[PortEntry] = []
    for e in entries:
        hay = f"{e.title_id} {e.name} {e.series} {e.id}".lower()
        if q in hay:
            out.append(e)
    return out


def resolve_latest_appimage(repo: str, *, timeout: float = 10.0) -> ReleaseAsset:
    """Resolve the latest Linux x64 `.AppImage` asset (and optional `.sha256`) from GitHub Releases."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    data = _http_get_json(url, timeout=timeout)
    tag = str(data.get("tag_name", "")).strip() or "latest"
    assets = data.get("assets", [])
    appimage_asset: dict[str, Any] | None = None
    for a in assets:
        name = str(a.get("name", ""))
        if name.endswith(".AppImage"):
            appimage_asset = a
            break
    if appimage_asset is None:
        raise FileNotFoundError(
            f"No Linux .AppImage asset found in latest release ({tag}) of https://github.com/{repo}"
        )
    name = str(appimage_asset["name"])
    sha_name = f"{name}.sha256"
    sha_url: str | None = None
    for a in assets:
        if str(a.get("name", "")) == sha_name:
            sha_url = str(a["browser_download_url"])
            break
    return ReleaseAsset(
        tag=tag,
        name=name,
        url=str(appimage_asset["browser_download_url"]),
        size=int(appimage_asset.get("size", 0)),
        sha256_url=sha_url,
    )


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_appimage(
    port_id: str,
    asset: ReleaseAsset,
    *,
    progress_cb: Callable[[int, str], None] | None = None,
    dest_dir: Path | None = None,
) -> Path:
    """Download a port's Linux `.AppImage` with SHA-256 verification and atomic publish."""
    target_dir = dest_dir or (appimage_cache_dir() / port_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / asset.name

    expected_sha: str | None = None
    if asset.sha256_url:
        try:
            req = urllib.request.Request(asset.sha256_url, headers={"User-Agent": USER_AGENT})
            with urlopen_tls(req, timeout=15) as r:
                raw_sha = r.read().decode("ascii", errors="ignore").strip()
                tok = raw_sha.split()[0].lower() if raw_sha else ""
                if len(tok) == 64:
                    expected_sha = tok
        except Exception:
            expected_sha = None

    if dest.is_file() and (expected_sha is None or file_sha256(dest) == expected_sha):
        if progress_cb:
            progress_cb(100, f"Cached {asset.name} ({asset.tag})")
        record_cached_appimage(port_id, asset.tag, dest)
        return dest

    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(asset.url, headers={"User-Agent": USER_AGENT})
    downloaded = 0
    total = asset.size
    with urlopen_tls(req, timeout=60) as resp, tmp.open("wb") as out:
        if total <= 0:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                total = int(cl)
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            downloaded += len(chunk)
            if progress_cb and total > 0:
                pct = min(98, int(downloaded * 98 / total))
                progress_cb(
                    pct,
                    f"Downloading {asset.name} ({downloaded / (1024**2):.1f}/{total / (1024**2):.1f} MB)...",
                )
    if expected_sha is not None:
        got = file_sha256(tmp)
        if got != expected_sha:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(
                f"SHA-256 mismatch for {asset.name}: expected {expected_sha[:12]}..., got {got[:12]}..."
            )
    tmp.replace(dest)
    if progress_cb:
        progress_cb(100, f"Verified {asset.name} ({asset.tag})")
    record_cached_appimage(port_id, asset.tag, dest)
    return dest
