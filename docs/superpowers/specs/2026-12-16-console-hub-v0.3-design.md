# PS5RecompHub v0.3.0 Unified Console Hub — Design Specification

- **Document Date:** 2026-12-16
- **Repository:** `/home/saul/Projects/ps5-recomp-windows`
- **Target Branch:** `feat/console-hub-v0.3`
- **Target Version:** `0.3.0`
- **Runtime ABI Contract:** `RUNTIME_ABI_VERSION = 2` (1-click auto-update compatible with `v0.2.x`)

---

## 1. Overview, Goals, Non-Goals & Compatibility Contract

### 1.1 Overview
PS5RecompHub `v0.2.x` is a launcher shell: selecting a port downloads its Linux `.AppImage`, extracts it, and spawns a separate per-port PyQt6 GUI window (`builder.gui`) via `hub.launch_port`. While functional, this forces users to juggle nine slightly different per-port builder UIs, duplicate FTP connection settings, perform manual multi-step `appmeta` and cover setup, and manage saves or logs outside the Hub.

PS5RecompHub `v0.3.0` transforms the Hub into a **Unified Console Hub** inside a single `QMainWindow` (`PS5RecompHubWindow`). Users pick a game from the existing 3D cover-flow carousel or grid and enter a console-styled per-game workspace (`GameWorkspaceWidget`) featuring:
1. **Headless Engine Runner** normalizing all three port worker protocols across Windows WSL2 (`PS5RecompHub-v2`) and native Linux (`--appimage-extract` + `hub_linux`), while preserving `Classic Builder ↗` as a zero-regression fallback.
2. **Centralized, Save-Safe PS5 FTP Client** (`hub/ps5_ftp.py`) handling storage discovery, loose/FFPKG deployment, fast updates, `appmeta` mirroring, timestamped save backup/restore, PS5 log collection, and remote mod management.
3. **Single-Image Unified Artwork Composer** (`hub/artwork.py`) producing PS5-compliant 24-bit RGB `icon0.png`, `pic0.png`, and `pic1.png` from a single cover image (no transparent logo prompt) with live Hub card synchronization.
4. **Conditional Mod Manager** (`hub/mods.py`) displayed exclusively for ports declaring mod support.
5. **PS5 Console UX** (`hub/console_ui.py`, `hub/game_workspace.py`) with adaptive DualSense button hints, 6-stage animated build pipeline, per-game accent theming, fullscreen toggle (`F11` / `⛶` / `--fullscreen` / `--windowed`), and keyboard/controller-style tab navigation (`L1`/`R1`).

### 1.2 Goals
- Unify build, deploy, artwork, save management, PS5 log pulling, and (where supported) mod management inside one cohesive PyQt6 window.
- Support all 9 existing Cloudiny PS5 ports (`xc3n2`, `fefw`, `bayo2`, `bayo3`, `eow`, `hwai`, `orbitals`, `dkb`, `totk`) without modifying any external port repository or breaking existing `.AppImage` releases.
- Run identically across Windows 10/11 (WSL2 backend) and native Linux (direct extracted AppImage backend).
- Preserve 1-click auto-update compatibility from `v0.2.x` via `windows-core-update.zip` and Linux `.AppImage` self-update.
- Preserve all existing `tests/test_hub.py` and `tests/test_updater.py` contracts.

### 1.3 Non-Goals
- Rewriting or modifying the per-port C++/recompiler internals inside the 9 port repositories.
- Adding new third-party Python packages, `QtWebEngineWidgets`, or native C extensions to the Windows embedded runtime.
- Implementing direct gamepad HID/SDL polling in `v0.3.0` (DualSense icons represent on-screen console affordances bound to keyboard/mouse shortcuts: `Enter`/`Space`, `Esc`, `Q`/`E`, `Ctrl+PgUp`/`Ctrl+PgDn`, `F11`).
- Interactive archive/NSP prompts for `totk` inside the headless Hub runner (when `totk` requires interactive terminal input for non-standard layouts, the runner surfaces explicit guidance to open `Classic Builder ↗`).

### 1.4 Auto-Update Compatibility & Dependency Contract
| Contract Item | Specification | Rationale |
|---|---|---|
| Package Version | `hub.__version__ = "0.3.0"` | SemVer upgrade over `0.2.1` detected by `hub/updater.py`. |
| Runtime ABI | `hub.RUNTIME_ABI_VERSION = 2` (unchanged) | `v0.2.x`'s `apply_windows_core_update()` enforces `manifest["min_runtime_abi"] <= RUNTIME_ABI_VERSION`. Keeping `2` enables seamless 1-click upgrade from `v0.2.x` via `PS5RecompHub-v0.3.0-windows-core-update.zip`. |
| Code & Asset Placement | All new Python modules under `hub/`; all new static assets under `assets/`. | `scripts/make_windows_hub.py` (`build_core_update_zip`) and `v0.2.x` `hub/updater.py` (`_CORE_ALLOWED_DIRS = {"hub", "assets"}`) only swap `hub/`, `assets/`, and root docs. |
| Dependency Budget | Python 3.14 stdlib + `PyQt6` 6.12.1 (`QtCore`, `QtGui`, `QtWidgets`) + `Pillow` 13.0.0 ONLY. | Matches `scripts/windows_runtime.lock`. Strictly forbidden: `requests`, `numpy`, `psutil`, unconditional `PyQt6.QtWebEngineWidgets`. |
| `.exe` Entry Stub | `scripts/windows_hub_entry.py` already forwards `sys.argv` to `hub.gui.launch_hub(sys.argv)`. | `--windowed` / `--fullscreen` CLI flags work on existing `v0.2.x` `.exe` installations immediately after core update without rebuilding `PS5RecompHub.exe`. |
| Branch Discipline | All `v0.3.0` development occurs on `feat/console-hub-v0.3`. | Isolates release engineering from `main` until cross-platform verification passes. |

---

## 2. System Architecture & Module Map

