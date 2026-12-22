# ps5-recomp-windows — Universal Windows 10/11 Runner for Cloudiny PS5 Static Recompilations.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Universal Windows Hub & Shared WSL2 Runner for Linux PS5 Builder AppImages."""

from __future__ import annotations

import os
import re
import ssl
import threading
from pathlib import Path
from typing import Any

__version__ = "0.4.4"
RUNTIME_ABI_VERSION = 2

APP_NAME = "PS5RecompHub"
APP_TITLE = "PS5 Recomp Hub"
GITHUB_OWNER = "Cloudiny"
GITHUB_REPO = "Cloudiny/ps5-recomp-windows"
GITHUB_PROFILE_URL = "https://github.com/Cloudiny"
CODEBERG_BASE_URL = "https://codeberg.org"
CODEBERG_API_BASE = "https://codeberg.org/api/v1"
CODEBERG_PROFILE_URL = f"{CODEBERG_BASE_URL}/{GITHUB_OWNER}"
SUPPORT_URL = "https://buymeacoffee.com/Cloudiny"
CATALOG_URL = "https://cloudiny.github.io/data/ports.json"
CATALOG_FALLBACK_URL = f"{CODEBERG_BASE_URL}/{GITHUB_OWNER}/{GITHUB_OWNER}.github.io/raw/branch/main/data/ports.json"
COMMUNITY_CATALOG_URL = "https://cloudiny.github.io/data/community_ports.json"
COMMUNITY_CATALOG_FALLBACK_URL = (
    f"{CODEBERG_BASE_URL}/{GITHUB_OWNER}/{GITHUB_OWNER}.github.io/raw/branch/main/data/community_ports.json"
)
HUB_URL = "https://cloudiny.github.io"

DISTRO = "PS5RecompHub-v2"
WSL_USER = "ps5builder"
MARKER = "ps5recomp-hub-v2"
MARKER_PATH = "/etc/ps5recomp-hub-v2"
ROOTFS_NAME = "wsl-rootfs.tar"
SDK_ARCHIVE_NAME = "ps5-kit-v1.tar.zst"
SDK_ARCHIVE = SDK_ARCHIVE_NAME
SDK_ARCHIVE_SHA256 = "57f1c2a98b915eae28435387452bb91979a6b14847ffc9cc42a94903a4596081"
SDK_DIGEST = SDK_ARCHIVE_SHA256
SDK_SHARED_URL = "https://github.com/Cloudiny/ps5-kit/releases/download/ps5-kit-v1/ps5-kit-v1.tar.zst"
SDK_SHARED_FALLBACK_URL = f"{CODEBERG_BASE_URL}/{GITHUB_OWNER}/ps5-kit/releases/download/ps5-kit-v1/ps5-kit-v1.tar.zst"
SHARED_SDK_LINUX_DIR = f"/home/{WSL_USER}/.cache/ps5-kit-v1"

HUB_ROOT = Path(__file__).resolve().parent.parent


def hub_root() -> Path:
    """Return the root folder containing the Hub package (or extracted release folder)."""
    env_root = os.environ.get("PS5_RECOMP_HUB_ROOT", "").strip()
    if env_root:
        return Path(env_root)
    return HUB_ROOT


def is_ephemeral_mount_path(path: Path | str) -> bool:
    """Return True if *path* lies inside a read-only AppImage FUSE mount (/tmp/.mount_*)."""
    raw = str(path or "").replace("\\", "/")
    return raw.startswith("/tmp/.mount_") or "/.mount_" in raw


def default_output_root() -> Path:
    """Return a writable default parent directory for PS5 build outputs.

    Inside a Linux AppImage (``APPIMAGE`` set or ``/tmp/.mount_*`` hub root) or
    when ``hub_root() / "out"`` is not writable, uses ``~/PS5RecompBuilds`` so
    outputs never point at a read-only ephemeral FUSE mount.
    """
    home_builds = Path.home() / "PS5RecompBuilds"
    root = hub_root()
    if os.environ.get("APPIMAGE") or is_ephemeral_mount_path(root):
        return home_builds
    candidate = root / "out"
    if candidate.exists():
        return candidate if os.access(candidate, os.W_OK) else home_builds
    if root.exists() and os.access(root, os.W_OK):
        return candidate
    return home_builds


