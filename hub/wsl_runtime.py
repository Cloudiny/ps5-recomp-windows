# ps5-recomp-windows — Shared private WSL2 distro, ps5-kit-v1 & AppImage extractor.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Provision PS5RecompHub-v2 once, unpack shared ps5-kit-v1 once, and extract any Linux AppImage."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from hub import (
    APP_NAME,
    DISTRO,
    MARKER,
    MARKER_PATH,
    ROOTFS_NAME,
    SDK_ARCHIVE,
    SDK_DIGEST,
    SDK_SHARED_FALLBACK_URL,
    SDK_SHARED_URL,
    SHARED_SDK_LINUX_DIR,
    WSL_USER,
    __version__,
    config_home,
    data_home,
    hub_root,
    mark_mirror_source,
    urlopen_tls,
)

USER_AGENT = f"{APP_NAME}/{__version__} (+https://github.com/Cloudiny/ps5-recomp-windows)"
ProgressCb = Callable[[int, str], None]

_WSL_UNC_RE = re.compile(r"^[\\/]{2}(wsl\$|wsl\.localhost)[\\/]([^\\/]+)", re.IGNORECASE)

# Files/folders mirrored from WSL2 ext4 extracted AppImage to the Windows GUI mirror.
_WIN_GUI_COPY_DIRS = ("builder", "scripts", "ps5", "docs")
_WIN_GUI_COPY_FILES = (
    "port_config.json",
    "LICENSE",
    "NOTICE",
    "CREDITS.md",
    "README.md",
)
_EXTRACT_SCHEMA_VERSION = 2


@dataclass(frozen=True)
class ExtractedAppImage:
    """Paths for an extracted Linux .AppImage ready to launch via PS5RecompHub."""

    cache_id: str
    appimage_sha256: str
    slug: str
    linux_project_root: str
    windows_project_root: Path
    port_config: dict[str, Any]


@dataclass(frozen=True)
class RuntimeStatus:
    """Live Windows/WSL2 readiness summary for the Hub status pill."""

    is_windows: bool
    wsl_installed: bool
    distro_ready: bool
    sdk_ready: bool
    rootfs_bundled: bool
    sdk_bundled: bool
    detail: str