### 2.1 High-Level Component Architecture
`PS5RecompHubWindow` (`hub/gui.py`) owns a root `QStackedWidget` (`self._root_stack`):
- **Index 0 (Home View):** Existing 3D-Tilt Cover-Flow Carousel, Grid View, search bar, runtime readiness pill, update pill, and YouTube trailer preview. All existing attributes (`_version_btn`, `_status_label`, `_info_strip`, `_video_preview`, `_carousel`, `_grid_cards`, `_active_worker`, etc.) remain intact.
- **Index 1 (Game Workspace):** `GameWorkspaceWidget` (`hub/game_workspace.py`), instantiated or bound per selected `PortEntry`, hosting the console header, `ConsoleTabBar` (`hub/console_ui.py`), 5 feature tabs, `SixStageProgressBar`, and adaptive `ConsoleHintBar`.

```mermaid
flowchart TD
    Entry["hub/__main__.py & windows_hub_entry.py"] --> Gui["hub/gui.py (PS5RecompHubWindow)"]
    Gui --> Home["Home View (_root_stack[0]: Carousel & Grid)"]
    Gui --> Workspace["hub/game_workspace.py (_root_stack[1]: GameWorkspaceWidget)"]

    Workspace --> UI["hub/console_ui.py (ConsoleTabBar, SixStageProgressBar, ConsoleHintBar)"]
    Workspace --> Runner["hub/engine_runner.py (EngineBuildWorker)"]
    Workspace --> FTP["hub/ps5_ftp.py (Stdlib FTP Client)"]
    Workspace --> Artwork["hub/artwork.py (1-Image RGB Composer)"]
    Workspace --> Mods["hub/mods.py (Conditional Mod Manager)"]
    Workspace --> Classic["hub/launch_port.py (Classic Builder Fallback)"]

    Runner --> Runtime["hub/wsl_runtime.py (Windows WSL2 & Linux Extraction)"]
    Runner --> Bridge["hub/wsl_entry_bridge.py (hub_entry / hub_supervisor / hub_linux)"]
    Runner --> FTP
    Runner --> Catalog["hub/catalog.py (PortEntry, prefs.json, AppImage cache)"]

    Artwork --> Catalog
    FTP --> Catalog
    Mods --> Catalog
    Mods --> FTP
    Mods --> Runtime
    Classic --> Bridge
    Classic --> Runtime
```

### 2.2 Module Inventory & Responsibilities

| Module | Type | Responsibility |
|---|---|---|
| `hub/__init__.py` | Modified | Bump `__version__ = "0.3.0"`; keep `RUNTIME_ABI_VERSION = 2` and all existing path/distro constants. |
| `hub/__main__.py` | Verified (Unchanged) | Already forwards `sys.argv` directly to `hub.gui.launch_hub(sys.argv)`. |
| `hub/catalog.py` | Modified | Extend `PortEntry` with optional defaulted fields (`data_slug`, `gamebanana_game_id`, `supports_mods`); preserve atomic `load_prefs()`/`save_prefs()` and cover/AppImage helpers. |
| `hub/wsl_runtime.py` | Modified | Keep Windows WSL2 provisioning and `extract_appimage_windows()`; add `extract_appimage_linux()` using `--appimage-extract` with shared SHA-256 `meta.json` caching under `data_home() / "apps" / <cache_id>`. |
| `hub/wsl_entry_bridge.py` | Modified | Preserve `entry` and `supervisor` modes verbatim for `hub/launch_port.py`; add `hub_entry`, `hub_supervisor`, and `hub_linux` modes normalizing Family A, B, and C ports into `__HUB_*__` JSON lines. |
| `hub/engine_runner.py` | New | `BuildRequest`, `BUILD_STAGES`, `classify_build_stage()`, and `EngineBuildWorker(QThread)` orchestrating AppImage resolution, runtime/SDK prep, extraction, headless bridge execution (WSL2 on Windows, process-group managed subprocess on Linux), and optional Stage 6 auto-deploy. |
| `hub/ps5_ftp.py` | New | Centralized pure-stdlib `ftplib.FTP` client with mandatory PASV, injectable `ftp_factory`, storage scanning, save-path allowlist & `ProtectedSavePathError`, loose/FFPKG/fast-update deploy, `appmeta` mirroring & cleanup, save export/import with mandatory pre-import backup & Zip-Slip rejection, log pulling, and remote mod CRUD. |
| `hub/artwork.py` | New | Single-image 24-bit RGB PNG composer (`icon0.png` 512×512, `pic0.png` 1920×1080, `pic1.png` 1920×1080), `CoverFrameOptions`, live preview pixmap/PNG rendering, atomic staging, optional `<title_dir>/sce_sys` mirror, and `set_custom_cover()` sync. |
| `hub/mods.py` | New | `port_supports_mods()`, `resolve_gamebanana_game_id()`, local folder/ZIP staging with Zip-Slip & ExeFS/ReShade rejection, pure-stdlib GameBanana API v11 browser/downloader, and `.7z` WSL2 `7z` fallback. |
| `hub/console_ui.py` | New | Pure PyQt6 `QPainter` widgets: `DualSenseIcon`, `ConsoleHintBar`, `ConsoleTabBar`, and `SixStageProgressBar` (with zero-CPU idle state). |
| `hub/game_workspace.py` | New | `GameWorkspaceWidget` housing the 5 console tabs (`Build & Deploy`, conditional `Mods`, `Saves & Logs`, `Artwork`, `Settings`), per-game accent backdrop, keyboard shortcuts, and `is_busy()` lifecycle guard. |
| `hub/gui.py` | Modified | Wrap Home view and `GameWorkspaceWidget` in `self._root_stack`, add `TiltCardWidget.reload_cover()` and live cover sync `_on_port_cover_changed(port_id)`, add `--windowed`/`--fullscreen` parsing in `launch_hub()`, add `⛶`/`✕` header pills and footer `ConsoleHintBar`, and guard `closeEvent` against `self._workspace.is_busy()`. |

