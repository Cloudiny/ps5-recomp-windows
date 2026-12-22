# ps5-recomp-windows — Cross-platform verified self-updater for PS5RecompHub.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check GitHub Releases for Hub updates, verify SHA-256 downloads, and apply safely."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from hub import (
    APP_NAME,
    CODEBERG_API_BASE,
    CODEBERG_BASE_URL,
    GITHUB_REPO,
    RUNTIME_ABI_VERSION,
    __version__,
    codeberg_release_asset_url,
    hub_root,
    mark_mirror_source,
    urlopen_tls,
)

USER_AGENT = f"{APP_NAME}/{__version__} (+https://github.com/Cloudiny/ps5-recomp-windows)"

_SEMVER_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_CORE_ALLOWED_FILES = frozenset({"manifest.json", "LICENSE", "NOTICE", "README.md"})
_CORE_ALLOWED_DIRS = frozenset({"hub", "assets"})
_APPIMAGE_STALE_ENV_VARS = (
    "APPIMAGE",
    "APPDIR",
    "ARGV0",
    "OWD",
    "PYTHONPATH",
    "PS5_RECOMP_HUB_ROOT",
)

ProgressCb = Callable[[int, str], None]


@dataclass(frozen=True)
class HubUpdateInfo:
    """Metadata describing an available PS5RecompHub update."""

    current_version: str
    latest_version: str
    tag: str
    update_kind: str
    release_url: str
    asset_name: str | None = None
    asset_url: str | None = None
    sha256_url: str | None = None
    size: int = 0
    notes: str = ""
    mirror: str | None = None