def data_home() -> Path:
    """Return writable per-user app data folder (%LOCALAPPDATA%\\PS5RecompHub on Windows)."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def config_home() -> Path:
    """Return writable per-user config folder."""
    if os.name == "nt":
        return data_home()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".config" / APP_NAME


_SSL_CTX_CACHE: ssl.SSLContext | None = None


def http_ssl_context() -> ssl.SSLContext:
    """Return a strict TLS ``SSLContext`` combining OS roots and bundled Mozilla CA roots.

    Fresh Windows 10/11 LTSC installs with Windows Update disabled do not auto-fetch
    third-party roots (e.g. USERTrust / Sectigo used by GameBanana CDN or Google Trust
    Services). Loading ``hub/data/cacert.pem`` alongside OS roots keeps strict TLS
    verification (``CERT_REQUIRED`` + hostname checks) working everywhere.
    """
    global _SSL_CTX_CACHE
    if _SSL_CTX_CACHE is not None:
        return _SSL_CTX_CACHE
    ctx = ssl.create_default_context()
    for candidate in (
        hub_root() / "hub" / "data" / "cacert.pem",
        HUB_ROOT / "hub" / "data" / "cacert.pem",
    ):
        if candidate.is_file():
            try:
                ctx.load_verify_locations(cafile=str(candidate))
                break
            except (ssl.SSLError, OSError):
                continue
    _SSL_CTX_CACHE = ctx
    return ctx


def urlopen_tls(req: Any, *, timeout: float = 15.0) -> Any:
    """Open an HTTP(S) request using :func:`http_ssl_context` (safe with test mocks)."""
    import urllib.request

    ctx = http_ssl_context()
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    except TypeError:
        return urllib.request.urlopen(req, timeout=timeout)


_MIRROR_LOCK = threading.Lock()
_FALLBACK_CHANNELS: dict[str, str] = {}
_GH_RELEASE_DL_RE = re.compile(
    r"^https?://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/(.+)$",
    re.IGNORECASE,
)


def mark_mirror_source(channel: str, mirror: str | None) -> None:
    """Track whether *channel* served data from primary GitHub (None) or a fallback mirror (e.g. 'Codeberg')."""
    key = str(channel or "default").strip() or "default"
    val = (mirror or "").strip() or None
    with _MIRROR_LOCK:
        if val is None:
            _FALLBACK_CHANNELS.pop(key, None)
        else:
            _FALLBACK_CHANNELS[key] = val


def get_fallback_mirror() -> str | None:
    """Return active fallback mirror name (e.g. 'Codeberg') if any channel fell back, else None."""
    with _MIRROR_LOCK:
        for val in _FALLBACK_CHANNELS.values():
            if val:
                return val
        return None


def reset_fallback_mirror() -> None:
    """Clear tracked fallback mirror channels (used on fresh retry or in tests)."""
    with _MIRROR_LOCK:
        _FALLBACK_CHANNELS.clear()


def codeberg_release_asset_url(url: str | None) -> str | None:
    """Rewrite a GitHub release asset URL to its equivalent Codeberg mirror URL, or return None."""
    if not url:
        return None
    m = _GH_RELEASE_DL_RE.match(url.strip())
    if not m:
        return None
    repo, tag, filename = m.group(1), m.group(2), m.group(3)
    return f"{CODEBERG_BASE_URL}/{repo}/releases/download/{tag}/{filename}"


def active_repo_url(repo: str) -> str:
    """Return the browser URL for *repo* using Codeberg if fallback is active, else GitHub."""
    clean = (repo or "").strip().strip("/")
    base = CODEBERG_BASE_URL if get_fallback_mirror() == "Codeberg" else "https://github.com"
    return f"{base}/{clean}"


def active_profile_url() -> str:
    """Return the active Cloudiny profile URL (Codeberg when fallback is active, else GitHub)."""
    return CODEBERG_PROFILE_URL if get_fallback_mirror() == "Codeberg" else GITHUB_PROFILE_URL