---

## 3. Headless Engine Runner & Multi-Family Port Protocol

### 3.1 Port Protocol Families
Inspection of all 9 Cloudiny port builders establishes three incompatible `builder/wsl_entry.py` and `builder/wsl_supervisor.py` conventions:

| Family | Ports | Entry & Supervisor Quirks | Hub Normalization Strategy |
|---|---|---|---|
| **Family A** | `xc3n2`, `fefw`, `bayo2`, `bayo3`, `eow`, `hwai`, `dkb` | `wsl_entry.dispatch(action, options)` emits `f"{ENV_PREFIX}_PROGRESS "` and `f"{ENV_PREFIX}_RESULT "` (and `CANCELLED_PREFIX`). Requires `title_dir` named `<TITLE_ID>-vulkan` (rejected by `wsl_supervisor.prepare_workspace()` otherwise) and `pack_ffpkg` (not `build_ffpkg`). `fefw` also honors `eboot_only`. | Populate `title_dir = out_root / f"{title_id}-vulkan"`, both `game_dir` and `game_input`, both `shader_cache_dir` and `shaders_dir` inside `out_root`, `pack_ffpkg`, and `out_ffpkg`. Dynamically read `wsl_backend.PROGRESS`, `wsl_backend.RESULT`, and `CANCELLED_PREFIX` and re-emit as `__HUB_*__`. |
| **Family B** | `orbitals` (`PPSA99201`) | Rejects `action="ffpkg"`, crashes on `action="check"` if `title_dir` is omitted, `wsl_supervisor.supervise()` has no `action=` parameter and requires `shader_cache_dir`, rejects `title_dir.name != "PPSA99201"`, and reads `game_input` only (ignores `game_dir`). | Inspect `inspect.signature(wsl_supervisor.supervise)` and omit `action=` if absent. Always set `title_dir = out_root / title_id` (even for `"check"`), set `shader_cache_dir = out_root / "shader_cache"`, set `game_input = game_path`, and map Hub `ffpkg` requests to `action="build"` with `pack_ffpkg=True`. |
| **Family C** | `totk` (`PPSA99199`) | `wsl_entry.dispatch(cli_args: list[str], *, sdk_archive_win=None) -> int` writes plain stdout without `PROGRESS`/`RESULT` prefixes. | Detect `cli_args` parameter via `inspect.signature(wsl_entry.dispatch)`. Translate `BuildRequest` into `totk` CLI flags (`--out <title_dir>`, `--exefs`/`--romfs` or dump path, `--res`, etc.) and classify plain stdout lines into `__HUB_PROGRESS__`. If `totk` requests interactive archive/NSP selection, fail fast with explicit guidance to use `Classic Builder ↗`. |

### 3.2 Normalized Hub Wire Protocol (`hub/wsl_entry_bridge.py`)
`hub/wsl_entry_bridge.py` retains `entry` and `supervisor` modes untouched for `hub/launch_port.py` (`Classic Builder ↗`). It adds three headless modes:
- `hub_entry`: Windows WSL2 single-action invocation (e.g., `"check"`).
- `hub_supervisor`: Windows WSL2 cancellable build/pack invocation using the port's `wsl_supervisor.supervise` (with signature adaptation).
- `hub_linux`: Native Linux headless invocation bypassing WSL2-only guards (`"wsl2" in platform.release().lower()`, `wslpath`, `/etc/<slug>-builder-image`) and invoking `builder.cli` / `builder.game_source` / `builder.ffpkg` / `wsl_entry.dispatch` directly.

All three `hub_*` modes emit single-line JSON payloads on stdout with fixed sentinel prefixes:
- `__HUB_PROGRESS__ {"pct": <int 0..100>, "message": "<str>"}`
- `__HUB_RESULT__ {"ok": true, "title_dir": "<str>", "ffpkg_path": "<str|null>", "port_config": {...}, "raw": {...}}`
- `__HUB_CANCELLED__ {"mode": "<keep|clean>", "message": "<str>"}`

Any non-protocol stdout/stderr text is streamed verbatim to `EngineBuildWorker.log_line(str)` and preserved in a bounded ring buffer for error diagnostics.

### 3.3 Native Linux Extraction & Process-Group Cancellation
Port `builder/wsl_entry.py` files fail immediately on native Linux because they enforce WSL2 kernel/distro checks. `hub/engine_runner.py` and `hub/wsl_runtime.py` solve this without modifying port AppImages:
1. **Shared Extraction Helper (`extract_appimage_linux`):**
   - Invokes `[str(appimage_path), "--appimage-extract"]` in a staging directory under `data_home() / "apps" / <cache_id>` and verifies SHA-256 against `meta.json` (matching the existing `extract_appimage_windows` cache contract and `squashfs-root/usr/share/<slug>` discovery).
   - Returns `ExtractedAppImage(cache_id, appimage_sha256, slug, linux_project_root, windows_project_root, port_config)` where `windows_project_root` equals `Path(linux_project_root)` on Linux.
2. **Environment Injection (`hub_linux`):**
   - Executes `sys.executable -u <bridge_path> hub_linux <action>` with `cwd=linux_project_root`, `PS5_SDK_SRC=<linux_ps5_kit_dir()>`, `<ENV_PREFIX>_PS5_SDK_SRC=<linux_ps5_kit_dir()>`, and `_pydeps` prepended to `sys.path` and `PYTHONPATH`.
   - Never invokes `wslpath` or `wsl.exe` on Linux.
3. **Process-Group Cancellation:**
   - On Linux (`if sys.platform != "win32":` guarded), `EngineBuildWorker` spawns the bridge child with `start_new_session=True` (and a cancel-monitor loop).
   - When `EngineBuildWorker.request_cancel(mode="keep"|"clean")` is called, it writes the cancel sentinel and sends `os.killpg(proc.pid, signal.SIGTERM)`, waits up to 3.0 seconds, escalates to `signal.SIGKILL` if still alive, optionally cleans partial build artifacts if `mode == "clean"`, and emits `cancelled(message)` from `__HUB_CANCELLED__` (or directly after group termination).
   - Top-level `hub/engine_runner.py` MUST NOT import POSIX-only symbols (`os.killpg`, `fcntl`, `signal.SIGKILL`) unconditionally so Windows imports remain clean.