def decode_wsl(raw: bytes) -> str:
    """WSL diagnostics can be UTF-16LE; Linux worker output is UTF-8."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").replace("\x00", "").lstrip("\ufeff").strip()
    if raw and raw.count(b"\x00") > len(raw) / 5:
        odd = raw[1::2].count(0)
        even = raw[::2].count(0)
        return (
            raw.decode("utf-16-le" if odd >= even else "utf-16-be", errors="replace")
            .replace("\x00", "")
            .lstrip("\ufeff")
            .strip()
        )
    return raw.decode("utf-8", errors="replace").lstrip("\ufeff").strip()


def file_sha256(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def resolve_bundled_rootfs(base_root: Path | None = None) -> tuple[Path, Path]:
    root = base_root or hub_root()
    for candidate in (root, root / "project", root / "wsl", root / "project" / "wsl", root.parent, root.parent / "wsl"):
        img = candidate / ROOTFS_NAME
        chk = candidate / f"{ROOTFS_NAME}.sha256"
        if img.is_file() and chk.is_file():
            return img, chk
    return root / "project" / ROOTFS_NAME, root / "project" / f"{ROOTFS_NAME}.sha256"


def resolve_bundled_sdk(base_root: Path | None = None) -> tuple[Path, Path]:
    root = base_root or hub_root()
    for candidate in (root, root / "project", root / "wsl", root / "sdk", root.parent, root.parent / "wsl"):
        arc = candidate / SDK_ARCHIVE
        chk = candidate / f"{SDK_ARCHIVE}.sha256"
        if arc.is_file():
            return arc, chk
    return root / "project" / SDK_ARCHIVE, root / "project" / f"{SDK_ARCHIVE}.sha256"


def _wsl(*args: Any, timeout: int = 120, timeout_msg: str | None = None) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["wsl.exe", *map(str, args)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "WSL2 is not installed. Run `wsl --install --no-distribution` in an elevated PowerShell, "
            f"reboot Windows if prompted, and reopen {APP_NAME}."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            timeout_msg
            or (
                "WSL2 did not respond in time. Verify Windows virtualization is enabled; "
                "no personal WSL distributions were modified."
            )
        ) from exc


def _checked(*args: Any, timeout: int = 120, timeout_msg: str | None = None) -> str:
    proc = _wsl(*args, timeout=timeout, timeout_msg=timeout_msg)
    if proc.returncode:
        out = decode_wsl(proc.stdout)
        err = decode_wsl(proc.stderr)
        detail = "\n".join(part for part in (out, err) if part)
        raise RuntimeError(f"WSL2 command failed (rc={proc.returncode}): {detail}")
    return decode_wsl(proc.stdout)


def _prefs_file() -> Path:
    return config_home() / "prefs.json"


def get_configured_wsl_storage_dir() -> Path | None:
    """Return the user-configured WSL2 engine storage root saved in prefs.json, if any."""
    p = _prefs_file()
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        val = str(raw.get("wsl_storage_dir") or "").strip() if isinstance(raw, dict) else ""
        return Path(val) if val else None
    except Exception:
        return None


def set_configured_wsl_storage_dir(path: Path | str | None) -> Path | None:
    """Persist or clear the user-configured WSL2 engine storage root in prefs.json."""
    target: Path | None = None
    if path is not None and str(path).strip():
        target = Path(str(path).strip())
        target.mkdir(parents=True, exist_ok=True)
    p = _prefs_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    if target is None:
        data.pop("wsl_storage_dir", None)
    else:
        data["wsl_storage_dir"] = str(target)
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return target


def wsl_storage_dir() -> Path:
    env_home = os.environ.get("PS5_RECOMP_HUB_WSL_HOME", "").strip()
    if env_home:
        return Path(env_home)
    configured = get_configured_wsl_storage_dir()
    if configured is not None:
        return configured
    return data_home() / "wsl"


@contextmanager
def _setup_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    lock_file = root / "setup.lock"
    if sys.platform == "win32":
        import msvcrt

        with lock_file.open("a+b") as f:
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError(
                    f"Another {APP_NAME} instance is initializing WSL2. Wait for it to finish."
                ) from exc
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        with lock_file.open("a+b") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def list_wsl_distros() -> set[str]:
    proc = _wsl("--list", "--quiet", timeout=30)
    if proc.returncode != 0:
        return set()
    return {
        line.strip().lstrip("\ufeff").casefold()
        for line in decode_wsl(proc.stdout).splitlines()
        if line.strip()
    }


def linux_ps5_kit_dir() -> Path:
    """Resolve the active Linux ps5-kit directory (PS5_SDK_SRC or ~/ps5-kit)."""
    env_sdk = os.environ.get("PS5_SDK_SRC", "").strip()
    if env_sdk and (Path(env_sdk) / "tools" / "bin" / "clang").is_file():
        return Path(env_sdk)
    for cand in (Path.home() / "ps5-kit", Path.home() / "ps5-sdk"):
        if (cand / "tools" / "bin" / "clang").is_file():
            return cand
    return Path.home() / "ps5-kit"


def ensure_linux_ps5_kit(progress: ProgressCb | None = None) -> Path:
    """Download, SHA-256-verify, and extract shared ps5-kit-v1 into ~/ps5-kit on Linux."""
    existing = linux_ps5_kit_dir()
    if (existing / "tools" / "bin" / "clang").is_file():
        if progress:
            progress(100, f"[SDK] Linux ps5-kit ready ({existing})")
        return existing

    import urllib.request

    target = Path.home() / "ps5-kit"
    cache_dir = data_home() / "sdk"
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / SDK_ARCHIVE

    if not (archive.is_file() and file_sha256(archive) == SDK_DIGEST):
        tmp = archive.with_suffix(archive.suffix + ".part")
        sdk_urls = [SDK_SHARED_URL]
        if SDK_SHARED_FALLBACK_URL and SDK_SHARED_FALLBACK_URL not in sdk_urls:
            sdk_urls.append(SDK_SHARED_FALLBACK_URL)
        last_exc: Exception | None = None
        for idx, sdk_url in enumerate(sdk_urls):
            using_cb = idx > 0
            tmp.unlink(missing_ok=True)
            if progress:
                if using_cb:
                    progress(5, f"[SDK] GitHub unreachable — downloading {SDK_ARCHIVE} from Codeberg fallback...")
                else:
                    progress(5, f"[SDK] Downloading {SDK_ARCHIVE} from Cloudiny/ps5-kit...")
            try:
                req = urllib.request.Request(
                    sdk_url,
                    headers={"User-Agent": USER_AGENT},
                )
                downloaded = 0
                with urlopen_tls(req, timeout=120) as resp, tmp.open("wb") as out:
                    cl = resp.headers.get("Content-Length")
                    total = int(cl) if cl and cl.isdigit() else 0
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if progress and total > 0:
                            pct = min(78, 5 + int(downloaded * 73 / total))
                            suffix = " [Codeberg]" if using_cb else ""
                            progress(
                                pct,
                                f"[SDK] Downloading ps5-kit-v1{suffix} ({downloaded / (1024**2):.1f}/{total / (1024**2):.1f} MB)...",
                            )
                mark_mirror_source("sdk", "Codeberg" if using_cb else None)
                last_exc = None
                break
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        if progress:
            progress(80, "[SDK] Verifying ps5-kit-v1 SHA-256...")
        got = file_sha256(tmp)
        if got != SDK_DIGEST:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"ps5-kit-v1 SHA-256 mismatch: expected {SDK_DIGEST[:12]}..., got {got[:12]}...")
        tmp.replace(archive)

    if progress:
        progress(86, f"[SDK] Extracting ps5-kit-v1 -> {target}...")
    stage = target.parent / f".{target.name}.staging"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    subprocess.run(["tar", "--zstd", "-xf", str(archive), "-C", str(stage)], check=True)
    src = stage / "ps5-kit" if (stage / "ps5-kit" / "tools" / "bin" / "clang").is_file() else stage
    if not (src / "tools" / "bin" / "clang").is_file():
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError("Extracted ps5-kit archive is missing tools/bin/clang")
    if target.exists():
        shutil.rmtree(target)
    src.rename(target)
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    if progress:
        progress(100, f"[SDK] Installed ps5-kit-v1 -> {target}")
    return target


def probe_runtime_status(base_root: Path | None = None) -> RuntimeStatus:
    """Fast non-destructive probe used by the Hub UI header badge."""
    rootfs_img, rootfs_chk = resolve_bundled_rootfs(base_root)
    sdk_arc, _ = resolve_bundled_sdk(base_root)
    rootfs_bundled = rootfs_img.is_file() and rootfs_chk.is_file()
    sdk_bundled = sdk_arc.is_file()

    if sys.platform != "win32":
        kit_dir = linux_ps5_kit_dir()
        sdk_ok = (kit_dir / "tools" / "bin" / "clang").is_file()
        return RuntimeStatus(
            is_windows=False,
            wsl_installed=False,
            distro_ready=True,
            sdk_ready=sdk_ok,
            rootfs_bundled=rootfs_bundled,
            sdk_bundled=sdk_bundled,
            detail=(
                f"Native Linux + ps5-kit ready ({kit_dir})"
                if sdk_ok
                else "Native Linux · Click to download shared ps5-kit-v1 (~263 MB) into ~/ps5-kit"
            ),
        )

    try:
        names = list_wsl_distros()
    except RuntimeError as exc:
        return RuntimeStatus(
            is_windows=True,
            wsl_installed=False,
            distro_ready=False,
            sdk_ready=False,
            rootfs_bundled=rootfs_bundled,
            sdk_bundled=sdk_bundled,
            detail=str(exc),
        )

    if DISTRO.casefold() not in names:
        detail = (
            "WSL2 ready · First launch will import offline runtime"
            if rootfs_bundled
            else "Missing bundled wsl-rootfs.tar"
        )
        return RuntimeStatus(
            is_windows=True,
            wsl_installed=True,
            distro_ready=False,
            sdk_ready=False,
            rootfs_bundled=rootfs_bundled,
            sdk_bundled=sdk_bundled,
            detail=detail,
        )

    marker_proc = _wsl("-d", DISTRO, "-u", WSL_USER, "--cd", "/", "--exec", "/bin/cat", MARKER_PATH, timeout=30)
    distro_ready = marker_proc.returncode == 0 and decode_wsl(marker_proc.stdout).strip() == MARKER

    sdk_proc = _wsl(
        "-d",
        DISTRO,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/bin/sh",
        "-c",
        f"test -x {SHARED_SDK_LINUX_DIR}/tools/bin/clang && echo ok",
        timeout=30,
    )
    sdk_ready = sdk_proc.returncode == 0 and "ok" in decode_wsl(sdk_proc.stdout)

    if distro_ready and sdk_ready:
        detail = f"{DISTRO} + ps5-kit-v1 ready"
    elif distro_ready:
        detail = f"{DISTRO} ready · ps5-kit will unpack on first launch"
    else:
        detail = f"Existing {DISTRO} marker mismatch"

    return RuntimeStatus(
        is_windows=True,
        wsl_installed=True,
        distro_ready=distro_ready,
        sdk_ready=sdk_ready,
        rootfs_bundled=rootfs_bundled,
        sdk_bundled=sdk_bundled,
        detail=detail,
    )


def ensure_universal_distro(progress: ProgressCb | None = None, base_root: Path | None = None) -> str:
    """Import or verify the single shared PS5RecompHub-v2 WSL2 distro."""
    root = wsl_storage_dir()
    with _setup_lock(root):
        names = list_wsl_distros()
        if DISTRO.casefold() not in names:
            image, checksum = resolve_bundled_rootfs(base_root)
            if not image.is_file() or not checksum.is_file():
                raise RuntimeError(
                    "The offline WSL2 filesystem (wsl-rootfs.tar) is missing. "
                    "Extract the complete PS5RecompHub release ZIP."
                )
            expected = checksum.read_text(encoding="ascii").split()[0].lower()
            if progress:
                progress(5, "[WSL2] Verifying bundled offline Linux runtime (SHA-256)...")
            if file_sha256(image) != expected:
                raise RuntimeError(
                    "Bundled wsl-rootfs.tar SHA-256 mismatch. Re-extract a clean PS5RecompHub ZIP."
                )
            dest = root / DISTRO
            if dest.exists() and any(dest.iterdir()):
                raise RuntimeError(
                    f"WSL2 install directory is not empty: {dest}. "
                    "Inspect or remove it before retrying; no files were deleted automatically."
                )
            dest.mkdir(parents=True, exist_ok=True)
            if progress:
                progress(12, f"[WSL2] Importing shared {DISTRO} runtime (one-time setup)...")
            _checked("--import", DISTRO, dest, image, "--version", "2", timeout=1800)

        marker = _checked("-d", DISTRO, "-u", WSL_USER, "--cd", "/", "--exec", "/bin/cat", MARKER_PATH)
        if marker != MARKER:
            raise RuntimeError(
                f"Existing WSL distro {DISTRO} does not match {APP_NAME}'s marker ({MARKER}). "
                "It was left untouched."
            )
        if progress:
            progress(20, f"[WSL2] {DISTRO} ready.")
    return DISTRO


def ensure_shared_sdk(progress: ProgressCb | None = None, base_root: Path | None = None) -> str:
    """Ensure ps5-kit-v1 is unpacked once inside PS5RecompHub-v2 at /home/ps5builder/.cache/ps5-kit-v1."""
    distro = ensure_universal_distro(progress, base_root=base_root)
    check_script = (
        f"test -x {SHARED_SDK_LINUX_DIR}/tools/bin/clang "
        f"&& test -d {SHARED_SDK_LINUX_DIR}/kit "
        f"&& test -f {SHARED_SDK_LINUX_DIR}/.ps5-kit-digest "
        f"&& cat {SHARED_SDK_LINUX_DIR}/.ps5-kit-digest"
    )
    probe = _wsl("-d", distro, "-u", WSL_USER, "--cd", "/", "--exec", "/bin/sh", "-c", check_script, timeout=30)
    if probe.returncode == 0 and decode_wsl(probe.stdout).strip() == SDK_DIGEST:
        if progress:
            progress(28, "[SDK] Shared ps5-kit-v1 ready.")
        return SHARED_SDK_LINUX_DIR

    sdk_archive, _ = resolve_bundled_sdk(base_root)
    if not sdk_archive.is_file():
        raise RuntimeError(
            f"Bundled {SDK_ARCHIVE} is missing. Extract the complete PS5RecompHub release ZIP."
        )
    if progress:
        progress(22, "[SDK] Verifying bundled ps5-kit-v1.tar.zst (SHA-256)...")
    if file_sha256(sdk_archive) != SDK_DIGEST:
        raise RuntimeError(
            f"Bundled {SDK_ARCHIVE} SHA-256 mismatch. Re-extract a clean PS5RecompHub ZIP."
        )

    if progress:
        progress(25, "[SDK] Extracting shared ps5-kit-v1 inside WSL2 (one-time setup)...")
    linux_arc = _checked(
        "-d",
        distro,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/usr/bin/wslpath",
        "-u",
        str(sdk_archive.resolve()),
    )
    unpack_py = (
        "import os, shutil, subprocess, sys\n"
        "from pathlib import Path\n"
        "arc, target, digest = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]\n"
        "target.parent.mkdir(parents=True, exist_ok=True)\n"
        "stage = target.parent / (target.name + '.staging')\n"
        "if stage.exists(): shutil.rmtree(stage)\n"
        "stage.mkdir(parents=True)\n"
        "subprocess.run(['tar', '--use-compress-program=zstd', '-xf', str(arc), '-C', str(stage)], check=True)\n"
        "# Normalize if tar extracted a top-level ps5-kit/ directory\n"
        "if (stage / 'ps5-kit' / 'tools' / 'bin' / 'clang').is_file():\n"
        "    src = stage / 'ps5-kit'\n"
        "else:\n"
        "    src = stage\n"
        "if not (src / 'tools' / 'bin' / 'clang').is_file():\n"
        "    raise RuntimeError('Extracted ps5-kit missing tools/bin/clang')\n"
        "(src / '.ps5-kit-digest').write_text(digest + '\\n', encoding='ascii')\n"
        "if target.exists(): shutil.rmtree(target)\n"
        "src.rename(target)\n"
        "if stage.exists(): shutil.rmtree(stage)\n"
        "print(str(target))\n"
    )
    _checked(
        "-d",
        distro,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/usr/bin/python3",
        "-c",
        unpack_py,
        linux_arc,
        SHARED_SDK_LINUX_DIR,
        SDK_DIGEST,
        timeout=600,
    )
    if progress:
        progress(30, "[SDK] Shared ps5-kit-v1 extracted and verified.")
    return SHARED_SDK_LINUX_DIR


# ── Build engine (WSL disk) relocation ─────────────────────────────────────────
_LXSS_KEY = r"Software\Microsoft\Windows\CurrentVersion\Lxss"
_MOVE_FREE_MARGIN = 10 * 1024**3
_MOVE_UNSUPPORTED_RE = re.compile(
    r"invalid command line|unknown option|unrecognized option|not recognized|usage:",
    re.IGNORECASE,
)
_DRIVE_TYPES = {0: "Unknown", 1: "Unavailable", 2: "Removable", 3: "Fixed", 4: "Network", 5: "CD-ROM", 6: "RAM disk"}


def _is_windows() -> bool:
    return sys.platform == "win32"


def _lxss_distro_subkey(distro: str) -> str | None:
    import winreg  # type: ignore[import-not-found]

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _LXSS_KEY) as root:
        idx = 0
        while True:
            try:
                name = winreg.EnumKey(root, idx)
            except OSError:
                return None
            idx += 1
            try:
                with winreg.OpenKey(root, name) as key:
                    dist_name, _ = winreg.QueryValueEx(key, "DistributionName")
            except OSError:
                continue
            if str(dist_name).casefold() == distro.casefold():
                return f"{_LXSS_KEY}\\{name}"


def _read_lxss_base_path(distro: str = DISTRO) -> Path | None:
    """BasePath of *distro* from HKCU\\...\\Lxss (Windows only)."""
    import winreg  # type: ignore[import-not-found]

    try:
        sub = _lxss_distro_subkey(distro)
        if sub is None:
            return None
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as key:
            base, _ = winreg.QueryValueEx(key, "BasePath")
    except OSError:
        return None
    raw = str(base)
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(raw)


def _set_default_uid(uid: int, distro: str = DISTRO) -> None:
    """Restore the distro's default login user (``DefaultUid``) after an import."""
    import winreg  # type: ignore[import-not-found]

    sub = _lxss_distro_subkey(distro)
    if sub is None:
        raise RuntimeError(f"{distro} is not registered in WSL.")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "DefaultUid", 0, winreg.REG_DWORD, int(uid))