def parse_semver(version: str) -> tuple[int, int, int, tuple[int | str, ...]]:
    """Parse a SemVer string (with optional leading 'v') into a comparable tuple."""
    match = _SEMVER_RE.match(version.strip())
    if match is None:
        raise ValueError(f"Invalid semantic version: {version!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    raw_pre = match.group(4)
    if not raw_pre:
        return (major, minor, patch, ())
    pre_parts: list[int | str] = []
    for part in raw_pre.split("."):
        if not part:
            raise ValueError(f"Invalid prerelease identifier in version: {version!r}")
        if part.isdigit():
            pre_parts.append(int(part))
        else:
            pre_parts.append(part)
    return (major, minor, patch, tuple(pre_parts))


def _semver_sort_key(
    parsed: tuple[int, int, int, tuple[int | str, ...]],
) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    major, minor, patch, pre = parsed
    is_final = 1 if not pre else 0
    pre_key = tuple((0, p) if isinstance(p, int) else (1, p) for p in pre)
    return (major, minor, patch, is_final, pre_key)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True iff *latest* is strictly newer than *current* under SemVer 2.0.0."""
    try:
        parsed_latest = parse_semver(latest)
        parsed_current = parse_semver(current)
    except ValueError:
        return False
    return _semver_sort_key(parsed_latest) > _semver_sort_key(parsed_current)


def classify_release_update_mode(notes: str) -> str:
    """Classify a port release note as 'fast' (eboot.bin only), 'full' (full rebuild), or 'unknown'.

    Note: Releases often mention "Full Rebuild Required" for *new* installs or migrating from .ffpkg
    right below "Fast Update Only" for existing loose installs — so check fast-update markers first.
    """
    low = (notes or "").lower()
    if not low.strip():
        return "unknown"
    if any(tok in low for tok in ("fast update only", "eboot.bin only", "eboot_only", "send `eboot.bin`", "send eboot.bin")):
        return "fast"
    if any(tok in low for tok in ("full rebuild required", "requires full rebuild", "full rebuild needed")):
        return "full"
    return "unknown"


def strip_support_from_notes(notes: str) -> str:
    """Remove voluntary Buy Me a Coffee / tip-jar blocks for the in-app What's New popup."""
    out: list[str] = []
    skip_section = False
    for raw in (notes or "").splitlines():
        low = raw.strip().lower()
        # Drop standalone support headings and their immediate lines until next heading.
        if low.startswith("#") and any(k in low for k in ("buy me a coffee", "support the project", "donate", "apoya el proyecto")):
            skip_section = True
            continue
        if skip_section and low.startswith("#"):
            skip_section = False
        if skip_section:
            continue
        if any(k in low for k in ("buymeacoffee.com", "buy me a coffee", "buy_me_a_coffee", "bmc_button")):
            continue
        out.append(raw)
    # Collapse excessive blank lines
    cleaned: list[str] = []
    blank_run = 0
    for ln in out:
        if not ln.strip():
            blank_run += 1
            if blank_run <= 1:
                cleaned.append("")
        else:
            blank_run = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def extract_tag_from_appimage_name(name: str) -> str | None:
    """Extract a semver tag like 'v0.3.3' or 'v0.3.1-ps5' from an AppImage filename if present."""
    stem = re.sub(r"-(?:linux|windows)-(?:x64|arm64)\.AppImage$", "", str(name or ""), flags=re.I)
    m = re.search(r"(v\d+\.\d+\.\d+(?:-(?:rc|alpha|beta|ps5)[0-9A-Za-z.]*)?)", stem)
    return m.group(1) if m else None


def _validate_http_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported URL scheme {scheme!r} for {url!r}; expected http or https")
    return url


def _http_get_json(url: str, *, timeout: float = 10.0) -> Any:
    _validate_http_url(url)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urlopen_tls(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_safe_asset_name(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    if any(ch in name for ch in ("/", "\\", ":", "\x00")) or ".." in name:
        return False
    return Path(name).name == name


def _find_asset_pair(
    assets: list[dict[str, Any]], suffix: str
) -> tuple[dict[str, Any], str] | None:
    by_name = {
        str(a.get("name", "")): a
        for a in assets
        if isinstance(a, dict) and _is_safe_asset_name(str(a.get("name", "")))
    }
    for name, asset in by_name.items():
        if name.endswith(suffix) and asset.get("browser_download_url"):
            sha_asset = by_name.get(f"{name}.sha256")
            if sha_asset and sha_asset.get("browser_download_url"):
                return asset, str(sha_asset["browser_download_url"])
    return None


def _is_writable_appimage(path_str: str) -> bool:
    if not path_str:
        return False
    p = Path(path_str)
    return p.is_file() and os.access(p, os.W_OK) and os.access(p.parent, os.W_OK)


def _is_writable_windows_install(root: Path | None = None) -> bool:
    target_root = Path(root) if root is not None else hub_root()
    has_exe = (target_root / f"{APP_NAME}.exe").is_file() or (
        target_root.parent / f"{APP_NAME}.exe"
    ).is_file()
    if not has_exe:
        return False
    project_dir = target_root / "project"
    if not project_dir.is_dir():
        project_dir = target_root
    return project_dir.is_dir() and os.access(project_dir, os.W_OK)


def check_for_hub_update(
    *,
    repo: str = GITHUB_REPO,
    current_version: str = __version__,
    platform: str | None = None,
    appimage_path: str | Path | None = None,
    hub_install_root: Path | None = None,
    api_base: str = "https://api.github.com",
    fallback_api_base: str | None = None,
    timeout: float = 10.0,
) -> HubUpdateInfo | None:
    """Query GitHub Releases (with automatic Codeberg fallback) for a newer Hub version."""
    primary_base = api_base.rstrip("/")
    url = f"{primary_base}/repos/{repo}/releases/latest"
    mirror_used: str | None = None
    effective_fallback = (
        fallback_api_base.rstrip("/")
        if fallback_api_base
        else (CODEBERG_API_BASE if primary_base == "https://api.github.com" else None)
    )
    try:
        data = _http_get_json(url, timeout=timeout)
        if primary_base == "https://api.github.com":
            mark_mirror_source("hub_update", None)
    except Exception as primary_exc:
        if not effective_fallback:
            raise
        cb_url = f"{effective_fallback}/repos/{repo}/releases/latest"
        try:
            data = _http_get_json(cb_url, timeout=timeout)
            mirror_used = "Codeberg"
            mark_mirror_source("hub_update", "Codeberg")
            url = cb_url
        except Exception:
            raise primary_exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from {url}, got {type(data).__name__}")
    tag = str(data.get("tag_name", "")).strip()
    if not tag or not is_newer_version(tag, current_version):
        return None

    maj, min_v, pat, pre = parse_semver(tag)
    latest_version = f"{maj}.{min_v}.{pat}" + (
        f"-{'.'.join(str(x) for x in pre)}" if pre else ""
    )
    release_host = CODEBERG_BASE_URL if mirror_used == "Codeberg" else "https://github.com"
    fallback_release_url = f"{release_host}/{repo}/releases/tag/{tag}"
    raw_release_url = str(data.get("html_url") or "").strip()
    try:
        release_url = (
            _validate_http_url(raw_release_url) if raw_release_url else fallback_release_url
        )
    except ValueError:
        release_url = fallback_release_url
    body = str(data.get("body") or "")
    raw_assets = data.get("assets")
    assets = raw_assets if isinstance(raw_assets, list) else []

    plat = (platform or sys.platform).lower()
    update_kind = "manual_release"
    asset_name: str | None = None
    asset_url: str | None = None
    sha256_url: str | None = None
    size = 0

    if plat.startswith("linux"):
        raw_appimage = (
            str(appimage_path)
            if appimage_path is not None
            else os.environ.get("APPIMAGE", "").strip()
        )
        if _is_writable_appimage(raw_appimage):
            pair = _find_asset_pair(assets, "-linux-x64.AppImage")
            if pair is not None:
                asset, sha_url = pair
                update_kind = "linux_appimage"
                asset_name = str(asset["name"])
                asset_url = str(asset["browser_download_url"])
                sha256_url = sha_url
                size = int(asset.get("size") or 0)
    elif plat.startswith("win"):
        if (
            "[requires-full-reinstall]" not in body.lower()
            and _is_writable_windows_install(hub_install_root)
        ):
            pair = _find_asset_pair(assets, "-core-update.zip")
            if pair is not None:
                asset, sha_url = pair
                update_kind = "windows_core_zip"
                asset_name = str(asset["name"])
                asset_url = str(asset["browser_download_url"])
                sha256_url = sha_url
                size = int(asset.get("size") or 0)

    return HubUpdateInfo(
        current_version=current_version,
        latest_version=latest_version,
        tag=tag,
        update_kind=update_kind,
        release_url=release_url,
        asset_name=asset_name,
        asset_url=asset_url,
        sha256_url=sha256_url,
        size=size,
        notes=body,
        mirror=mirror_used,
    )


def _fetch_verified_sha256_text(sha256_url: str, *, timeout: float) -> str:
    sha_req = urllib.request.Request(sha256_url, headers={"User-Agent": USER_AGENT})
    with urlopen_tls(sha_req, timeout=min(timeout, 20.0)) as resp:
        raw_bytes = resp.read(4096)
    try:
        raw_sha = raw_bytes.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"Invalid non-ASCII SHA-256 digest payload from {sha256_url}") from exc
    expected_sha = raw_sha.split()[0].lower() if raw_sha else ""
    if len(expected_sha) != 64 or not all(c in "0123456789abcdef" for c in expected_sha):
        raise RuntimeError(f"Invalid SHA-256 digest payload from {sha256_url}")
    return expected_sha


def download_verified_asset(
    asset_url: str,
    sha256_url: str,
    dest: Path,
    *,
    progress_cb: ProgressCb | None = None,
    timeout: float = 60.0,
    fallback_asset_url: str | None = None,
    fallback_sha256_url: str | None = None,
) -> Path:
    """Download *asset_url* to *dest* via a `.part` temp file and verify its `.sha256` (with Codeberg fallback)."""
    _validate_http_url(asset_url)
    _validate_http_url(sha256_url)

    fb_asset = fallback_asset_url or codeberg_release_asset_url(asset_url)
    fb_sha = fallback_sha256_url or codeberg_release_asset_url(sha256_url)
    if fb_asset:
        _validate_http_url(fb_asset)
    if fb_sha:
        _validate_http_url(fb_sha)

    try:
        expected_sha = _fetch_verified_sha256_text(sha256_url, timeout=timeout)
    except RuntimeError:
        raise
    except Exception:
        if not fb_sha or fb_sha == sha256_url:
            raise
        expected_sha = _fetch_verified_sha256_text(fb_sha, timeout=timeout)
        mark_mirror_source("hub_update", "Codeberg")

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    candidate_urls = [asset_url]
    if fb_asset and fb_asset not in candidate_urls:
        candidate_urls.append(fb_asset)

    last_exc: Exception | None = None
    for idx, dl_url in enumerate(candidate_urls):
        using_cb = idx > 0 or dl_url.startswith(CODEBERG_BASE_URL)
        part.unlink(missing_ok=True)
        req = urllib.request.Request(dl_url, headers={"User-Agent": USER_AGENT})
        hasher = hashlib.sha256()
        downloaded = 0
        try:
            with urlopen_tls(req, timeout=timeout) as resp, part.open("wb") as out:
                cl = resp.headers.get("Content-Length")
                total = int(cl) if cl and cl.isdigit() else 0
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb and total > 0:
                        pct = min(98, int(downloaded * 98 / total))
                        suffix = " [Codeberg]" if using_cb else ""
                        progress_cb(pct, f"Downloading {dest.name}{suffix} ({pct}%)...")
            got_sha = hasher.hexdigest()
            if got_sha != expected_sha:
                part.unlink(missing_ok=True)
                raise RuntimeError(
                    f"SHA-256 mismatch for {dest.name}: expected {expected_sha[:12]}..., got {got_sha[:12]}..."
                )
            os.replace(part, dest)
            if using_cb:
                mark_mirror_source("hub_update", "Codeberg")
            last_exc = None
            break
        except RuntimeError:
            part.unlink(missing_ok=True)
            raise
        except Exception as exc:
            part.unlink(missing_ok=True)
            last_exc = exc
            continue

    if last_exc is not None:
        raise last_exc

    if progress_cb:
        progress_cb(100, f"Verified {dest.name}")
    return dest


def apply_linux_appimage_update(downloaded_appimage: Path, target_appimage: Path) -> Path:
    """Stage *downloaded_appimage* beside *target_appimage*, chmod 0o755, and replace atomically."""
    if not downloaded_appimage.is_file():
        raise FileNotFoundError(f"Downloaded AppImage not found: {downloaded_appimage}")
    target_appimage.parent.mkdir(parents=True, exist_ok=True)
    staged = target_appimage.parent / f".{target_appimage.name}.staging.{os.getpid()}"
    try:
        shutil.copyfile(downloaded_appimage, staged)
        os.chmod(staged, 0o755)
        os.replace(staged, target_appimage)
    except Exception:
        staged.unlink(missing_ok=True)
        raise
    return target_appimage


def _validate_core_zip_member(info: zipfile.ZipInfo) -> tuple[str, ...]:
    raw_name = info.filename
    unix_mode = info.external_attr >> 16
    if stat.S_ISLNK(unix_mode):
        raise ValueError(f"Symlink entry is not allowed in core update: {raw_name!r}")
    if stat.S_IFMT(unix_mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise ValueError(f"Unsupported file mode in core update: {raw_name!r}")
    if not raw_name or "\x00" in raw_name or raw_name.startswith(("/", "\\")) or "\\" in raw_name:
        raise ValueError(f"Unsafe path in core update: {raw_name!r}")
    if len(raw_name) >= 2 and raw_name[1] == ":":
        raise ValueError(f"Drive-prefixed path is not allowed in core update: {raw_name!r}")

    trimmed = raw_name.rstrip("/")
    parts = tuple(trimmed.split("/")) if trimmed else ()
    if not parts or any(p in ("", ".", "..") or "\x00" in p or ":" in p for p in parts):
        raise ValueError(f"Invalid path segments in core update: {raw_name!r}")

    top = parts[0]
    if info.is_dir():
        if top not in _CORE_ALLOWED_DIRS:
            raise ValueError(f"Disallowed directory in core update: {raw_name!r}")
    elif len(parts) == 1:
        if top not in _CORE_ALLOWED_FILES:
            raise ValueError(f"Disallowed root file in core update: {raw_name!r}")
    else:
        if top not in _CORE_ALLOWED_DIRS:
            raise ValueError(f"Disallowed member path in core update: {raw_name!r}")

    return parts


def _replace_with_retry(
    src: Path, dst: Path, *, attempts: int = 6, delay: float = 0.05
) -> None:
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(delay * (attempt + 1))


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists() or path.is_symlink():
        path.unlink(missing_ok=True)


def _apply_transactional_swap(targets: list[tuple[Path, Path]]) -> None:
    backups: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    pid = os.getpid()

    try:
        for _, dst in targets:
            if dst.exists():
                backup = dst.parent / f".{dst.name}.old.{pid}"
                _remove_path(backup)
                _replace_with_retry(dst, backup)
                backups.append((dst, backup))

        for src, dst in targets:
            _replace_with_retry(src, dst)
            installed.append(dst)
    except Exception:
        for dst in reversed(installed):
            _remove_path(dst)
        for dst, backup in reversed(backups):
            if backup.exists() and not dst.exists():
                _replace_with_retry(backup, dst)
        raise

    for _, backup in backups:
        _remove_path(backup)


def _cleanup_stale_update_artifacts(project_dir: Path) -> None:
    """Remove leftover transactional backup/staging folders from interrupted or AV-locked updates."""
    if not project_dir.is_dir():
        return
    try:
        for entry in project_dir.iterdir():
            name = entry.name
            if name.startswith(".core-update-staging-") or (name.startswith(".") and ".old." in name):
                _remove_path(entry)
    except OSError:
        pass


def apply_windows_core_update(core_zip: Path, hub_install_root: Path) -> dict[str, Any]:
    """Validate and apply a Windows core-update ZIP without touching WSL rootfs/SDK/runtime/out."""
    if not core_zip.is_file():
        raise FileNotFoundError(f"Core update archive not found: {core_zip}")

    project_dir = hub_install_root / "project"
    if not project_dir.is_dir() and (hub_install_root / "hub").is_dir():
        project_dir = hub_install_root
    _cleanup_stale_update_artifacts(project_dir)

    with zipfile.ZipFile(core_zip, "r") as zf:
        validated: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
        has_manifest = False
        for info in zf.infolist():
            parts = _validate_core_zip_member(info)
            if parts == ("manifest.json",) and not info.is_dir():
                has_manifest = True
            validated.append((info, parts))

        if not has_manifest:
            raise ValueError("Core update archive is missing manifest.json")

        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Invalid manifest.json in core update: {exc}") from exc
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json must be a JSON object")

        min_abi = manifest.get("min_runtime_abi")
        if isinstance(min_abi, bool) or not isinstance(min_abi, int):
            raise ValueError(f"Invalid min_runtime_abi in manifest.json: {min_abi!r}")
        if min_abi > RUNTIME_ABI_VERSION:
            raise ValueError(
                f"Core update requires runtime ABI {min_abi}, current runtime ABI is {RUNTIME_ABI_VERSION}"
            )

        project_dir.mkdir(parents=True, exist_ok=True)
        stage = project_dir / f".core-update-staging-{os.getpid()}"
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)
        stage_resolved = stage.resolve()
        try:
            for info, parts in validated:
                target = stage.joinpath(*parts)
                if not target.resolve().is_relative_to(stage_resolved):
                    raise ValueError(f"Extracted path escaped staging dir: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

            targets: list[tuple[Path, Path]] = []
            for dir_name in sorted(_CORE_ALLOWED_DIRS):
                staged_dir = stage / dir_name
                if staged_dir.is_dir():
                    targets.append((staged_dir, project_dir / dir_name))

            for file_name in sorted(_CORE_ALLOWED_FILES):
                staged_file = stage / file_name
                if staged_file.is_file():
                    targets.append((staged_file, project_dir / file_name))

            _apply_transactional_swap(targets)
            if project_dir != hub_install_root:
                for doc_name in ("README.md", "LICENSE", "NOTICE"):
                    src_doc = project_dir / doc_name
                    if src_doc.is_file():
                        try:
                            shutil.copy2(src_doc, hub_install_root / doc_name)
                        except OSError:
                            pass
            _cleanup_stale_update_artifacts(project_dir)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    return manifest


def relaunch_hub(
    *,
    appimage_path: str | Path | None = None,
    hub_install_root: Path | None = None,
    platform: str | None = None,
    spawn_fn: Callable[..., Any] | None = None,
    exit_fn: Callable[[int], Any] | None = None,
    args: Sequence[str] | None = None,
) -> None:
    """Spawn the updated Hub executable with a clean child environment and exit."""
    plat = (platform or sys.platform).lower()
    child_env = os.environ.copy()
    extra_args = list(args or ())

    if plat.startswith("linux"):
        raw = (
            str(appimage_path)
            if appimage_path is not None
            else os.environ.get("APPIMAGE", "").strip()
        )
        exe = Path(raw) if raw else None
        if exe is None or not exe.is_file():
            raise FileNotFoundError(f"Cannot relaunch Linux AppImage: {raw!r} not found")
        for var in _APPIMAGE_STALE_ENV_VARS:
            child_env.pop(var, None)
        cmd = [str(exe), *extra_args]
    elif plat.startswith("win"):
        root = Path(hub_install_root) if hub_install_root is not None else hub_root()
        exe = root / f"{APP_NAME}.exe"
        if not exe.is_file() and root.name.lower() == "project":
            parent_exe = root.parent / f"{APP_NAME}.exe"
            if parent_exe.is_file():
                exe = parent_exe
        if not exe.is_file():
            raise FileNotFoundError(f"Cannot relaunch Windows Hub: {exe} not found")
        child_env.pop("PS5_RECOMP_HUB_ROOT", None)
        cmd = [str(exe), *extra_args]
    else:
        raise RuntimeError(f"Unsupported platform for self-relaunch: {plat}")

    spawner = spawn_fn or (lambda c, env: subprocess.Popen(c, env=env))
    exiter = exit_fn or sys.exit
    spawner(cmd, env=child_env)
    exiter(0)