### 3.4 Six-Stage Pipeline & Automatic Artwork Pass-Through
`BUILD_STAGES = ("Engine", "Dump", "Build", "Shaders", "Pack", "Deploy")` (indices `0..5`):

| Stage Index | Name | Trigger / Heuristic (`classify_build_stage`) |
|---|---|---|
| `0` | `Engine` | Resolving/downloading/extracting `.AppImage`, provisioning WSL2/`ps5-kit-v1`, running `check`. |
| `1` | `Dump` | Validating already-decrypted dump folder (`exefs/` + `romfs/` / `.nup`, `0–25%` build log messages matching dump/extract/romfs/exefs). |
| `2` | `Build` | Static recompilation, C++ translation, `clang` compilation, linking `eboot.bin` (`25–65%` or messages matching `recomp`, `clang`, `compile`, `link`, `eboot`). |
| `3` | `Shaders` | Shader translation / SPIR-V / shader cache compilation (`65–82%` or messages matching `shader`, `spirv`, `pipeline`). |
| `4` | `Pack` | Staging `<title_dir>`, artwork/BC7 DDS encoding, `.ffpkg` packaging (`82–99%` or messages matching `ffpkg`, `pack`, `sce_sys`, `artwork`). |
| `5` | `Deploy` | Optional Stage 6 automatic FTP upload via `hub/ps5_ftp.py` when "Auto-Deploy to PS5 after Build" is enabled. |

**Custom Cover Pass-Through:** Before dispatching a build, `EngineBuildWorker` checks `get_custom_cover(port.id)`. If present, it populates `cover_image=str(custom_cover)` and `logo_image=None` in the build options so the port's own builder generates 4K BC7 `pic0.dds`/`pic1.dds` from the user's chosen cover automatically.

### 3.5 Headless Build Data Flow

```mermaid
sequenceDiagram
    participant WS as GameWorkspaceWidget
    participant EW as EngineBuildWorker
    participant RT as wsl_runtime / Linux Extractor
    participant BR as wsl_entry_bridge.py
    participant FTP as ps5_ftp.py

    WS->>EW: start(BuildRequest)
    EW->>WS: stage_changed(0, "Engine")
    EW->>RT: ensure distro/SDK & extract .AppImage
    RT-->>EW: ExtractedAppImage + port_config
    EW->>BR: spawn hub_supervisor (Win) or hub_linux (Linux) with JSON stdin
    loop Build Execution
        BR-->>EW: __HUB_PROGRESS__ {pct, message}
        EW->>EW: classify_build_stage(pct, message)
        EW-->>WS: stage_changed / progress / log_line
    end
    alt Cancelled by user
        WS->>EW: request_cancel(mode)
        EW->>BR: cancel_file / killpg SIGTERM->SIGKILL
        BR-->>EW: __HUB_CANCELLED__
        EW-->>WS: cancelled(message)
    else Build Succeeded
        BR-->>EW: __HUB_RESULT__ {title_dir, ffpkg_path}
        opt Auto-Deploy enabled
            EW->>WS: stage_changed(5, "Deploy")
            EW->>FTP: deploy_title(...) or deploy_ffpkg(...)
            FTP-->>EW: DeploySummary
        end
        EW-->>WS: finished_ok(summary_dict)
    end
```

---

## 4. Centralized Save-Safe PS5 FTP Client (`hub/ps5_ftp.py`)

### 4.1 Transport, Configuration & Testability
- **Pure Stdlib:** Uses `ftplib.FTP` only. Mandatory `ftp.set_pasv(True)` immediately after connection/login to guarantee compatibility with PS5 FTP servers (`etaHEN`, `ftpsrv`).
- **Dependency Injection:** Every public network function accepts `ftp_factory: Callable[[], ftplib.FTP] | None = None` so unit tests on both Linux and Windows exercise full protocol logic deterministically without sockets.
- **Global Connection Config:**
  - `SUPPORTED_STORAGE_ROOTS = ("/mnt/ext1", "/data", "/mnt/ext0", "/mnt/usb0")` (ordered NVMe expansion first, internal `/data` second, secondary/USB mounts next).
  - `PS5ConnectionConfig(host: str = "", port: int = 2121, storage_root: str = "auto", timeout: float = 20.0)`.
  - `load_ps5_config() -> PS5ConnectionConfig` and `save_ps5_config(cfg)` persist `ps5_ip`, `ps5_port`, and `ps5_storage` in `prefs.json` via `hub/catalog.py`.
- **`data_slug` Resolution:** Resolved in priority order: `port_config.get("data_slug")` → `port.data_slug` → `f"{port.id}-ps5"`.