def wsl_distro_location(distro: str = DISTRO) -> Path | None:
    """Folder holding the build engine's ext4.vhdx, or None (not Windows / not installed)."""
    if not _is_windows():
        return None
    return _read_lxss_base_path(distro)


def wsl_disk_usage(distro: str = DISTRO) -> int | None:
    """Size in bytes of the build engine's ext4.vhdx, or None when unknown."""
    loc = wsl_distro_location(distro)
    if loc is None:
        return None
    vhdx = loc / "ext4.vhdx"
    try:
        return vhdx.stat().st_size
    except OSError:
        return None


def _existing_ancestor(path: Path) -> Path:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def describe_drive(path: Path) -> dict[str, Any]:
    """Free/total space and drive type (Fixed, Removable, Network...) for *path*'s volume."""
    anchor = _existing_ancestor(Path(path))
    usage = shutil.disk_usage(anchor)
    kind = "Local"
    if _is_windows():
        try:
            import ctypes

            root = Path(anchor).anchor or str(anchor)
            kind = _DRIVE_TYPES.get(int(ctypes.windll.kernel32.GetDriveTypeW(root)), "Unknown")  # type: ignore[attr-defined]
        except (OSError, AttributeError, ValueError):
            kind = "Unknown"
    return {"root": Path(anchor).anchor or str(anchor), "free": int(usage[2]), "total": int(usage[0]), "type": kind}


def list_candidate_drives() -> list[dict[str, Any]]:
    """Writable local drives that could hold the build engine (Windows only)."""
    if not _is_windows():
        return []
    roots = [f"{chr(c)}:\\" for c in range(ord("C"), ord("Z") + 1) if os.path.exists(f"{chr(c)}:\\")]
    out: list[dict[str, Any]] = []
    for root in roots:
        try:
            info = describe_drive(Path(root))
        except OSError:
            continue
        if info["type"] in ("Fixed", "Removable"):
            out.append(info)
    return out


def _verify_engine(distro: str) -> bool:
    proc = _wsl("-d", distro, "-u", WSL_USER, "--cd", "/", "--exec", "/bin/cat", MARKER_PATH, timeout=180)
    return proc.returncode == 0 and decode_wsl(proc.stdout).strip() == MARKER


def _sample_drive_write_bps(drive_letter: str) -> int:
    """Return current disk write bytes/sec for *drive_letter* (e.g. ``'G:'``) via locale-neutral CIM."""
    if not _is_windows() or not drive_letter:
        return 0
    drive = drive_letter.rstrip("\\/")
    if len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
        return 0
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"(Get-CimInstance -ClassName Win32_PerfFormattedData_PerfDisk_LogicalDisk -Filter \"Name='{drive}'\").DiskWriteBytesPersec",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            val = proc.stdout.strip().splitlines()[-1].strip() if proc.stdout.strip() else ""
            if val.isdigit():
                return int(val)
    except Exception:
        pass
    return 0