### 4.2 Path Allowlist & `ProtectedSavePathError`
Every remote path constructed or targeted by `hub/ps5_ftp.py` passes `_validate_remote_path(path, ...)`:
1. Must be POSIX absolute (starts with `/`), contain zero `\`, zero NUL/control characters, and zero `.` or `..` path segments.
2. Must fall strictly inside one of the authorized roots for the active title:
   - `<storage>/homebrew/<TITLE_ID>`
   - `<storage>/homebrew/<TITLE_ID>.ffpkg`
   - `<storage>/<data_slug>`
   - `/user/appmeta/<TITLE_ID>`
   - `/data/<port_id>` (strictly read-only for log collection)
3. **Save Protection (`ProtectedSavePathError`):** Any write, overwrite, rename, or delete operation (`deploy_title`, `deploy_appmeta`, `upload_mod_folder`, `delete_remote_mod`, etc.) MUST raise `ProtectedSavePathError` if the normalized target path matches:
   - `<storage>/<data_slug>/saves` or any descendant
   - `<storage>/<data_slug>/user/save*`
   - `.../users.txt`

Only `import_saves()` is permitted to write inside `<storage>/<data_slug>/saves`, and ONLY after completing the mandatory pre-import backup step.

### 4.3 PS5 FTP Quirks & Deployment Operations
PS5 FTP servers exhibit two documented quirks handled centrally:
1. `SIZE <missing_file>` may return `213 0` instead of `550`. Treat `size is None or size <= 0` as missing/must-upload.
2. `DELE <path>` may raise `ftplib.error_reply` starting with `"226"` on success. Ignore `"226"` replies on `DELE`, and ignore `"550"` already-exists errors on `MKD`.

#### Public API Surface
- `probe_ps5_connection(cfg, *, ftp_factory=None) -> list[str]`: Connects, enters PASV, probes `SUPPORTED_STORAGE_ROOTS` via `CWD`/`NLST`, returns writable/present roots.
- `detect_installed_title(cfg, title_id: str, data_slug: str, *, ftp_factory=None) -> InstalledTitleStatus | None`: Scans `SUPPORTED_STORAGE_ROOTS` for `homebrew/<TITLE_ID>/eboot.bin`, `homebrew/<TITLE_ID>.ffpkg`, and `<data_slug>/saves`, returning installed storage root, deploy mode (`"loose"` | `"ffpkg"` | `"none"`), and `eboot.bin` size.
- `deploy_title(cfg, title_id, data_slug, title_dir: Path, *, fast_update: bool = False, include_appmeta: bool = True, progress_cb=None, ftp_factory=None) -> DeploySummary`:
  - **Full Loose Deploy (`fast_update=False`):** Uploads directory tree to `<storage>/homebrew/<TITLE_ID>/`. Skips unchanged files larger than `65536` bytes when remote `SIZE == local_size`, **never skipping** `eboot.bin`, `param.json`, `icon0.png`, `pic0.*`, `pic1.*`, `.ini` configs, `romfs.bin`, or `shader-cache.pack`. Uploads `sce_sys/param.json` **strictly LAST** so PS5 ShellUI never registers an incomplete title. If `include_appmeta=True`, mirrors `sce_sys` artwork to `/user/appmeta/<TITLE_ID>/`.
  - **Fast Update (`fast_update=True`):** Uploads `eboot.bin`, `libc.prx` (if present), `sce_sys/` (with `param.json` last), `.ini` files, and `appmeta` mirror, skipping large unchanged assets (`romfs.bin`, `shader-cache.pack`).
- `deploy_ffpkg(cfg, title_id, ffpkg_path: Path, *, progress_cb=None, ftp_factory=None) -> DeploySummary`: Uploads `<TITLE_ID>.ffpkg` to `<storage>/homebrew/<TITLE_ID>.ffpkg`.
- `deploy_appmeta(cfg, title_id, artwork_dir: Path, *, storage_root: str | None = None, progress_cb=None, ftp_factory=None) -> list[str]`:
  - Mirrors artwork to BOTH `<storage>/homebrew/<TITLE_ID>/sce_sys/` AND `/user/appmeta/<TITLE_ID>/`.
  - **Stale DDS/PNG Mutual-Exclusion Rule:** PS5 ShellUI prioritizes `.dds` over `.png` if both exist. When uploading Hub-generated PNGs (`icon0.png`, `pic0.png`, `pic1.png`), `deploy_appmeta` explicitly deletes any existing `pic0.dds` and `pic1.dds` in both target directories. Conversely, when uploading a built `sce_sys/` that supplies `pic0.dds`/`pic1.dds`, it uploads `icon0.png` + `pic0.dds` + `pic1.dds` and deletes stale `pic0.png` and `pic1.png`.
- `list_save_profiles(cfg, data_slug, *, ftp_factory=None) -> list[SaveProfileInfo]`: Enumerates profiles under `<storage>/<data_slug>/saves/` with file counts and byte totals.
- `export_saves(cfg, data_slug, dest_path: Path, *, profile: str | None = None, progress_cb=None, ftp_factory=None) -> dict[str, Any]`: Read-only recursive download into either a directory or a timestamped `.zip` (written atomically via `.zip.tmp` → `os.replace`).
- `import_saves(cfg, data_slug, src_path: Path, *, profile: str = "default", backup_dir: Path | None = None, progress_cb=None, ftp_factory=None) -> dict[str, Any]`:
  1. Validates `src_path` (if `.zip`, enforces Zip-Slip protection: rejects `..` segments, leading `/` or `\`, drive letters, NUL bytes, and symlink mode bits `0o120000`).
  2. Executes **mandatory pre-import backup**: calls `export_saves()` for existing remote saves under `<storage>/<data_slug>/saves/<profile>` (or root) into `backup_dir` (default `data_home() / "save_backups" / data_slug / <timestamp>.zip`). Aborts import if backup fails when remote saves exist.
  3. Uploads validated save files into `<storage>/<data_slug>/saves/<profile>`.
- `pull_ps5_logs(cfg, title_id, data_slug, port_id, dest_dir: Path, *, progress_cb=None, ftp_factory=None) -> list[RemoteLogFile]`:
  - Scans `<storage>/<data_slug>/logs`, `<storage>/<data_slug>`, `<storage>/homebrew/<TITLE_ID>`, and `/data/<port_id>` across detected storage roots for `.log` and `.txt` files.
  - Enforces a **16 MiB (`16 * 1024 * 1024` bytes) per-file safety cap**; oversized files are skipped with a warning entry rather than exhausting memory.
  - Downloads logs into a timestamped subdirectory under `dest_dir` and returns `RemoteLogFile` records with local paths and UTF-8 preview text.
- `list_remote_mods(cfg, data_slug, *, ftp_factory=None)`, `upload_mod_folder(cfg, data_slug, local_mod_dir: Path, mod_name: str, *, progress_cb=None, ftp_factory=None)`, `delete_remote_mod(cfg, data_slug, mod_name: str, *, ftp_factory=None)`: Confined strictly to `<storage>/<data_slug>/mods/` and subject to `ProtectedSavePathError`.

---

## 5. Single-Image Unified Artwork (`hub/artwork.py`)

### 5.1 Design Rules
- **Single Cover Image Input Only:** Accepts `cover_image: Path` with `CoverFrameOptions(fit_mode: Literal["cover", "contain"] = "cover", zoom: float = 1.0, offset_x: float = 0.0, offset_y: float = 0.0)`. There is **no** secondary/transparent logo image input anywhere in the API or UI.
- **24-bit RGB Enforcement:** PS5 ShellUI rejects 32-bit RGBA `icon0.png` and falls back to a blue-bars placeholder. Every output PNG is converted via `canvas.convert("RGB")` and saved with `format="PNG", optimize=True`.
- **Exact Output Targets (`ARTWORK_SPECS`):**
  - `icon0.png`: `(512, 512)` — applies a subtle `1.06x` center framing boost matching `fefw`'s proven PS5 icon crop.
  - `pic0.png`: `(1920, 1080)`
  - `pic1.png`: `(1920, 1080)`
- **Framing & Resampling:**
  - Uses `Image.Resampling.LANCZOS`.
  - Clamps `zoom` to `[1.0, 3.0]` and `offset_x`/`offset_y` to `[-1.0, 1.0]`.
  - `cover` mode scales to fill target dimensions (multiplied by `zoom`), shifting within available overflow according to `offset_x`/`offset_y`.
  - `contain` mode constructs a full-bleed background scaled to cover the target canvas, blurred with `ImageFilter.GaussianBlur(radius=24)` and darkened slightly (`0.55` brightness), then composites the sharp foreground image scaled to fit within target dimensions (`* zoom`, clamped) centered with offset.

### 5.2 Staging, Preview & Live Card Synchronization
- `staged_artwork_dir(port_id: str) -> Path`: Returns `data_home() / "artwork" / port_id`.
- `generate_unified_artwork(port_id: str, cover_image: Path, *, options: CoverFrameOptions | None = None, out_dir: Path | None = None, also_mirror_sce_sys: Path | None = None, update_hub_cover: bool = True) -> dict[str, Path]`:
  - Writes `icon0.png`, `pic0.png`, `pic1.png` atomically (`.tmp` in target directory → `os.replace`).
  - If `also_mirror_sce_sys` is provided and exists, copies the three PNGs there atomically.
  - If `update_hub_cover=True`, invokes `set_custom_cover(port_id, cover_image)`.
- `render_preview_pixmap(cover_image: Path, target_size: tuple[int, int], *, options: CoverFrameOptions | None = None, icon_boost: bool = False) -> bytes`: Renders in-memory PNG bytes for instant Artwork tab previews without touching disk.
- **Live Hub Synchronization:**
  - `TiltCardWidget` exposes a public `reload_cover() -> None` method (calling existing `_reload_cover()`).
  - When Artwork tab applies a cover (or user sets/resets cover on a card), `GameWorkspaceWidget.cover_updated(port_id)` / `TiltCardWidget.cover_changed(port_id)` triggers `PS5RecompHubWindow._on_port_cover_changed(port_id)`, which refreshes:
    1. The matching card in `self._carousel` (`card_for_port(port_id).reload_cover()`),
    2. All matching cards in `self._grid_cards` (`gc.reload_cover()`), and
    3. The active `GameWorkspaceWidget` preview if open on `port_id`.

---

## 6. Conditional `Mods` Tab & Mod Manager (`hub/mods.py`, `hub/catalog.py`)

### 6.1 Backwards-Compatible `PortEntry` & Capability Detection
Live `cloudiny.github.io/data/ports.json` does not yet emit mod metadata fields. `PortEntry` in `hub/catalog.py` adds optional defaulted fields:
- `data_slug: str = ""`
- `gamebanana_game_id: int = 0`
- `supports_mods: bool | None = None`

`port_supports_mods(port: PortEntry, port_config: dict[str, Any] | None = None) -> bool` evaluates in strict order:
1. If `port_config` has an explicit boolean `"supports_mods"`, return `bool(port_config["supports_mods"])`.
2. If `port_config` has `int(port_config.get("gamebanana_game_id") or 0) > 0`, return `True`.
3. If `port.supports_mods is not None`, return `bool(port.supports_mods)`.
4. If `port.gamebanana_game_id > 0` or `resolve_gamebanana_game_id(port, port_config) > 0`, return `True`.
5. If `"mods"` or `"gamebanana"` is in `{b.lower() for b in port.badges}`, return `True`.
6. Otherwise return `False`.

`resolve_gamebanana_game_id(port: PortEntry, port_config: dict[str, Any] | None = None) -> int` checks `port_config`, then `port.gamebanana_game_id`, then built-in fallback map `{"bayo2": 6745, "bayo3": 17404, "totk": 7617}` (returning `0` otherwise).

### 6.2 Conditional Tab Visibility & `hub/mods.py`
- For ports where `port_supports_mods(...)` is `False` (`xc3n2`, `fefw`, `eow`, `hwai`, `orbitals`, `dkb`), `ConsoleTabBar.set_tab_visible("mods", False)` hides the `Mods` tab completely and `[L1]`/`[R1]` tab cycling skips it cleanly.
- When visible (`bayo2`, `bayo3`, `totk`), `hub/mods.py` provides:
  - **Safety Validation:** Rejects Zip-Slip entries (`..`, absolute paths, symlinks) and rejects Switch ExeFS/ReShade payloads (`exefs/`, `main.npdm`, `subsdk*`, `.pchtxt`, `.ips`, `dxgi.dll`, `ReShade.ini`) that cannot run on PS5 static recompilations, surfacing a clear error explaining why RomFS-only mods are required.
  - **Local Staging:** `stage_local_mod(src_path: Path, port_id: str, mod_name: str | None = None) -> Path` stages folders or `.zip` archives into `data_home() / "mods" / port_id / <mod_name>`. For `.7z` archives on Windows, delegates extraction to WSL2 `7z` via `ensure_wsl_7zip()` (or `shutil.which("7z")` on Linux); if unavailable, raises an actionable error telling the user to install/extract to `.zip` or folder.
  - **GameBanana API v11 (Pure Stdlib `urllib`):** `fetch_mods_page(game_id, page=1, search="")`, `fetch_mod_detail(mod_id)`, and `download_and_stage_mod(port_id, mod_info, progress_cb=None)`.
  - **Remote PS5 Sync:** Delegates listing, uploading, and deleting under `<storage>/<data_slug>/mods/` to `hub/ps5_ftp.py`.

---

## 7. Console Fullscreen UX (`hub/console_ui.py`, `hub/game_workspace.py`, `hub/gui.py`)

### 7.1 Windowing, CLI Flags & Lifecycle Guards
- `PS5RecompHubWindow.__init__(offline_preview=False)` retains its `1320×820` default windowed geometry so offscreen Qt tests are never distorted.
- `launch_hub(argv=None, *, offline_preview=False)` parses `--windowed` and `--fullscreen` (passing unrecognized Qt arguments through to `QApplication`):
  - `--fullscreen` forces `win.showFullScreen()`.
  - `--windowed` forces `win.show()`.
  - When neither flag is passed, honors `load_prefs().get("start_fullscreen", False)`.
- Header controls on both Home view and Workspace include `⛶` (toggles fullscreen/normal, bound to `F11`) and `✕` (calls `win.close()`).
- `PS5RecompHubWindow.closeEvent(event)` checks BOTH `self._active_worker` AND `self._workspace.is_busy()`. If a build, deploy, or save transfer is running, it prompts the user to confirm cancellation (`EngineBuildWorker.request_cancel`) or ignores the close event until cleanly stopped.

### 7.2 Console Design Primitives (`hub/console_ui.py`)
All custom widgets use pure PyQt6 `QPainter` (no external SVG/icon dependencies):
- **`DualSenseIcon` & `ConsoleHintBar(QWidget)`:** Renders crisp vector PlayStation symbols:
  - `✕` Cross (`#7cb8ff`)
  - `○` Circle (`#ff7c7c`)
  - `△` Triangle (`#6be3b0`)
  - `□` Square (`#e0a3ff`)
  - `L1` / `R1` shoulder pill badges
  - `set_hints(hints: list[tuple[str, str]])` updates dynamically per screen and active tab (e.g. Home Carousel: `[("✕", "Open Workspace"), ("△", "Grid / Carousel"), ("□", "Pick Cover"), ("○", "Close")]`; Workspace Build tab: `[("✕", "Build PS5"), ("□", "Deploy FTP"), ("L1/R1", "Switch Tab"), ("○", "Back Home")]`).