def _run_wsl_move_with_progress(
    distro: str,
    target: Path,
    vhdx_size: int,
    report: Callable[[int, str], None],
    slow_msg: str,
    *,
    poll_interval: float = 2.0,
    sample_write_bps: Callable[[str], int] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run ``wsl --manage <distro> --move <target>`` while emitting live progress updates (10% -> 89%)."""
    import threading

    stop_evt = threading.Event()
    sampler = sample_write_bps or _sample_drive_write_bps
    drive = target.drive or (str(target)[:2] if len(str(target)) >= 2 and str(target)[1] == ":" else "")
    t0 = time.monotonic()

    def _poll() -> None:
        written = 0.0
        last_t = t0
        while not stop_evt.wait(poll_interval):
            now = time.monotonic()
            dt = max(0.1, now - last_t)
            last_t = now
            elapsed = int(now - t0)
            em, es = divmod(elapsed, 60)
            elapsed_str = f"{em}m {es:02d}s" if em else f"{es}s"
            bps = sampler(drive) if drive else 0
            if bps > 0 and vhdx_size > 0:
                written = min(float(vhdx_size), written + bps * dt)
                frac = min(0.99, written / float(vhdx_size))
                pct = 10 + int(frac * 79)
                mb_s = bps / (1024**2)
                report(
                    pct,
                    f"Moving the build engine to {target}... "
                    f"{written / 1024**3:.1f} / {vhdx_size / 1024**3:.1f} GB ({mb_s:.0f} MB/s · {elapsed_str})",
                )
            else:
                pct = 10 + int(min(79, (written / float(vhdx_size)) * 79)) if (vhdx_size > 0 and written > 0) else 10
                report(pct, f"Moving the build engine to {target}... ({elapsed_str})")

    thr = threading.Thread(target=_poll, name="wsl-move-progress", daemon=True)
    thr.start()
    try:
        return _wsl("--manage", distro, "--move", target, timeout=4 * 3600, timeout_msg=slow_msg)
    finally:
        stop_evt.set()
        thr.join(timeout=3.0)


def move_wsl_distro(
    target_dir: Path | str,
    progress_cb: ProgressCb | None = None,
    *,
    build_running: bool = False,
    distro: str = DISTRO,
) -> Path:
    """Relocate the build engine's WSL disk to *target_dir* (e.g. an external SSD).

    Tries ``wsl --manage <distro> --move``; on WSL builds without it, falls back to
    export -> unregister -> import (the export archive is kept until the new location
    is verified, and is re-imported at the old location if anything fails). The fallback
    needs room for the archive too (about 2x the disk size + 10 GiB).

    Limitation: "--move is unsupported" is detected from WSL's English messages; on a
    localized WSL an unsupported option is reported as a normal move failure (nothing is
    unregistered).
    """
    if not _is_windows():
        raise NotImplementedError("Moving the build engine is only available on Windows.")
    if build_running:
        raise RuntimeError("Wait for the current build to finish before moving the build engine.")

    def report(pct: int, msg: str) -> None:
        if progress_cb is not None:
            progress_cb(pct, msg)

    current = wsl_distro_location(distro)
    if current is None:
        raise RuntimeError(f"The build engine ({distro}) is not installed yet.")
    target = Path(target_dir)
    cur_norm = os.path.normcase(os.path.abspath(current))
    tgt_norm = os.path.normcase(os.path.abspath(target))
    if tgt_norm == cur_norm or tgt_norm.startswith(cur_norm + os.sep):
        raise RuntimeError("Choose a folder outside the current build engine location.")
    if (target / "ext4.vhdx").exists():
        raise RuntimeError(f"{target} already contains a WSL disk (ext4.vhdx). Choose an empty folder.")

    vhdx_size = wsl_disk_usage(distro) or 0
    free = int(shutil.disk_usage(_existing_ancestor(target))[2])
    needed = vhdx_size + _MOVE_FREE_MARGIN
    if free < needed:
        raise RuntimeError(
            f"Not enough free space on {target.anchor or target}: {needed / 1024**3:.1f} GiB needed "
            f"(engine disk + 10 GiB), {free / 1024**3:.1f} GiB free space available."
        )

    report(5, f"Stopping the build engine ({distro})...")
    _wsl("--terminate", distro, timeout=120)

    slow_msg = (
        "Moving the build engine took longer than 4 hours and was stopped waiting. "
        "Check the target drive, then reopen Build Engine Location."
    )
    report(10, f"Moving the build engine to {target}...")
    _wsl("--terminate", distro, timeout=120)  # again, right before the move (a probe may have woken it)
    moved = _run_wsl_move_with_progress(distro, target, vhdx_size, report, slow_msg)
    detail = "\n".join(p for p in (decode_wsl(moved.stdout), decode_wsl(moved.stderr)) if p)
    if moved.returncode != 0 and (
        "ERROR_SHARING_VIOLATION" in detail or "being used by another process" in detail.lower()
    ):
        # Hyper-V / wslservice can keep ext4.vhdx open briefly after --terminate; shut down
        # the WSL2 lightweight VM and retry the move once the handle is released.
        for attempt in range(2):
            report(10, f"Waiting for WSL2 to release ext4.vhdx (retry {attempt + 1}/2)...")
            _wsl("--terminate", distro, timeout=120)
            if attempt == 1:
                _wsl("--shutdown", timeout=120)
            time.sleep(3.0)
            moved = _run_wsl_move_with_progress(distro, target, vhdx_size, report, slow_msg)
            if moved.returncode == 0:
                break
            detail = "\n".join(p for p in (decode_wsl(moved.stdout), decode_wsl(moved.stderr)) if p)
    if moved.returncode == 0:
        report(90, "Verifying the build engine at its new location...")
        if not _verify_engine(distro):
            raise RuntimeError("The build engine was moved but did not start correctly. Run Build again to repair it.")
        try:
            set_configured_wsl_storage_dir(target.parent)
        except Exception:
            pass
        report(100, f"Build engine moved to {target}.")
        return target

    if not _MOVE_UNSUPPORTED_RE.search(detail):
        raise RuntimeError(f"Moving the build engine failed (rc={moved.returncode}): {detail}")

    # Fallback for WSL versions without `--manage --move`: the export archive and the new disk
    # coexist on the target drive, so require room for both.
    fallback_needed = 2 * vhdx_size + _MOVE_FREE_MARGIN
    free = int(shutil.disk_usage(_existing_ancestor(target))[2])
    if free < fallback_needed:
        raise RuntimeError(
            f"This WSL version cannot move disks directly and needs {fallback_needed / 1024**3:.1f} GiB "
            f"(2x engine disk + 10 GiB) on {target.anchor or target}; only {free / 1024**3:.1f} GiB free "
            "space available. Nothing was changed. Update WSL (wsl --update) or free up space."
        )
    target.mkdir(parents=True, exist_ok=True)
    archive = target / f"{distro}-export.tar"
    report(15, "This WSL version cannot move disks directly; exporting the build engine (this can take a while)...")
    try:
        _checked("--export", distro, archive, timeout=4 * 3600, timeout_msg=slow_msg)
        if not archive.is_file() or archive.stat().st_size == 0:
            raise RuntimeError("the export archive is empty")
    except Exception as exc:
        try:
            archive.unlink()
        except OSError:
            pass
        raise RuntimeError(f"Exporting the build engine failed ({exc}); nothing was changed.") from exc

    report(55, "Unregistering the build engine at the old location...")
    _checked("--unregister", distro, timeout=600)
    report(65, f"Importing the build engine at {target}...")
    try:
        _checked("--import", distro, target, archive, "--version", "2", timeout=4 * 3600, timeout_msg=slow_msg)
        uid = int(_checked("-d", distro, "-u", "root", "--exec", "id", "-u", WSL_USER).strip())
        _set_default_uid(uid, distro)
        if not _verify_engine(distro):
            raise RuntimeError("the imported build engine failed verification")
    except Exception as exc:
        report(70, "Import failed; restoring the build engine at its previous location...")
        restored = False
        try:
            _wsl("--unregister", distro, timeout=600)
            _checked("--import", distro, current, archive, "--version", "2", timeout=4 * 3600, timeout_msg=slow_msg)
            uid = int(_checked("-d", distro, "-u", "root", "--exec", "id", "-u", WSL_USER).strip())
            _set_default_uid(uid, distro)
            restored = _verify_engine(distro)
        except Exception:
            restored = False
        where = "restored at its previous location" if restored else f"backed up in {archive}"
        raise RuntimeError(f"Moving the build engine failed ({exc}). The engine was {where}.") from exc

    report(95, "Removing the temporary export...")
    try:
        archive.unlink()
    except OSError:
        pass
    report(100, f"Build engine moved to {target}.")
    return target


def ensure_wsl_7zip(distro: str = DISTRO, progress: ProgressCb | None = None) -> bool:
    """Ensure `7z` (`p7zip-full`) is available inside PS5RecompHub-v2 (best-effort, offline-safe)."""
    probe = _wsl(
        "-d",
        distro,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/bin/sh",
        "-c",
        "command -v 7z >/dev/null 2>&1 || command -v 7za >/dev/null 2>&1 || command -v 7zz >/dev/null 2>&1",
        timeout=20,
    )
    if probe.returncode == 0:
        return True

    if progress:
        progress(32, "[WSL2] Installing p7zip-full for .7z mod & dump support...")
    try:
        install = _wsl(
            "-d",
            distro,
            "-u",
            "root",
            "--cd",
            "/",
            "--exec",
            "/bin/sh",
            "-c",
            "DEBIAN_FRONTEND=noninteractive apt-get update -qq && "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends p7zip-full",
            timeout=180,
        )
        if install.returncode == 0:
            if progress:
                progress(34, "[WSL2] p7zip-full installed.")
            return True
    except RuntimeError:
        pass
    if progress:
        progress(34, "[WSL2] Optional p7zip-full skipped (offline or apt unavailable).")
    return False


def ensure_wsl_build_headers(distro: str = DISTRO, progress: ProgressCb | None = None) -> bool:
    """Ensure C/C++ dev headers required by PS5 port builders exist in PS5RecompHub-v2.

    Covers libopus-dev (/usr/include/opus), glslang-dev (/usr/include/glslang),
    libshaderc-dev (/usr/include/shaderc/shaderc.h), and libvulkan-memory-allocator-dev
    (with /usr/include/vma/vk_mem_alloc.h symlink matching Arch/Linux layout).
    """
    check_cmd = (
        "[ -d /usr/include/opus ] && [ -d /usr/include/glslang ] && "
        "[ -f /usr/include/shaderc/shaderc.h ] && [ -f /usr/include/vma/vk_mem_alloc.h ]"
    )
    probe = _wsl("-d", distro, "-u", WSL_USER, "--cd", "/", "--exec", "/bin/sh", "-c", check_cmd, timeout=20)
    if probe.returncode == 0:
        return True

    if progress:
        progress(35, "[WSL2] Installing required C/C++ build headers (opus, vma, glslang, shaderc)...")
    install_cmd = (
        "DEBIAN_FRONTEND=noninteractive apt-get update -qq && "
        "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "
        "libopus-dev glslang-dev libshaderc-dev libvulkan-memory-allocator-dev && "
        "if [ -f /usr/include/vk_mem_alloc.h ] && [ ! -e /usr/include/vma/vk_mem_alloc.h ]; then "
        "mkdir -p /usr/include/vma && ln -sf /usr/include/vk_mem_alloc.h /usr/include/vma/vk_mem_alloc.h; fi"
    )
    try:
        install = _wsl("-d", distro, "-u", "root", "--cd", "/", "--exec", "/bin/sh", "-c", install_cmd, timeout=240)
        if install.returncode == 0:
            if progress:
                progress(38, "[WSL2] Build headers ready.")
            return True
    except RuntimeError:
        pass
    if progress:
        progress(38, "[WSL2] Optional build headers skipped (offline or apt unavailable).")
    return False


def ensure_wsl_python_deps(distro: str = DISTRO, progress: ProgressCb | None = None) -> bool:
    """Ensure Python lifting packages (``unicorn``, ``capstone``) exist inside PS5RecompHub-v2.

    Ubuntu 24.04 ships ``python3-capstone`` via apt, but ``unicorn`` (needed by ports such as
    Echoes of Wisdom and Hyrule Warriors: Age of Imprisonment) is only distributed via PyPI.
    Installs ONLY missing packages so apt-managed ``python3-capstone`` is never clobbered.
    """
    probe = _wsl(
        "-d",
        distro,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/usr/bin/python3",
        "-c",
        "import unicorn, capstone",
        timeout=20,
    )
    if probe.returncode == 0:
        return True

    if progress:
        progress(39, "[WSL2] Installing required Python lifting dependencies (unicorn / capstone)...")
    install_cmd = (
        "missing=$(/usr/bin/python3 -c 'import importlib.util; "
        "print(\" \".join(p for p in (\"unicorn\", \"capstone\") if importlib.util.find_spec(p) is None))') && "
        "if [ -n \"$missing\" ]; then "
        "if ! /usr/bin/python3 -m pip --version >/dev/null 2>&1; then "
        "DEBIAN_FRONTEND=noninteractive apt-get update -qq && "
        "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-pip; "
        "fi && "
        "/usr/bin/python3 -m pip install -q --no-cache-dir --break-system-packages $missing; "
        "fi && /usr/bin/python3 -c 'import unicorn, capstone'"
    )
    try:
        install = _wsl("-d", distro, "-u", "root", "--cd", "/", "--exec", "/bin/sh", "-c", install_cmd, timeout=240)
        if install.returncode == 0:
            if progress:
                progress(40, "[WSL2] Python lifting dependencies ready (unicorn, capstone).")
            return True
    except RuntimeError:
        pass
    if progress:
        progress(40, "[WSL2] Optional Python lifting dependencies skipped (offline or pip unavailable).")
    return False


def _slug_from_name(path: Path) -> str:
    stem = path.name
    for suffix in (".AppImage", ".appimage"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", stem).strip("-").lower()
    return slug[:48] or "port"


def extract_appimage_windows(
    appimage_path: Path,
    *,
    progress: ProgressCb | None = None,
    base_root: Path | None = None,
) -> ExtractedAppImage:
    """Extract a Linux .AppImage inside PS5RecompHub-v2 ext4 and mirror GUI files to Windows.

    Native Linux ELF tools, symlinks, and executable bits live on ext4 inside WSL2
    (`/home/ps5builder/.cache/ps5recomp-hub/apps/<id>/squashfs-root/usr/share/<slug>`),
    while the lightweight Python GUI package (`builder/`, `port_config.json`, `ps5/`)
    is mirrored to `%LOCALAPPDATA%\\PS5RecompHub\\apps\\<id>\\project\\` for instant
    native Windows PyQt6 startup.
    """
    appimage_path = appimage_path.resolve()
    if not appimage_path.is_file():
        raise FileNotFoundError(f"AppImage not found: {appimage_path}")

    distro = ensure_universal_distro(progress, base_root=base_root)
    ensure_shared_sdk(progress, base_root=base_root)
    ensure_wsl_7zip(distro, progress=progress)
    ensure_wsl_build_headers(distro, progress=progress)
    ensure_wsl_python_deps(distro, progress=progress)

    digest = file_sha256(appimage_path)
    short = digest[:12]
    cache_id = f"{_slug_from_name(appimage_path)}-{short}"
    win_cache_dir = data_home() / "apps" / cache_id
    win_project = win_cache_dir / "project"
    meta_file = win_cache_dir / "meta.json"

    if meta_file.is_file() and (win_project / "builder" / "__init__.py").is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            linux_root = str(meta.get("linux_project_root", ""))
            if (
                linux_root
                and meta.get("appimage_sha256") == digest
                and int(meta.get("schema_version", 1)) >= _EXTRACT_SCHEMA_VERSION
            ):
                probe = _wsl(
                    "-d",
                    distro,
                    "-u",
                    WSL_USER,
                    "--cd",
                    "/",
                    "--exec",
                    "/bin/sh",
                    "-c",
                    f"test -f '{linux_root}/builder/__init__.py' && echo ok",
                    timeout=30,
                )
                if probe.returncode == 0 and "ok" in decode_wsl(probe.stdout):
                    if progress:
                        progress(95, f"[AppImage] Cached extraction ready ({cache_id}).")
                    return ExtractedAppImage(
                        cache_id=cache_id,
                        appimage_sha256=digest,
                        slug=str(meta.get("slug", cache_id)),
                        linux_project_root=linux_root,
                        windows_project_root=win_project,
                        port_config=dict(meta.get("port_config") or {}),
                    )
        except (OSError, ValueError):
            pass

    if progress:
        progress(55, f"[AppImage] Extracting {appimage_path.name} inside WSL2...")

    win_project.parent.mkdir(parents=True, exist_ok=True)
    linux_appimage = _checked(
        "-d", distro, "-u", WSL_USER, "--cd", "/", "--exec", "/usr/bin/wslpath", "-u", str(appimage_path)
    )
    linux_win_project = _checked(
        "-d", distro, "-u", WSL_USER, "--cd", "/", "--exec", "/usr/bin/wslpath", "-u", str(win_project)
    )

    extract_py = r"""
import json, os, shutil, stat, subprocess, sys
from pathlib import Path

src_img = Path(sys.argv[1])
cache_id = sys.argv[2]
win_project = Path(sys.argv[3])
copy_dirs = sys.argv[4].split(",")
copy_files = sys.argv[5].split(",")

apps_base = Path.home() / ".cache" / "ps5recomp-hub" / "apps"
apps_base.mkdir(parents=True, exist_ok=True)
dest = apps_base / cache_id
stage = apps_base / (cache_id + ".staging")
if stage.exists():
    shutil.rmtree(stage)
stage.mkdir(parents=True)

local_img = stage / "input.AppImage"
shutil.copyfile(src_img, local_img)
local_img.chmod(local_img.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

res = subprocess.run(
    [str(local_img), "--appimage-extract"],
    cwd=str(stage),
    capture_output=True,
    text=True,
)
if res.returncode != 0:
    raise RuntimeError(f"--appimage-extract failed (rc={res.returncode}): {res.stdout}\n{res.stderr}")
local_img.unlink(missing_ok=True)

sq = stage / "squashfs-root"
if not sq.is_dir():
    raise RuntimeError("AppImage extraction produced no squashfs-root directory")

# Locate the project root inside squashfs-root (contains builder/__init__.py)
project_rel = None
share = sq / "usr" / "share"
if share.is_dir():
    for child in sorted(share.iterdir()):
        if (child / "builder" / "__init__.py").is_file():
            project_rel = child.relative_to(stage)
            break
if project_rel is None:
    for init_py in sorted(sq.rglob("builder/__init__.py")):
        project_rel = init_py.parent.parent.relative_to(stage)
        break
if project_rel is None:
    raise RuntimeError("No PS5 builder/ package found inside AppImage")

if dest.exists():
    shutil.rmtree(dest)
stage.rename(dest)

linux_project = dest / project_rel
# Mirror lightweight Windows GUI files (dereferencing symlinks cleanly for NTFS)
win_stage = win_project.parent / (win_project.name + ".staging")
if win_stage.exists():
    shutil.rmtree(win_stage)
win_stage.mkdir(parents=True)

for dname in copy_dirs:
    if not dname:
        continue
    sdir = linux_project / dname
    if sdir.is_dir():
        shutil.copytree(
            sdir,
            win_stage / dname,
            symlinks=False,
            copy_function=shutil.copyfile,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.o", "*.a", "*.so"),
        )

for fname in copy_files:
    if not fname:
        continue
    sfile = linux_project / fname
    if sfile.is_file():
        shutil.copyfile(sfile, win_stage / fname)

if (win_stage / "scripts").is_dir() and not (win_stage / "scripts" / "__init__.py").exists():
    (win_stage / "scripts" / "__init__.py").write_text("", encoding="ascii")

# Also copy top-level AppImage icon if present
for icon in sorted((dest / "squashfs-root").glob("*.png")):
    (win_stage / "builder" / "assets").mkdir(parents=True, exist_ok=True)
    dst_icon = win_stage / "builder" / "assets" / "appimage-icon.png"
    if not dst_icon.exists():
        shutil.copyfile(icon, dst_icon)
    break

if win_project.exists():
    shutil.rmtree(win_project)
win_stage.rename(win_project)

cfg = {}
cfg_path = linux_project / "port_config.json"
if cfg_path.is_file():
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}

print(json.dumps({
    "linux_project_root": str(linux_project),
    "slug": str(cfg.get("slug") or linux_project.name),
    "port_config": cfg,
}))
"""
    raw_out = _checked(
        "-d",
        distro,
        "-u",
        WSL_USER,
        "--cd",
        "/",
        "--exec",
        "/usr/bin/python3",
        "-c",
        extract_py,
        linux_appimage,
        cache_id,
        linux_win_project,
        ",".join(_WIN_GUI_COPY_DIRS),
        ",".join(_WIN_GUI_COPY_FILES),
        timeout=300,
    )
    info = json.loads(raw_out.splitlines()[-1])
    meta = {
        "schema_version": _EXTRACT_SCHEMA_VERSION,
        "cache_id": cache_id,
        "appimage_sha256": digest,
        "slug": info["slug"],
        "linux_project_root": info["linux_project_root"],
        "port_config": info.get("port_config") or {},
    }
    meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if progress:
        progress(95, f"[AppImage] Ready: {info['slug']}")
    return ExtractedAppImage(
        cache_id=cache_id,
        appimage_sha256=digest,
        slug=info["slug"],
        linux_project_root=info["linux_project_root"],
        windows_project_root=win_project,
        port_config=info.get("port_config") or {},
    )


def _locate_appimage_project_rel(stage: Path) -> Path:
    """Locate the relative project root inside an extracted ``squashfs-root`` directory."""
    sq = stage / "squashfs-root"
    share = sq / "usr" / "share"
    if share.is_dir():
        for child in sorted(share.iterdir()):
            if (child / "builder" / "__init__.py").is_file() or (child / "port_config.json").is_file():
                return child.relative_to(stage)
    for init_py in sorted(sq.rglob("builder/__init__.py")):
        return init_py.parent.parent.relative_to(stage)
    for cfg_file in sorted(sq.rglob("port_config.json")):
        return cfg_file.parent.relative_to(stage)
    raise RuntimeError("No PS5 builder/ package or port_config.json found inside AppImage")


def extract_appimage_linux(
    appimage_path: Path,
    *,
    progress: ProgressCb | None = None,
) -> ExtractedAppImage:
    """Extract a Linux ``.AppImage`` natively via ``--appimage-extract`` with SHA-256 caching."""
    appimage_path = Path(appimage_path).resolve()
    if not appimage_path.is_file():
        raise FileNotFoundError(f"AppImage not found: {appimage_path}")

    digest = file_sha256(appimage_path)
    cache_id = f"{_slug_from_name(appimage_path)}-{digest[:12]}"
    apps_base = data_home() / "apps"
    dest = apps_base / cache_id
    meta_file = dest / "meta.json"

    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            linux_root = Path(str(meta.get("linux_project_root", "")))
            if (
                str(linux_root)
                and meta.get("appimage_sha256") == digest
                and int(meta.get("schema_version", 1)) >= _EXTRACT_SCHEMA_VERSION
                and (
                    (linux_root / "builder" / "__init__.py").is_file()
                    or (linux_root / "port_config.json").is_file()
                )
            ):
                if progress:
                    progress(95, f"[AppImage] Cached extraction ready ({cache_id}).")
                return ExtractedAppImage(
                    cache_id=cache_id,
                    appimage_sha256=digest,
                    slug=str(meta.get("slug", cache_id)),
                    linux_project_root=str(linux_root),
                    windows_project_root=linux_root,
                    port_config=dict(meta.get("port_config") or {}),
                )
        except (OSError, ValueError):
            pass

    if progress:
        progress(55, f"[AppImage] Extracting {appimage_path.name} on Linux...")

    apps_base.mkdir(parents=True, exist_ok=True)
    stage = apps_base / f"{cache_id}.staging"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    try:
        local_img = stage / "input.AppImage"
        shutil.copyfile(appimage_path, local_img)
        local_img.chmod(local_img.stat().st_mode | 0o755)
        res = subprocess.run(
            [str(local_img), "--appimage-extract"],
            cwd=str(stage),
            capture_output=True,
            text=True,
            check=False,
        )
        local_img.unlink(missing_ok=True)
        if res.returncode != 0:
            raise RuntimeError(
                f"--appimage-extract failed (rc={res.returncode}): {res.stdout}\n{res.stderr}"
            )
        if not (stage / "squashfs-root").is_dir():
            raise RuntimeError("AppImage extraction produced no squashfs-root directory")

        project_rel = _locate_appimage_project_rel(stage)
        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)
    except Exception:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        raise

    linux_project = dest / project_rel
    cfg: dict[str, Any] = {}
    cfg_path = linux_project / "port_config.json"
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except Exception:
            cfg = {}

    slug = str(cfg.get("slug") or linux_project.name)
    meta = {
        "schema_version": _EXTRACT_SCHEMA_VERSION,
        "cache_id": cache_id,
        "appimage_sha256": digest,
        "slug": slug,
        "linux_project_root": str(linux_project),
        "port_config": cfg,
    }
    meta_tmp = dest / "meta.json.tmp"
    meta_tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    os.replace(meta_tmp, meta_file)

    if progress:
        progress(95, f"[AppImage] Ready: {slug}")
    return ExtractedAppImage(
        cache_id=cache_id,
        appimage_sha256=digest,
        slug=slug,
        linux_project_root=str(linux_project),
        windows_project_root=linux_project,
        port_config=cfg,
    )


class DumpStreamCancelled(RuntimeError):
    """Raised when the user cancels a native Windows -> WSL dump cache stream."""


_DUMP_STREAM_MARGIN = 20 * 1024**3
_DUMP_STREAM_CHUNK = 1024 * 1024  # 1 MiB relay buffer


def _is_wsl_unc(raw: Any) -> bool:
    s = str(raw or "").strip().lower()
    return s.startswith("\\\\wsl.localhost\\") or s.startswith("\\\\wsl$\\") or s.startswith("//wsl.localhost/")


def _safe_cache_slug(slug: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (slug or "port").lower()).strip("_")
    return cleaned or "port"


def _same_or_inside(candidate: Path, target: Path | None) -> bool:
    if target is None:
        return False
    try:
        c = os.path.normcase(os.path.abspath(str(candidate)))
        t = os.path.normcase(os.path.abspath(str(target)))
        return c == t or c.startswith(t + os.sep) or t.startswith(c + os.sep)
    except OSError:
        return False


def _collect_windows_dump_groups(norm: dict[str, Any]) -> tuple[list[tuple[Path, list[str], str]], bool]:
    """Return ``(groups, is_single_file)`` for native Windows tar streaming.

    Each group is ``(tar_cwd, tar_items, wsl_subdir)`` where *wsl_subdir* is ``"."``
    for the cache root or ``"exefs"`` / ``"romfs"`` for Family C split dirs.
    """
    title_dir_raw = norm.get("title_dir")
    out_root = Path(str(title_dir_raw)).parent if title_dir_raw else None

    cli = norm.get("cli_args")
    if isinstance(cli, list) and norm.get("family") == "C":
        for i, tok in enumerate(cli):
            if tok == "--nup" and i + 1 < len(cli):
                raw = cli[i + 1]
                if raw and not _is_wsl_unc(raw):
                    p = Path(str(raw))
                    if p.is_file():
                        return [(p.parent, [p.name], ".")], True
        groups: list[tuple[Path, list[str], str]] = []
        for flag, sub in (("--exefs", "exefs"), ("--romfs", "romfs")):
            for i, tok in enumerate(cli):
                if tok == flag and i + 1 < len(cli):
                    raw = cli[i + 1]
                    if raw and not _is_wsl_unc(raw):
                        p = Path(str(raw))
                        if p.is_dir():
                            groups.append((p, ["."], sub))
        if groups:
            return groups, False

    raw_game = norm.get("game_dir") or norm.get("game_input")
    if not raw_game or _is_wsl_unc(raw_game):
        return [], False
    gp = Path(str(raw_game))
    if gp.is_file():
        return [(gp.parent, [gp.name], ".")], True
    if not gp.is_dir():
        return [], False

    items: list[str] = []
    try:
        with os.scandir(gp) as it:
            for entry in sorted(it, key=lambda e: e.name.lower()):
                name = entry.name
                if name.startswith(".work-") or name.startswith("."):
                    continue
                ep = Path(entry.path)
                if out_root is not None and _same_or_inside(ep, out_root):
                    continue
                items.append(name)
    except OSError:
        return [], False
    if not items:
        return [], False
    return [(gp, items, ".")], False


def _scan_windows_groups(
    groups: list[tuple[Path, list[str], str]],
    *,
    cancel_event: threading.Event | None,
    progress_cb: Callable[[int, str], None],
) -> tuple[int, int, int]:
    """Scan local Windows files natively with os.scandir (~4s for 250k files).

    Returns ``(file_count, total_bytes, max_mtime_ns)``.
    """
    progress_cb(6, "[cache] Scanning game dump on Windows...")
    count = 0
    total_bytes = 0
    max_mtime_ns = 0
    last_emit = time.monotonic()

    def _check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DumpStreamCancelled("Build cancelled while scanning game dump.")

    for cwd, items, _sub in groups:
        stack: list[Path] = []
        for item in items:
            p = cwd if item == "." else cwd / item
            if p.is_file():
                st = p.stat()
                count += 1
                total_bytes += st.st_size
                if st.st_mtime_ns > max_mtime_ns:
                    max_mtime_ns = st.st_mtime_ns
            elif p.is_dir():
                stack.append(p)
        while stack:
            _check_cancel()
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if (count & 511) == 0:
                            _check_cancel()
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            count += 1
                            total_bytes += st.st_size
                            if st.st_mtime_ns > max_mtime_ns:
                                max_mtime_ns = st.st_mtime_ns
                            now = time.monotonic()
                            if now - last_emit >= 1.0:
                                last_emit = now
                                progress_cb(
                                    6,
                                    f"[cache] Scanning game dump... ({count:,} files, {total_bytes / 1024**3:.2f} GiB)",
                                )
            except OSError:
                continue

    _check_cancel()
    return count, total_bytes, max_mtime_ns


def _remap_norm_to_wsl_dump(
    norm: dict[str, Any],
    *,
    unc_cache_root: str,
    groups: list[tuple[Path, list[str], str]],
    is_single_file: bool,
) -> dict[str, Any]:
    out = dict(norm)
    if is_single_file and groups:
        target = unc_cache_root.rstrip("\\") + "\\" + groups[0][1][0]
        cli = out.get("cli_args")
        if isinstance(cli, list) and out.get("family") == "C":
            new_cli = list(cli)
            for i, tok in enumerate(new_cli):
                if tok == "--nup" and i + 1 < len(new_cli):
                    new_cli[i + 1] = target
            out["cli_args"] = new_cli
        if out.get("game_dir"):
            out["game_dir"] = target
        if out.get("game_input"):
            out["game_input"] = target
        return out

    cli = out.get("cli_args")
    if isinstance(cli, list) and out.get("family") == "C":
        new_cli = list(cli)
        for flag, sub in (("--exefs", "exefs"), ("--romfs", "romfs")):
            for i, tok in enumerate(new_cli):
                if tok == flag and i + 1 < len(new_cli):
                    new_cli[i + 1] = unc_cache_root.rstrip("\\") + "\\" + sub
        out["cli_args"] = new_cli
    if out.get("game_dir"):
        out["game_dir"] = unc_cache_root
    if out.get("game_input"):
        out["game_input"] = unc_cache_root
    return out


def stream_dump_to_wsl_cache(
    norm: dict[str, Any],
    *,
    slug: str,
    progress_cb: Callable[[int, str], None],
    cancel_event: threading.Event | None = None,
    register_procs: Callable[[list[subprocess.Popen[Any]]], None] | None = None,
    distro: str = DISTRO,
    wsl_user: str = WSL_USER,
    margin: int = _DUMP_STREAM_MARGIN,
) -> dict[str, Any]:
    """Stream a Windows decrypted dump into WSL ext4 via native ``tar.exe | wsl tar -xf -``.

    Bypasses the slow WSL 9P/drvfs bridge completely (crucial for dumps with 100k-250k+ files).
    Returns a copy of *norm* pointing at the cached ``\\\\wsl.localhost\\...`` path, or *norm*
    marked with ``_hub_skip_wsl_dump_cache=True`` if caching is skipped/unavailable.
    """
    if norm.get("eboot_only"):
        out = dict(norm)
        out["_hub_skip_wsl_dump_cache"] = True
        return out

    groups, is_single_file = _collect_windows_dump_groups(norm)
    if not groups:
        return norm

    safe = _safe_cache_slug(slug)
    file_count, total_bytes, max_mtime_ns = _scan_windows_groups(
        groups, cancel_event=cancel_event, progress_cb=progress_cb
    )
    if file_count == 0:
        return norm

    fingerprint = {
        "version": 1,
        "slug": safe,
        "sources": [[str(cwd), items, sub] for cwd, items, sub in groups],
        "file_count": file_count,
        "total_bytes": total_bytes,
        "max_mtime_ns": max_mtime_ns,
    }

    wsl_cache_root = f"/home/{wsl_user}/.cache/ps5recomp-hub/dumps/{safe}"
    wsl_stamp_path = f"/home/{wsl_user}/.cache/ps5recomp-hub/dumps/.{safe}.win_stamp.json"
    unc_cache_root = f"\\\\wsl.localhost\\{distro}\\home\\{wsl_user}\\.cache\\ps5recomp-hub\\dumps\\{safe}"

    probe_py = (
        "import json, os, shutil; from pathlib import Path; "
        f"base = Path.home() / '.cache' / 'ps5recomp-hub' / 'dumps'; "
        "base.mkdir(parents=True, exist_ok=True); "
        f"cache = base / {safe!r}; "
        f"stamp_f = base / {f'.{safe}.win_stamp.json'!r}; "
        "stamp = None\n"
        "try:\n"
        "  stamp = json.loads(stamp_f.read_text('utf-8')) if stamp_f.is_file() else None\n"
        "except Exception:\n"
        "  stamp = None\n"
        "others = [d for d in base.iterdir() if d.is_dir() and d.name != cache.name]\n"
        "ob = 0\n"
        "for d in others:\n"
        "  sf = base / f'.{d.name}.win_stamp.json'\n"
        "  try:\n"
        "    if sf.is_file(): ob += int(json.loads(sf.read_text('utf-8')).get('total_bytes', 0))\n"
        "  except Exception:\n"
        "    pass\n"
        "free = shutil.disk_usage(base).free\n"
        "print(json.dumps({'free': free, 'others_bytes': ob, 'others': [d.name for d in others], "
        "'exists': cache.is_dir() and any(cache.iterdir()), 'stamp': stamp}))"
    )
    probe = _wsl("-d", distro, "-u", wsl_user, "--cd", "/", "--exec", "/usr/bin/python3", "-c", probe_py, timeout=60)
    if probe.returncode != 0:
        out = dict(norm)
        out["_hub_skip_wsl_dump_cache"] = True
        progress_cb(6, "[cache] Could not query WSL dump cache; reading dump directly.")
        return out

    try:
        info = json.loads(decode_wsl(probe.stdout).strip().splitlines()[-1])
    except (ValueError, IndexError):
        out = dict(norm)
        out["_hub_skip_wsl_dump_cache"] = True
        return out

    if info.get("exists") and info.get("stamp") == fingerprint:
        progress_cb(
            9,
            f"[cache] Using cached game dump in WSL ({file_count:,} files, {total_bytes / 1024**3:.2f} GiB — up to date).",
        )
        return _remap_norm_to_wsl_dump(norm, unc_cache_root=unc_cache_root, groups=groups, is_single_file=is_single_file)

    free = int(info.get("free", 0))
    others_bytes = int(info.get("others_bytes", 0))
    needed = total_bytes + margin
    if free + others_bytes < needed:
        progress_cb(
            6,
            f"[cache] Not enough free space on the WSL disk to cache the game dump "
            f"({needed / 1024**3:.1f} GiB needed incl. {margin / 1024**3:.0f} GiB margin, "
            f"{(free + others_bytes) / 1024**3:.1f} GiB free); reading directly.",
        )
        out = dict(norm)
        out["_hub_skip_wsl_dump_cache"] = True
        return out

    # Evict other cached dumps (LRU=1) and prepare clean destination dirs inside WSL.
    subdirs = sorted({sub for _c, _i, sub in groups if sub != "."})
    prep_py = (
        "import subprocess; from pathlib import Path; "
        "base = Path.home() / '.cache' / 'ps5recomp-hub' / 'dumps'; "
        f"cache = base / {safe!r}; "
        f"stamp_f = base / {f'.{safe}.win_stamp.json'!r}; "
        "stamp_f.unlink(missing_ok=True)\n"
        "for d in list(base.iterdir()):\n"
        "  if d.is_dir() and d.name != cache.name:\n"
        "    subprocess.run(['/bin/rm', '-rf', str(d)], check=False)\n"
        "  elif d.is_file() and d.name.endswith('.json') and d != stamp_f:\n"
        "    d.unlink(missing_ok=True)\n"
        "if cache.exists(): subprocess.run(['/bin/rm', '-rf', str(cache)], check=False)\n"
        "cache.mkdir(parents=True, exist_ok=True)\n"
        f"for s in {subdirs!r}: (cache / s).mkdir(parents=True, exist_ok=True)\n"
    )
    for other_name in info.get("others") or []:
        progress_cb(6, f"[cache] Evicting cached game dump for {other_name}...")
    prep = _wsl("-d", distro, "-u", wsl_user, "--cd", "/", "--exec", "/usr/bin/python3", "-c", prep_py, timeout=600)
    if prep.returncode != 0:
        out = dict(norm)
        out["_hub_skip_wsl_dump_cache"] = True
        progress_cb(6, "[cache] Could not prepare WSL dump cache directory; reading dump directly.")
        return out

    progress_cb(
        6,
        f"[cache] Streaming game dump to WSL ({file_count:,} files, {total_bytes / 1024**3:.2f} GiB)...",
    )
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    sent_bytes = 0
    last_emit = time.monotonic()

    def _cleanup_partial() -> None:
        try:
            _wsl(
                "-d", distro, "-u", wsl_user, "--cd", "/", "--exec",
                "/bin/rm", "-rf", wsl_cache_root, wsl_stamp_path,
                timeout=60,
            )
        except Exception:
            pass

    for cwd, items, sub in groups:
        dest = wsl_cache_root if sub == "." else f"{wsl_cache_root}/{sub}"
        tar_cmd = ["tar.exe", "-cf", "-", "-C", str(cwd), *items]
        wsl_cmd = ["wsl.exe", "--distribution", distro, "--user", wsl_user, "--cd", "/", "--exec", "tar", "-xf", "-", "-C", dest]
        tar_proc: subprocess.Popen[bytes] | None = None
        wsl_proc: subprocess.Popen[bytes] | None = None
        try:
            tar_proc = subprocess.Popen(
                tar_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, creationflags=cflags
            )
            wsl_proc = subprocess.Popen(
                wsl_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, shell=False, creationflags=cflags
            )
            if register_procs is not None:
                register_procs([tar_proc, wsl_proc])

            assert tar_proc.stdout is not None and wsl_proc.stdin is not None
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DumpStreamCancelled("Build cancelled while caching game dump.")
                    chunk = tar_proc.stdout.read(_DUMP_STREAM_CHUNK)
                    if not chunk:
                        break
                    wsl_proc.stdin.write(chunk)
                    sent_bytes += len(chunk)
                    now = time.monotonic()
                    if now - last_emit >= 1.0:
                        last_emit = now
                        pct_done = min(99, int(sent_bytes * 100 / max(1, total_bytes)))
                        stage_pct = 6 + int(3 * min(1.0, sent_bytes / max(1, total_bytes)))
                        progress_cb(
                            stage_pct,
                            f"[cache] Streaming game dump to WSL: {sent_bytes / 1024**3:.2f} / "
                            f"{total_bytes / 1024**3:.2f} GiB ({pct_done}%)",
                        )
            finally:
                try:
                    wsl_proc.stdin.close()
                except OSError:
                    pass
                try:
                    tar_proc.stdout.close()
                except OSError:
                    pass

            tar_rc = tar_proc.wait(timeout=120)
            wsl_rc = wsl_proc.wait(timeout=120)
            if cancel_event is not None and cancel_event.is_set():
                raise DumpStreamCancelled("Build cancelled while caching game dump.")
            if tar_rc != 0 or wsl_rc != 0:
                _cleanup_partial()
                out = dict(norm)
                out["_hub_skip_wsl_dump_cache"] = True
                progress_cb(6, f"[cache] Native dump stream failed (tar={tar_rc}, wsl={wsl_rc}); reading dump directly.")
                return out
        except DumpStreamCancelled:
            for p in (tar_proc, wsl_proc):
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                    except OSError:
                        pass
            _cleanup_partial()
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            for p in (tar_proc, wsl_proc):
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                    except OSError:
                        pass
            _cleanup_partial()
            out = dict(norm)
            out["_hub_skip_wsl_dump_cache"] = True
            progress_cb(6, f"[cache] Native dump stream unavailable ({exc}); reading dump directly.")
            return out
        finally:
            if register_procs is not None:
                register_procs([])

    stamp_py = (
        "import json; from pathlib import Path; "
        f"p = Path({wsl_stamp_path!r}); tmp = p.with_suffix('.tmp'); "
        f"tmp.write_text({json.dumps(fingerprint)!r}, encoding='utf-8'); tmp.replace(p)"
    )
    _wsl("-d", distro, "-u", wsl_user, "--cd", "/", "--exec", "/usr/bin/python3", "-c", stamp_py, timeout=30)
    progress_cb(
        9,
        f"[cache] Game dump cached in WSL ({file_count:,} files, {total_bytes / 1024**3:.2f} GiB).",
    )
    return _remap_norm_to_wsl_dump(norm, unc_cache_root=unc_cache_root, groups=groups, is_single_file=is_single_file)