- **`ConsoleTabBar(QWidget)`:** Renders `[L1]` badge, tab pills (`Build & Deploy`, `Mods`* , `Saves & Logs`, `Artwork`, `Settings`), and `[R1]` badge with dynamic per-game accent underline. Exposes `set_tab_visible(key, visible)`, `cycle_tab(delta)`, and `current_key()`. Cycling skips any hidden tab.
- **`SixStageProgressBar(QWidget)`:** Horizontal 6-node pipeline (`1. Engine` → `2. Dump` → `3. Build` → `4. Shaders` → `5. Pack` → `6. Deploy`) with per-game dynamic accent glow, smooth pulse animation (`QVariantAnimation` / `QTimer`) strictly when active (**0% CPU timer stopped when idle/complete/cancelled/failed**), percentage badge, status text, and `Cancel` trigger.

### 7.3 `GameWorkspaceWidget` (`hub/game_workspace.py`)
- **Top Navigation Bar:** `← Home` · Game badge (`TITLE_ID` + game name) · `ConsoleTabBar` · `Classic Builder ↗` (invokes existing `LaunchPortWorker` → `_on_ready_to_spawn`) · `⛶` Fullscreen · `✕` Close.
- **Per-Game Dynamic Accent Backdrop:** Uses `port.accent` and `port.accent2` for ambient radial glow, active tab underline, and `SixStageProgressBar` node highlights.
- **5 Workspace Tabs:**
  1. **Build & Deploy:** Already-decrypted game dump folder picker (`exefs/` + `romfs/` — zero encrypted packages or keys), output root selector, resolution / FPS / FrameGen / HUD / prompts / shaders / `.ffpkg` / `eboot_only` options, `Auto-Deploy to PS5 after Build` checkbox, `SixStageProgressBar`, collapsible live build log, action buttons (`Build PS5`, `Cancel`, `Deploy to PS5 (FTP)`, `Fast Update eboot.bin`, `Deploy .ffpkg`), and live detected PS5 installation badge.
  2. **Mods (Conditional):** Shown only when `port_supports_mods(port, port_config)` is `True`. Local mod picker/uploader, installed PS5 mod list with delete, and GameBanana search/browse/install panel (when `gamebanana_game_id > 0`).
  3. **Saves & Logs:** Remote save profile table, `Export Save (.zip)` / `Export Folder`, `Import Save (Auto-Backup)`, `Pull PS5 Logs`, in-app log viewer, and `Open Logs Folder`.
  4. **Artwork:** Single cover image picker (**no logo prompt**), `Cover` vs `Contain (Blurred)` toggle, Zoom (`1.0–3.0`) / Offset X (`-1.0–1.0`) / Offset Y (`-1.0–1.0`) sliders, live side-by-side `512×512 PS5 Icon` + `16:9 PS5 Home Hero` preview, `Generate & Apply to Hub`, and `Push Artwork to PS5 (appmeta)`.
  5. **Settings:** Global PS5 FTP IP, Port (`2121`), Storage Drive (`auto`, `/mnt/ext1`, `/data`, `/mnt/ext0`, `/mnt/usb0`), `Test Connection & Detect Drives`, `Start in Fullscreen` toggle, Default Output Root, and Runtime/SDK status + repair action.
- **Keyboard Shortcuts inside Workspace:** `Esc` → Back to Home (when no line-edit/modal dialog holds focus), `Q` / `Ctrl+PgUp` → `[L1]` previous visible tab, `E` / `Ctrl+PgDn` → `[R1]` next visible tab, `F11` → Fullscreen toggle.

---

## 8. Error Handling & Edge Cases

- **FTP Failures & Partial Transfers:** All FTP operations surface human-readable connection/authentication/permission messages without crashing the UI thread; save export writes `.zip.tmp` → `os.replace` atomically; save import aborts if pre-import backup fails when existing remote saves are detected.
- **Zip-Slip & Unsafe Paths:** Both `ps5_ftp.import_saves()` and `mods.stage_local_mod()` inspect archive member names and external attributes before extraction/upload, rejecting `..`, leading `/` or `\`, drive letters, NUL bytes, and symlink mode bits.
- **Missing `totk` Non-Interactive Layout:** When `totk` CLI exits with an interactive prompt error or unsupported layout, `EngineBuildWorker` surfaces a clear message directing the user to `Classic Builder ↗`.
- **Windowed/Offscreen Safety:** All background `QThread` workers disconnect/interrupt cleanly on workspace exit or `closeEvent`; idle `SixStageProgressBar` stops its animation timer immediately so offscreen tests never hang or burn CPU.
- **Windows Embedded Python Compatibility:** Zero top-level POSIX imports (`fcntl`, `os.killpg`) and zero `chmod` executable-bit assumptions.

---

## 9. Cross-Platform Verification Strategy

### 9.1 Test Isolation Rules (Mandatory for All New & Existing Tests)
- Every test touching `prefs.json`, artwork staging, mod staging, or AppImage caches MUST isolate ALL THREE environment variables via `monkeypatch`: `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `LOCALAPPDATA`.
- GUI tests must set `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")` before importing/instantiating `QApplication`.
- No hardcoded `/tmp` or `/home` paths (use `tmp_path` exclusively).

### 9.2 Test Suites
1. **`tests/test_artwork.py`:**
   - Single-image generation produces 24-bit RGB (`mode == "RGB"`, no alpha channel) PNGs at exact `(512, 512)` (`icon0.png`) and `(1920, 1080)` (`pic0.png`, `pic1.png`).
   - Tests `cover` and `contain` (blurred backdrop) modes, zoom/pan clamping, atomic writes, `set_custom_cover()` update, and `TiltCardWidget.reload_cover()` synchronization across Carousel and Grid.
2. **`tests/test_ps5_ftp.py`:**
   - Mock `ftp_factory` verifying mandatory `set_pasv(True)`, storage probe order (`/mnt/ext1` → `/data` → `/mnt/ext0` → `/mnt/usb0`), `SIZE=0` missing-file handling, `226` tolerance on `DELE`, `sce_sys/param.json` strictly LAST on full deploy, `fast_update` file selection, `deploy_appmeta` dual-mirror + stale `.dds`/`.png` deletion, `ProtectedSavePathError` enforcement on all non-save writes/deletes, `export_saves` atomic `.zip`, `import_saves` mandatory pre-import backup + Zip-Slip rejection, `pull_ps5_logs` path coverage + 16 MiB cap, and remote mod list/upload/delete.
3. **`tests/test_engine_runner.py`:**
   - Normalized option synthesis and bridge dispatch for Family A (`fefw`), Family B (`orbitals`), and Family C (`totk`), including custom cover pass-through (`cover_image`, `logo_image=None`).
   - Native Linux `--appimage-extract` caching (`extract_appimage_linux`), `hub_linux` invocation without `wslpath`, process-group cancellation (`SIGTERM`/`SIGKILL` mock/live check), and 6-stage `classify_build_stage()` mapping.
4. **`tests/test_mods.py`:**
   - `port_supports_mods()` across all 9 ports (hidden for `fefw`/`xc3n2`/`eow`/`hwai`/`orbitals`/`dkb`; visible for `bayo2`/`bayo3`/`totk`), Zip-Slip & ExeFS/ReShade rejection, and mocked GameBanana v11 API pagination/download.
5. **`tests/test_console_hub_gui.py`:**
   - Offscreen PyQt6 tests covering Home ↔ Workspace switching, conditional `Mods` tab visibility, `[L1]`/`[R1]` tab cycling skipping hidden tabs, `--windowed`/`--fullscreen` CLI flag parsing, `F11` toggle, `ConsoleHintBar` updates, `SixStageProgressBar` 0% idle timer stop, live cover sync between Artwork tab and Carousel/Grid `TiltCardWidget`s, and `closeEvent` guard when `self._workspace.is_busy()`.
6. **Regression & Auto-Update Gate (`tests/test_hub.py`, `tests/test_updater.py`):**
   - Existing suite passes 100%.
   - Core-update packaging check verifying `RUNTIME_ABI_VERSION == 2`, `__version__ == "0.3.0"`, and `build_core_update_zip()` packages all new `hub/*.py` modules and passes `apply_windows_core_update()` upgrade simulation from `v0.2.x` → `v0.3.0`.

### 9.3 Cross-Platform Execution Gates
- **Linux Gate:**
  `QT_QPA_PLATFORM=offscreen pytest -v -W error`
- **Windows 11 Gate (`win11-ps5`):**
  Run the full test suite via `ssh win11-ps5` using `C:\PS5RecompHub\runtime\python.exe` (via `python -m pytest` or unittest-compatible runner if `pytest` is not installed in the embedded runtime), plus verify `PS5RecompHub-v0.3.0-windows-core-update.zip` applies cleanly over an existing `v0.2.x` installation and launches `--windowed` / `--fullscreen` without rebuilding `PS5RecompHub.exe`.
