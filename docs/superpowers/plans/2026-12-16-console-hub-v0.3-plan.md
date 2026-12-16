# PS5RecompHub v0.3.0 Unified Console Hub Implementation Plan

**Goal:** Transform PS5RecompHub (`v0.2.1` → `v0.3.0`) on branch `feat/console-hub-v0.3` into a single-window Unified Console Hub supporting headless multi-family builds (Windows WSL2 + native Linux), save-safe PS5 FTP deployment/backup/logs, 1-image 24-bit RGB PS5 artwork composition, conditional mod management, and fullscreen DualSense-styled console UX while preserving `RUNTIME_ABI_VERSION = 2` 1-click auto-update compatibility.

**Architecture:** `PS5RecompHubWindow` (`hub/gui.py`) wraps the existing Home Carousel/Grid and the new `GameWorkspaceWidget` (`hub/game_workspace.py`) inside a root `QStackedWidget` (`_root_stack`), sharing pure-PyQt6 console primitives (`hub/console_ui.py`). Per-game operations delegate to four decoupled backend modules: `hub/artwork.py` (1-image Pillow RGB composer), `hub/ps5_ftp.py` (pure-stdlib PASV FTP client with save protection), `hub/engine_runner.py` + `hub/wsl_entry_bridge.py` + `hub/wsl_runtime.py` (6-stage headless runner normalizing Family A/B/C ports on WSL2 and native Linux), and `hub/mods.py` (conditional RomFS mod staging & GameBanana v11 browser).

```mermaid
flowchart TD
    Entry["hub/__main__.py & windows_hub_entry.py"] --> Gui["hub/gui.py (PS5RecompHubWindow._root_stack)"]
    Gui --> Home["Home View (_root_stack[0]: CarouselStage & Grid)"]
    Gui --> WS["hub/game_workspace.py (_root_stack[1]: GameWorkspaceWidget)"]

    WS --> UI["hub/console_ui.py (DualSenseIcon, ConsoleHintBar, ConsoleTabBar, SixStageProgressBar, PS5ConnectionDialog)"]
    WS --> Runner["hub/engine_runner.py (EngineBuildWorker)"]
    WS --> FTP["hub/ps5_ftp.py (Stdlib PASV FTP + Save Guard)"]
    WS --> Art["hub/artwork.py (1-Image 24-bit RGB Composer)"]
    WS --> Mods["hub/mods.py (Conditional Mod Manager)"]
    WS --> Classic["hub/launch_port.py (Classic Builder Fallback)"]

    Runner --> Runtime["hub/wsl_runtime.py (WSL2 & extract_appimage_linux)"]
    Runner --> Bridge["hub/wsl_entry_bridge.py (hub_entry / hub_supervisor / hub_linux)"]
    Runner --> FTP
    Runner --> Catalog["hub/catalog.py (PortEntry, prefs.json)"]

    Art --> Catalog
    FTP --> Catalog
    Mods --> Catalog
    Mods --> FTP
    Mods --> Runtime
    Classic --> Bridge
```

**Tech Stack:** Python 3.14 stdlib (`ftplib`, `urllib.request`, `zipfile`, `subprocess`, `threading`, `json`), PyQt6 6.12.1 (`QtCore`, `QtGui`, `QtWidgets`), Pillow 13.0.0 (`PIL.Image`, `ImageFilter`, `ImageEnhance`). Strictly zero new third-party dependencies (`scripts/windows_runtime.lock`).

**Spec:** `docs/superpowers/specs/2026-12-16-console-hub-v0.3-design.md`

**Tier:** Tier 3 Architectural

## Global Constraints
- **Dependency Budget:** Only Python 3.14 stdlib + PyQt6 6.12.1 + Pillow 13.0.0. No `requests`, `numpy`, `psutil`, or unconditional `PyQt6.QtWebEngineWidgets`.
- **Windows Embedded Python Safety:** Zero top-level POSIX-only imports (`fcntl`, `os.killpg`, `signal.SIGKILL`); guard POSIX process-group calls inside `if sys.platform != "win32":`.
- **Auto-Update ABI:** Keep `RUNTIME_ABI_VERSION = 2` in `hub/__init__.py` and keep all new Python modules under `hub/` so `build_core_update_zip()` and `v0.2.x`'s `apply_windows_core_update()` upgrade seamlessly.
- **Test Isolation:** Every test touching `prefs.json`, artwork/mod staging, or AppImage caches MUST monkeypatch `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `LOCALAPPDATA` to `tmp_path` subdirectories. GUI tests must set `QT_QPA_PLATFORM=offscreen`.
- **Disjoint Task Ownership:** Tasks 1 and 2 have zero overlapping files and can be implemented in parallel or sequentially.
- **Idle CPU:** All `QTimer` / `QVariantAnimation` loops (including `SixStageProgressBar`) must stop immediately when idle, complete, cancelled, or failed.

---

## Task Overview & Dependency DAG

| Task | Title | Owned Files | Depends On |
|---|---|---|---|
| **Task 1** | Core Version, Prefs & 1-Image Artwork | `hub/__init__.py`, `hub/catalog.py`, `hub/artwork.py`, `tests/test_artwork.py` | — |
| **Task 2** | Centralized Save-Safe PS5 FTP Client | `hub/ps5_ftp.py`, `tests/test_ps5_ftp.py` | — |
| **Task 3** | Unified Headless Engine Runner, Linux Extractor & Mods | `hub/wsl_runtime.py`, `hub/wsl_entry_bridge.py`, `hub/engine_runner.py`, `hub/mods.py`, `tests/test_engine_runner.py`, `tests/test_mods.py` | Task 1, Task 2 |
| **Task 4** | Console UI Primitives & Game Workspace | `hub/console_ui.py`, `hub/game_workspace.py`, `tests/test_console_ui.py` | Task 1, Task 2, Task 3 |
| **Task 5** | Main Window Integration, Fullscreen & Cross-View Sync | `hub/gui.py`, `tests/test_hub.py` | Task 4 |
| **Task 6** | Cross-Platform Linux + Windows Verification & Upgrade Proof | `tests/test_updater.py`, `scripts/make_windows_hub.py` | Task 5 |

---

## Task 1 — Core Version, Prefs & 1-Image Artwork

**Files:**
- Modify: `hub/__init__.py`
- Modify: `hub/catalog.py`
- Create: `hub/artwork.py`
- Create: `tests/test_artwork.py`

**Interfaces:**
- **Consumes:** `hub.data_home()`, `hub.config_home()`, `hub.catalog._PREFS_LOCK`, `hub.catalog.load_prefs()`, `hub.catalog.save_prefs()`, `hub.catalog.set_custom_cover()`
- **Produces:**
  - `hub.__version__ == "0.3.0"`, `hub.RUNTIME_ABI_VERSION == 2`
  - `hub.catalog.PortEntry` fields `data_slug: str = ""`, `gamebanana_game_id: int = 0`, `supports_mods: bool | None = None`
  - `hub.catalog` prefs helpers: `get_ps5_prefs()`, `set_ps5_prefs()`, `get_port_paths()`, `set_port_paths()`, `get_start_fullscreen()`, `set_start_fullscreen()`
  - `hub.artwork`: `ARTWORK_SPECS`, `CoverFrameOptions`, `staged_artwork_dir()`, `render_preview_pixmap()`, `generate_unified_artwork()`, `apply_port_cover()`

**Steps:**

- [ ] **Step 1 (RED): Write failing tests in `tests/test_artwork.py`**
  Test:
  1. `hub.__version__ == "0.3.0"` and `hub.RUNTIME_ABI_VERSION == 2`.
  2. `PortEntry.from_dict()` defaults `data_slug == ""`, `gamebanana_game_id == 0`, `supports_mods is None` when absent, and parses them when present.
  3. Atomic prefs round-trips (`set_ps5_prefs`/`get_ps5_prefs`, `set_port_paths`/`get_port_paths`, `set_start_fullscreen`/`get_start_fullscreen`) with `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `LOCALAPPDATA` isolated to `tmp_path` and zero leftover `*.tmp` files.
  4. `generate_unified_artwork("fefw", src_rgba_png, ...)` accepts an RGBA PNG with alpha transparency (single image only, no logo arg), generates `icon0.png` `(512, 512)`, `pic0.png` `(1920, 1080)`, `pic1.png` `(1920, 1080)` under `data_home() / "artwork" / "fefw"` all with `Image.mode == "RGB"` (24-bit RGB, no alpha), and mirrors to `also_mirror_sce_sys` when provided.
  5. `CoverFrameOptions(fit_mode="contain", zoom=9.0, offset_x=-5.0, offset_y=5.0)` clamps `zoom` to `[1.0, 3.0]` and offsets to `[-1.0, 1.0]`, produces blurred darkened full-bleed background, and `render_preview_pixmap()` returns valid PNG bytes without writing disk files.
  6. `apply_port_cover("fefw", src_png)` calls `set_custom_cover("fefw", src_png)` so `get_custom_cover("fefw") == src_png`.

  ```python
  # tests/test_artwork.py (excerpt of core assertions)
  from PIL import Image
  import hub
  from hub import catalog
  from hub.artwork import (
      ARTWORK_SPECS,
      CoverFrameOptions,
      apply_port_cover,
      generate_unified_artwork,
      render_preview_pixmap,
      staged_artwork_dir,
  )

  def test_version_and_prefs_helpers(tmp_path, monkeypatch):
      monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
      monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
      monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
      assert hub.__version__ == "0.3.0"
      assert hub.RUNTIME_ABI_VERSION == 2

      catalog.set_ps5_prefs(ip="192.168.1.55", port=2121, storage="/mnt/ext1")
      assert catalog.get_ps5_prefs() == {"ps5_ip": "192.168.1.55", "ps5_port": 2121, "ps5_storage": "/mnt/ext1"}

      catalog.set_port_paths("fefw", dump_path="/dumps/fefw", out_root="/out/fefw")
      assert catalog.get_port_paths("fefw") == {
          "dump_path": "/dumps/fefw",
          "out_root": "/out/fefw",
      }
      catalog.set_start_fullscreen(True)
      assert catalog.get_start_fullscreen() is True
      assert list(catalog.prefs_path().parent.glob("*.tmp")) == []
  ```

- [ ] **Step 2 (RED Verify): Run `pytest` and confirm failure**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_artwork.py
  ```
  Expected: FAIL (`ModuleNotFoundError: No module named 'hub.artwork'` / `AssertionError: '0.2.1' == '0.3.0'`).

- [ ] **Step 3 (GREEN): Implement `hub/__init__.py`, `hub/catalog.py`, and `hub/artwork.py`**
  1. In `hub/__init__.py`: set `__version__ = "0.3.0"` (keep `RUNTIME_ABI_VERSION = 2`).
  2. In `hub/catalog.py`:
     - Add `data_slug: str = ""`, `gamebanana_game_id: int = 0`, `supports_mods: bool | None = None` to `PortEntry` and parse them in `PortEntry.from_dict()` (preserving `None` when `supports_mods` is omitted).
     - Add `get_ps5_prefs() -> dict[str, Any]` (defaults `ps5_ip=""`, `ps5_port=2121`, `ps5_storage="auto"`), `set_ps5_prefs(*, ip: str | None = None, port: int | None = None, storage: str | None = None) -> None`.
     - Add `get_port_paths(port_id: str) -> dict[str, str]` and `set_port_paths(port_id: str, *, dump_path: str | None = None, out_root: str | None = None) -> None` updating `port_paths` dict via `load_prefs()`/`save_prefs()` under `_PREFS_LOCK` (add a helper `_update_nested_pref` or read-modify-write under `_PREFS_LOCK` so concurrent calls cannot lose sibling port keys!). Note: make sure `set_port_paths`, `set_custom_cover`, and `record_cached_appimage` don't race; acquire `_PREFS_LOCK` or add an atomic `update_prefs(fn)` helper in `hub/catalog.py` using `_PREFS_LOCK` + `tempfile.mkstemp` + `os.replace`.
     - Add `get_start_fullscreen() -> bool` and `set_start_fullscreen(enabled: bool) -> None`.
  3. In `hub/artwork.py`:
     - Implement `ARTWORK_SPECS = {"icon0.png": (512, 512), "pic0.png": (1920, 1080), "pic1.png": (1920, 1080)}`.
     - Implement `CoverFrameOptions(fit_mode: Literal["cover", "contain"] = "cover", zoom: float = 1.0, offset_x: float = 0.0, offset_y: float = 0.0)` with `clamped()` method clamping `zoom` to `[1.0, 3.0]` and `offset_x`/`offset_y` to `[-1.0, 1.0]`.
     - Implement `_compose_frame(img: Image.Image, target_size: tuple[int, int], options: CoverFrameOptions, *, icon_boost: bool = False) -> Image.Image`:
       - Convert source to `"RGB"` (compositing any RGBA over `(8, 12, 20)` dark obsidian so transparent PNGs never leave artifacts).
       - `effective_zoom = opts.zoom * (1.06 if icon_boost else 1.0)`.
       - `cover` mode: scale `max(tw / sw, th / sh) * effective_zoom`, resize with `Image.Resampling.LANCZOS`, crop centered shifted by `offset_x`/`offset_y` within overflow bounds.
       - `contain` mode: build full-bleed background scaled to cover `(tw, th)`, `GaussianBlur(radius=24)`, `ImageEnhance.Brightness(bg).enhance(0.55)`; scale foreground to fit `min(tw / sw, th / sh) * opts.zoom` (`LANCZOS`), paste centered shifted by `(offset_x, offset_y)` clamped to canvas.
       - Always return `canvas.convert("RGB")`.
     - Implement `staged_artwork_dir(port_id: str) -> Path` (`data_home() / "artwork" / port_id`).
     - Implement `render_preview_pixmap(cover_image: Path, target_size: tuple[int, int], *, options: CoverFrameOptions | None = None, icon_boost: bool = False) -> bytes` returning PNG bytes.
     - Implement `generate_unified_artwork(port_id: str, cover_image: Path, *, options: CoverFrameOptions | None = None, out_dir: Path | None = None, also_mirror_sce_sys: Path | None = None, update_hub_cover: bool = True) -> dict[str, Path]` writing `icon0.png`, `pic0.png`, `pic1.png` atomically via `.tmp` + `os.replace`, mirroring to `also_mirror_sce_sys` if provided and existing, and calling `set_custom_cover(port_id, cover_image)` when `update_hub_cover=True`.
     - Implement `apply_port_cover(port_id: str, cover_image: Path, *, options: CoverFrameOptions | None = None, also_mirror_sce_sys: Path | None = None) -> dict[str, Path]` delegating to `generate_unified_artwork(..., update_hub_cover=True)`.

- [ ] **Step 4 (GREEN Verify): Run `tests/test_artwork.py` and `tests/test_hub.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error tests/test_artwork.py tests/test_hub.py
  ```
  Expected: PASS (0 warnings, 0 errors).

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add hub/__init__.py hub/catalog.py hub/artwork.py tests/test_artwork.py
  git commit -m "feat(core): bump v0.3.0, extend prefs helpers, add 1-image PS5 artwork composer"
  ```

---

## Task 2 — Centralized Save-Safe PS5 FTP Client

**Files:**
- Create: `hub/ps5_ftp.py`
- Create: `tests/test_ps5_ftp.py`

**Interfaces:**
- **Consumes:** `hub.data_home()`, `hub.catalog.PortEntry`, `hub.catalog.load_prefs()`, `hub.catalog.save_prefs()`
- **Produces (`hub/ps5_ftp.py`):**
  - `SUPPORTED_STORAGE_ROOTS = ("/mnt/ext1", "/data", "/mnt/ext0", "/mnt/usb0")`
  - `MAX_REMOTE_LOG_BYTES = 16 * 1024 * 1024`
  - `ProtectedSavePathError(PermissionError)`
  - Dataclasses: `PS5ConnectionConfig`, `InstalledTitleStatus`, `DeploySummary`, `SaveProfileInfo`, `RemoteLogFile`
  - Config/slug helpers: `load_ps5_config()`, `save_ps5_config()`, `resolve_data_slug()`
  - Path validator: `_validate_remote_path()`
  - FTP operations (all accepting `ftp_factory: Callable[[], ftplib.FTP] | None = None`): `probe_ps5_connection()`, `detect_installed_title()`, `deploy_title()`, `deploy_ffpkg()`, `deploy_appmeta()`, `list_save_profiles()`, `export_saves()`, `import_saves()`, `pull_ps5_logs()`, `list_remote_mods()`, `upload_mod_folder()`, `delete_remote_mod()`

**Steps:**

- [ ] **Step 1 (RED): Write failing tests with a real in-process passive FTP server in `tests/test_ps5_ftp.py`**
  Build a pure-stdlib in-process RFC 959 passive FTP server (`_LocalTestFTPServer` using `socketserver.ThreadingTCPServer` on `127.0.0.1:0` with a virtual filesystem tree backing `USER`, `PASS`, `TYPE`, `PASV`, `PWD`, `CWD`, `MKD`, `LIST`, `NLST`, `SIZE`, `RETR`, `STOR`, `DELE`, `RMD`, `QUIT`, recording command order, PASV usage, and optionally emulating PS5 quirks: `SIZE` returning `213 0` for missing files and `DELE` returning `226 Delete successful` or raising `226` reply). Zero mocks — tests real `ftplib.FTP` sockets identically on Linux and Windows!
  Test:
  1. `probe_ps5_connection()` enters PASV (`"PASV"` recorded) and probes `/mnt/ext1`, `/data`, `/mnt/ext0`, `/mnt/usb0` in exact priority order; `detect_installed_title()` finds `homebrew/<TITLE_ID>/eboot.bin` (`mode="loose"`) vs `homebrew/<TITLE_ID>.ffpkg` (`mode="ffpkg"`).
  2. `deploy_title(fast_update=False)` uploads `sce_sys/param.json` **strictly LAST** in the `STOR` command log; skips unchanged files `> 65536` bytes except `eboot.bin`, `param.json`, `icon0.png`, `pic0.*`, `pic1.*`, `.ini`, `romfs.bin`, `shader-cache.pack`; handles `SIZE` returning `213 0` as missing/must-upload.
  3. `deploy_title(fast_update=True)` uploads `eboot.bin`, `libc.prx`, `sce_sys/*` (`param.json` last), `.ini`, and `appmeta`, skipping `romfs.bin` and `shader-cache.pack`.
  4. `deploy_appmeta()` mirrors PNGs to BOTH `<storage>/homebrew/<TITLE_ID>/sce_sys/` AND `/user/appmeta/<TITLE_ID>/`, deleting stale `pic0.dds`/`pic1.dds` (tolerating `226` reply on `DELE`); conversely, when deploying `.dds` artwork, deletes stale `pic0.png`/`pic1.png`.
  5. `_validate_remote_path()` and all non-import write/delete APIs raise `ProtectedSavePathError` for `<storage>/<data_slug>/saves`, `<storage>/<data_slug>/saves/default/save.dat`, `<storage>/<data_slug>/user/save0`, `.../users.txt`, and reject `..`, `\`, NUL bytes, or out-of-allowlist paths.
  6. `export_saves()` writes an atomic `.zip` (no `.zip.tmp` leftover); `import_saves()` executes mandatory pre-import backup (`backup_dir`), aborts if backup fails when remote saves exist, and rejects Zip-Slip entries (`../evil`, `/abs`, symlink `0o120000`).
  7. `pull_ps5_logs()` scans `<storage>/<data_slug>/logs`, `<storage>/<data_slug>`, `<storage>/homebrew/<TITLE_ID>`, `/data/<port_id>`, skips files `> 16 MiB` with a warning entry, and returns `RemoteLogFile` records with UTF-8 preview.
  8. `list_remote_mods()`, `upload_mod_folder()`, `delete_remote_mod()` operate strictly under `<storage>/<data_slug>/mods/`.

- [ ] **Step 2 (RED Verify): Run `pytest` and confirm failure**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_ps5_ftp.py
  ```
  Expected: FAIL (`ModuleNotFoundError: No module named 'hub.ps5_ftp'`).

- [ ] **Step 3 (GREEN): Implement `hub/ps5_ftp.py`**
  - Implement pure-stdlib `ftplib.FTP` helper `_open_ftp(cfg, ftp_factory)` enforcing `ftp.set_pasv(True)` immediately after login (`anonymous` / empty user).
  - Implement `load_ps5_config()` and `save_ps5_config(cfg)` reading/writing `ps5_ip`, `ps5_port`, `ps5_storage` via `hub.catalog.load_prefs()` / `save_prefs()`.
  - Implement `resolve_data_slug(port, port_config=None)` returning `port_config.get("data_slug") or port.data_slug or f"{port.id}-ps5"`.
  - Implement `_validate_remote_path(path, *, title_id, data_slug, port_id, storage_roots, write=False, allow_save_write=False)` enforcing POSIX normalization, allowlist roots, and `ProtectedSavePathError` for `saves`, `user/save*`, `users.txt` whenever `write=True and not allow_save_write`.
  - Implement PS5 quirk wrappers: `_ftp_size` (treating `<= 0` as `None`), `_ftp_delete` (ignoring `ftplib.error_reply` starting with `"226"`), `_ftp_mkdir_p` (ignoring `"550"` already-exists), `_ftp_list_entries` (using `MLSD` fallback or `LIST` parsing + `NLST`).
  - Implement all public functions per spec §4.3: `probe_ps5_connection`, `detect_installed_title`, `deploy_title`, `deploy_ffpkg`, `deploy_appmeta`, `list_save_profiles`, `export_saves`, `import_saves`, `pull_ps5_logs`, `list_remote_mods`, `upload_mod_folder`, `delete_remote_mod`.

- [ ] **Step 4 (GREEN Verify): Run `tests/test_ps5_ftp.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error tests/test_ps5_ftp.py
  ```
  Expected: PASS (0 warnings, 0 errors).

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add hub/ps5_ftp.py tests/test_ps5_ftp.py
  git commit -m "feat(ftp): add centralized save-safe PS5 FTP client with real FTP server tests"
  ```

---

## Task 3 — Unified Headless Engine Runner, Linux Extractor & Conditional Mods

**Files:**
- Modify: `hub/wsl_runtime.py`
- Modify: `hub/wsl_entry_bridge.py`
- Create: `hub/engine_runner.py`
- Create: `hub/mods.py`
- Create: `tests/test_engine_runner.py`
- Create: `tests/test_mods.py`

**Interfaces:**
- **Consumes:** `hub.DISTRO`, `hub.MARKER`, `hub.MARKER_PATH`, `hub.SHARED_SDK_LINUX_DIR`, `hub.WSL_USER`, `hub.data_home()`, `hub.catalog.PortEntry`, `hub.catalog.get_custom_cover()`, `hub.catalog.cached_appimage_for()`, `hub.catalog.resolve_latest_appimage()`, `hub.catalog.download_appimage()`, `hub.wsl_runtime.*`, `hub.ps5_ftp.*`
- **Produces:**
  - `hub.wsl_runtime.extract_appimage_linux(appimage_path, *, progress=None) -> ExtractedAppImage`
  - `hub.wsl_entry_bridge`: `hub_entry`, `hub_supervisor`, `hub_linux` modes emitting `__HUB_PROGRESS__`, `__HUB_RESULT__`, `__HUB_CANCELLED__` (preserving `entry`/`supervisor` untouched)
  - `hub.engine_runner`: `BUILD_STAGES`, `BuildRequest`, `classify_build_stage()`, `normalize_port_options()`, `EngineBuildWorker(QThread)`, `EngineRunner = EngineBuildWorker`
  - `hub.mods`: `StagedMod`, `GameBananaMod`, `port_supports_mods()`, `resolve_gamebanana_game_id()`, `validate_mod_tree()`, `stage_local_mod()`, `list_staged_mods()`, `fetch_mods_page()`, `fetch_mod_detail()`, `download_and_stage_mod()`

**Steps:**

- [ ] **Step 1 (RED): Write failing tests in `tests/test_engine_runner.py` and `tests/test_mods.py`**
  In `tests/test_engine_runner.py`:
  1. `normalize_port_options()` produces Family A (`fefw`: `title_dir=<out>/PPSA99206-vulkan`, `game_dir`, `game_input`, `pack_ffpkg`, `eboot_only`), Family B (`orbitals`: `title_dir=<out>/PPSA99201`, `shader_cache_dir`, `game_input`, maps `action="ffpkg"` → `"build"` + `pack_ffpkg=True`), and Family C (`totk`: CLI args list) options, plus custom cover pass-through (`cover_image=str(cover)`, `logo_image=None`) when `get_custom_cover()` exists.
  2. `wsl_entry_bridge` `hub_entry` / `hub_supervisor` / `hub_linux` tested via subprocess against fake Family A, Family B (no `action=` param in `supervise()`), and Family C (`cli_args` signature + interactive prompt fail-fast pointing to `Classic Builder ↗`) `builder/` packages, verifying `__HUB_PROGRESS__`, `__HUB_RESULT__`, and `__HUB_CANCELLED__` JSON lines while legacy `entry`/`supervisor` behavior remains unchanged.
  3. `extract_appimage_linux()` extracts a fake executable AppImage script supporting `--appimage-extract` under `data_home() / "apps" / <cache_id>`, writes `meta.json`, and reuses cache on second call.
  4. `classify_build_stage()` maps all 6 stages (`0..5`: Engine, Dump, Build, Shaders, Pack, Deploy).
  5. `EngineBuildWorker` cancellation on Linux terminates process group cleanly without top-level POSIX imports (`os.killpg` only called inside `sys.platform != "win32"` guard) and Stage 6 auto-deploy calls `ps5_ftp.deploy_title` / `deploy_ffpkg`.

  In `tests/test_mods.py`:
  1. `port_supports_mods()` across all 9 catalog entries from `load_catalog(prefer_live=False)` (`True` for `bayo2`, `bayo3`, `totk`; `False` for `xc3n2`, `fefw`, `eow`, `hwai`, `orbitals`, `dkb`), plus `port_config` override priority.
  2. `resolve_gamebanana_game_id()` returns `6745`, `17404`, `7617` for `bayo2`/`bayo3`/`totk` and `0` for others.
  3. `stage_local_mod()` stages valid RomFS folders and `.zip` archives, rejects Zip-Slip (`..`, absolute, symlink), and rejects Switch ExeFS/ReShade payloads (`exefs/main`, `main.npdm`, `subsdk0`, `patch.pchtxt`, `code.ips`, `dxgi.dll`, `ReShade.ini`) with a RomFS-only explanation.
  4. `fetch_mods_page()`, `fetch_mod_detail()`, and `download_and_stage_mod()` work against a local threaded HTTP test server (`urllib` pure stdlib).

- [ ] **Step 2 (RED Verify): Run `pytest` and confirm failure**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_engine_runner.py tests/test_mods.py
  ```
  Expected: FAIL (`ModuleNotFoundError: No module named 'hub.engine_runner'` / `hub.mods`).

- [ ] **Step 3 (GREEN): Implement `extract_appimage_linux`, `wsl_entry_bridge.py` hub modes, `hub/engine_runner.py`, and `hub/mods.py`**
  1. `hub/wsl_runtime.py`: Add `extract_appimage_linux(appimage_path: Path, *, progress: ProgressCb | None = None) -> ExtractedAppImage`:
     - Uses `data_home() / "apps" / cache_id` and `meta.json` (`_EXTRACT_SCHEMA_VERSION`, `appimage_sha256`, `linux_project_root`, `slug`, `port_config`).
     - Copies/chmods `0o755` into staging dir, runs `[str(local_img), "--appimage-extract"]`, locates `usr/share/<slug>` (or `rglob("builder/__init__.py")`), atomically promotes to `dest / squashfs-root/...`, and returns `ExtractedAppImage(..., windows_project_root=Path(linux_project))`.
  2. `hub/wsl_entry_bridge.py`:
     - Keep `run_entry()`, `run_supervisor()`, and `entry`/`supervisor` branches in `main()` completely intact.
     - Add `hub_entry`, `hub_supervisor`, `hub_linux`:
       - Detect Family C via `"cli_args" in inspect.signature(wsl_entry.dispatch).parameters`. Translate options to CLI flags, stream stdout lines, classify progress into `__HUB_PROGRESS__`, detect interactive prompt requests (`input(` / `"Select "` / `"Enter number"`) and fail with explicit `"Classic Builder ↗"` guidance, and emit `__HUB_RESULT__`.
       - For Family A & B, inspect `inspect.signature(wsl_supervisor.supervise)` (passing `action=` only if supported), map `orbitals` `ffpkg` → `build` + `pack_ffpkg=True`, translate `wsl_backend.PROGRESS`, `wsl_backend.RESULT`, and `CANCELLED_PREFIX` into `__HUB_PROGRESS__`, `__HUB_RESULT__`, and `__HUB_CANCELLED__`.
       - In `hub_linux`, patch `platform.release` / WSL2 guards in-memory so `wsl_entry` / `wsl_backend` bypass `/etc/<slug>-builder-image` and `wslpath` checks and invoke `builder` directly on native Linux.
  3. `hub/engine_runner.py`:
     - Implement `BUILD_STAGES = ("Engine", "Dump", "Build", "Shaders", "Pack", "Deploy")`, `BuildRequest`, `classify_build_stage(pct, message)`, `normalize_port_options(...)`, and `EngineBuildWorker(QThread)` (aliased `EngineRunner = EngineBuildWorker`).
     - Zero top-level POSIX imports (`os.killpg`, `signal.SIGKILL` imported/used only inside `if sys.platform != "win32":`).
     - On `request_cancel(mode="keep"|"clean")`: write cancel sentinel file, on Linux send `os.killpg(proc.pid, signal.SIGTERM)` → wait 3s → `SIGKILL`, clean partial output if `mode == "clean"`, emit `cancelled(msg)`.
     - On `auto_deploy=True`: advance to stage 5 (`Deploy`) and invoke `ps5_ftp.deploy_ffpkg` or `ps5_ftp.deploy_title`.
  4. `hub/mods.py`:
     - Implement `port_supports_mods()`, `resolve_gamebanana_game_id()`, `validate_mod_tree()`, `stage_local_mod()` (folder, `.zip` with Zip-Slip check, `.7z` via `ensure_wsl_7zip` on Windows or `shutil.which("7z")` on Linux), `list_staged_mods()`, and pure-stdlib `urllib` GameBanana API v11 helpers (`fetch_mods_page`, `fetch_mod_detail`, `download_and_stage_mod`).

- [ ] **Step 4 (GREEN Verify): Run `tests/test_engine_runner.py` and `tests/test_mods.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error tests/test_engine_runner.py tests/test_mods.py
  ```
  Expected: PASS (0 warnings, 0 errors).

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add hub/wsl_runtime.py hub/wsl_entry_bridge.py hub/engine_runner.py hub/mods.py tests/test_engine_runner.py tests/test_mods.py
  git commit -m "feat(engine): add unified headless runner, Linux AppImage extractor, and mod manager"
  ```

---

## Task 4 — Console UI Primitives & Game Workspace

**Files:**
- Create: `hub/console_ui.py`
- Create: `hub/game_workspace.py`
- Create: `tests/test_console_ui.py`

**Interfaces:**
- **Consumes:** `hub.catalog.*`, `hub.artwork.*`, `hub.ps5_ftp.*`, `hub.engine_runner.*`, `hub.mods.*`, `hub.wsl_runtime.*`
- **Produces:**
  - `hub.console_ui`: `DualSenseIcon`, `ConsoleHintBar`, `ConsoleTabBar`, `SixStageProgressBar`, `StagedProgressWidget` (alias), `PS5ConnectionDialog`
  - `hub.game_workspace`: `GameWorkspaceWidget` (signals `back_requested`, `classic_builder_requested`, `cover_updated`, `fullscreen_toggle_requested`, `close_requested`, `ps5_config_changed`, `hints_changed`; methods `set_port()`, `set_ps5_config()`, `is_busy()`, `request_cancel_all()`, `current_tab_key()`)

**Steps:**

- [ ] **Step 1 (RED): Write failing offscreen PyQt6 tests in `tests/test_console_ui.py`**
  Test (`QT_QPA_PLATFORM=offscreen`):
  1. `DualSenseIcon` renders non-null pixmap for `"cross"`, `"circle"`, `"triangle"`, `"square"`, `"l1"`, `"r1"` using PlayStation colors (`#7cb8ff`, `#ff7c7c`, `#6be3b0`, `#e0a3ff`); `ConsoleHintBar.set_hints(...)` updates hint items cleanly.
  2. `ConsoleTabBar`: `set_tab_visible("mods", False)` hides the `Mods` tab and `cycle_tab(+1)` / `cycle_tab(-1)` skips hidden tabs cleanly.
  3. `SixStageProgressBar` (`StagedProgressWidget`): transitions through stages `0..5`, and when `reset()` / `set_complete()` / `set_cancelled()` / `set_failed()` is called, its internal pulse `QTimer.isActive()` is `False` (0% CPU idle guarantee).
  4. `PS5ConnectionDialog` loads/saves `PS5ConnectionConfig` and invokes connection probe callback.
  5. `GameWorkspaceWidget`:
     - When `set_port(fefw_port)` is called, `Mods` tab is hidden; when `set_port(bayo2_port)` is called, `Mods` tab is visible.
     - `Artwork` tab contains zero logo-image input controls, updates live 2:3 + 512×512 + 1920×1080 previews on cover selection, and emits `cover_updated(port_id)` when `Generate & Apply to Hub` runs.
     - `Q` / `Ctrl+PgUp` and `E` / `Ctrl+PgDn` cycle tabs, `Esc` emits `back_requested` (when no `QLineEdit` holds focus), and `Classic Builder ↗` button emits `classic_builder_requested(port)`.
     - `is_busy()` returns `True` when a build/FTP worker is active and `False` when idle.

- [ ] **Step 2 (RED Verify): Run `pytest` and confirm failure**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_console_ui.py
  ```
  Expected: FAIL (`ModuleNotFoundError: No module named 'hub.console_ui'`).

- [ ] **Step 3 (GREEN): Implement `hub/console_ui.py` and `hub/game_workspace.py`**
  1. `hub/console_ui.py`:
     - Implement `DualSenseIcon(QWidget)` painting crisp vector symbols (`✕` `#7cb8ff`, `○` `#ff7c7c`, `△` `#6be3b0`, `□` `#e0a3ff`, `L1`/`R1` pills) via `QPainter` with antialiasing.
     - Implement `ConsoleHintBar(QWidget)` with `set_hints(hints: list[tuple[str, str]])` + `hints()` accessor.
     - Implement `ConsoleTabBar(QWidget)` with `[L1]` badge, tab pills (`build`, `mods`, `saves`, `artwork`, `settings`), `[R1]` badge, `set_accent(accent, accent2)`, `set_tab_visible(key, visible)`, `set_current_tab(key)`, `cycle_tab(delta)`, `current_key()`, `tab_changed(str)`.
     - Implement `SixStageProgressBar(QWidget)` (`StagedProgressWidget = SixStageProgressBar`) rendering the 6 horizontal nodes (`1. Engine`..`6. Deploy`), percentage badge, status text, Cancel button (`cancel_requested` signal), and pulse `QTimer` strictly stopped whenever idle/complete/cancelled/failed.
     - Implement `PS5ConnectionDialog(QDialog)` with IP, Port (`2121`), Storage Drive combo (`auto`, `/mnt/ext1`, `/data`, `/mnt/ext0`, `/mnt/usb0`), `Test Connection & Detect Drives` (background `QThread` probe), and `Save`.
  2. `hub/game_workspace.py`:
     - Implement `GameWorkspaceWidget(QWidget)` with top nav bar (`← Home`, Title ID + game badge, `ConsoleTabBar`, `Classic Builder ↗`, `⛶`, `✕`), per-game accent radial backdrop, and the 5 tabs:
       - **Build & Deploy:** Decrypted game dump folder picker (`exefs/` + `romfs/` only — zero encrypted images or keys), output root picker, resolution/FPS/FrameGen/HUD/prompts/shaders/`.ffpkg`/`eboot_only` options, `Auto-Deploy to PS5 after Build`, `SixStageProgressBar`, Cancel button, collapsible log console, `Build PS5`, `Deploy to PS5 (FTP)`, `Fast Update eboot.bin`, `Deploy .ffpkg`, and live PS5 installed status badge.
       - **Mods (Conditional):** Visible only when `port_supports_mods(port, port_config)` is `True`. Local mod picker/stage/upload, remote PS5 mod list with delete, and GameBanana v11 search/browse/install when `gamebanana_game_id > 0`.
       - **Saves & Logs:** Remote save profile table, `Export Save (.zip)`, `Export Folder`, `Import Save (Auto-Backup)`, `Pull PS5 Logs`, in-app UTF-8 log viewer, `Open Logs Folder`.
       - **Artwork:** Single cover image picker (NO logo input), `Cover` vs `Contain (Blurred)` toggle, `Zoom` (`100–300` -> `1.0–3.0`), `Offset X`/`Y` (`-100..100` -> `-1.0..1.0`), live 2:3 card + `512×512 PS5 Icon` + `16:9 PS5 Home Hero` previews via `render_preview_pixmap()`, `Generate & Apply to Hub` (calling `apply_port_cover()` and emitting `cover_updated(port_id)`), and `Deploy Artwork to PS5` (calling `deploy_appmeta()`).
       - **Settings:** Global PS5 FTP IP/Port/Storage + `Test Connection & Detect Drives`, `Start in Fullscreen` toggle (`set_start_fullscreen`), Default Output Root, and Runtime/SDK status + repair action.
     - Implement `keyPressEvent` (`Esc`, `Q`/`Ctrl+PgUp`, `E`/`Ctrl+PgDn`, `F11`) and `is_busy()` / `request_cancel_all()`.

- [ ] **Step 4 (GREEN Verify): Run `tests/test_console_ui.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error tests/test_console_ui.py
  ```
  Expected: PASS (0 warnings, 0 errors).

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add hub/console_ui.py hub/game_workspace.py tests/test_console_ui.py
  git commit -m "feat(ui): add console DualSense primitives and 5-tab GameWorkspaceWidget"
  ```

---

## Task 5 — Main Window Integration, Fullscreen Console Mode & Cross-View Sync

**Files:**
- Modify: `hub/gui.py`
- Modify: `tests/test_hub.py`

**Interfaces:**
- **Consumes:** `hub.console_ui.*`, `hub.game_workspace.GameWorkspaceWidget`, `hub.ps5_ftp.load_ps5_config`, `hub.catalog.get_start_fullscreen`, `hub.catalog.set_start_fullscreen`
- **Produces:**
  - `TiltCardWidget.reload_cover() -> None`
  - `PS5RecompHubWindow._root_stack` (index 0: Home Carousel/Grid; index 1: `GameWorkspaceWidget`), `_workspace`, `_ps5_btn`, `_fullscreen_btn`, `_close_btn`, `_hint_bar`
  - `PS5RecompHubWindow._open_workspace(port)`, `_return_home()`, `_on_port_cover_changed(port_id)`, `_toggle_fullscreen()`
  - `hub.gui.launch_hub(argv=None, *, offline_preview=False)` supporting `--windowed` / `--fullscreen` / `start_fullscreen` pref

**Steps:**

- [ ] **Step 1 (RED): Add console hub integration tests to `tests/test_hub.py`**
  Append tests to `tests/test_hub.py` (leaving all existing tests untouched and passing!):
  1. `test_home_workspace_switching_and_live_cover_sync`:
     - Verify `win._root_stack.currentIndex() == 0` on startup, and all existing attributes (`_version_btn`, `_status_label`, `_info_strip`, `_video_preview`, `_carousel`, `_grid_cards`, `_active_worker`) exist.
     - Emit `launch_requested` on Carousel/Grid card (and press `Enter` on focused Carousel card) → transitions `_root_stack.currentIndex()` to `1` (`_workspace`).
     - Trigger `Classic Builder ↗` (`_workspace.classic_builder_requested`) → delegates to `_launch_port(port)`.
     - Call `apply_port_cover()` / `_on_port_cover_changed(port_id)` → updates `TiltCardWidget._cover_pixmap` in BOTH `_carousel.card_for_port(port_id)` AND matching `_grid_cards` via `reload_cover()`.
     - Trigger `← Home` / `Esc` → returns `_root_stack.currentIndex()` to `0`.
  2. `test_fullscreen_cli_flags_and_f11_toggle`:
     - Parse `--fullscreen`, `--windowed`, and `start_fullscreen` pref cleanly (`--windowed` overrides `start_fullscreen=True`; `--fullscreen` forces fullscreen; `F11` / `_fullscreen_btn` toggles fullscreen).
  3. `test_close_event_guards_active_workspace_transfer`:
     - Mock `win._workspace.is_busy()` returning `True` (with declined confirmation) → `win.close()` returns `False` (`event.ignore()`); when `False`, closes cleanly.

- [ ] **Step 2 (RED Verify): Run `pytest` on `tests/test_hub.py` and confirm new tests fail**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_hub.py -k "workspace or fullscreen or cover_sync"
  ```
  Expected: FAIL (`AttributeError: 'PS5RecompHubWindow' object has no attribute '_root_stack'`).

- [ ] **Step 3 (GREEN): Integrate `_root_stack`, header pills, `ConsoleHintBar`, `reload_cover()`, CLI flags, and `closeEvent` in `hub/gui.py`**
  1. In `TiltCardWidget`: add public `def reload_cover(self) -> None: self._reload_cover()`.
  2. In `PS5RecompHubWindow.__init__`:
     - Build `self._root_stack = QStackedWidget()` as central widget container:
       - Page 0 (`self._home_page`): holds the existing Home header (adding `self._ps5_btn`, `self._fullscreen_btn` `⛶`, `self._close_btn` `✕`), `hero_hdr`, `self._stack` (Carousel/Grid), `self._info_strip`, `self._dots_layout`, bottom status bar, and footer `self._hint_bar = ConsoleHintBar(self)`.
       - Page 1: `self._workspace = GameWorkspaceWidget(offline_preview=offline_preview, parent=self)`.
     - Wire Carousel `launch_requested` and Grid `clicked` / `launch_requested` and `Enter` key in Home to `self._open_workspace(port)`.
     - Wire `self._workspace.classic_builder_requested` to `self._launch_port(port)` (preserving `LaunchPortWorker` + `_on_ready_to_spawn` as `Classic Builder ↗`).
     - Wire `TiltCardWidget.cover_changed` (on both Carousel and Grid cards) and `self._workspace.cover_updated` to `self._on_port_cover_changed(port_id)` calling `reload_cover()` on Carousel + Grid cards and refreshing `self._workspace`.
     - Wire `self._ps5_btn` to open `PS5ConnectionDialog`, updating the global PS5 status pill (`● PS5 Connected` / `● Connect PS5`) and syncing `self._workspace.set_ps5_config(...)`.
     - Wire `F11` and `self._fullscreen_btn` and `self._workspace.fullscreen_toggle_requested` to `self._toggle_fullscreen()`.
     - Wire `self._workspace.close_requested` and `self._close_btn` to `self.close()`.
  3. Update `PS5RecompHubWindow.closeEvent(event)`: check BOTH `self._active_worker` AND `self._workspace.is_busy()`. If `_workspace.is_busy()`, prompt confirmation (or ignore when user cancels); if confirmed, call `self._workspace.request_cancel_all()` before proceeding.
  4. Update `launch_hub(argv=None, *, offline_preview=False)`: parse `--windowed` / `--fullscreen` with `argparse.ArgumentParser.parse_known_args` (forwarding unrecognized args to `QApplication`); call `win.showFullScreen()` if `--fullscreen` or (not `--windowed` and `get_start_fullscreen()`), else `win.show()`.

- [ ] **Step 4 (GREEN Verify): Run full `tests/test_hub.py` and `tests/test_console_ui.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error tests/test_hub.py tests/test_console_ui.py
  ```
  Expected: PASS (100% of existing + new GUI tests pass with 0 warnings).

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add hub/gui.py tests/test_hub.py
  git commit -m "feat(gui): integrate GameWorkspaceWidget, fullscreen console mode, and live cover sync"
  ```

---

## Task 6 — Cross-Platform Linux + Windows (`win11-ps5`) Verification & Upgrade Proof

**Files:**
- Modify: `tests/test_updater.py`
- Verify / Modify (if needed): `scripts/make_windows_hub.py`

**Interfaces:**
- **Consumes:** `hub.__version__`, `hub.RUNTIME_ABI_VERSION`, `hub.updater.apply_windows_core_update()`, `scripts.make_windows_hub.build_core_update_zip()`
- **Produces:**
  - Updated `tests/test_updater.py` asserting `hub.__version__ == "0.3.0"` and verifying `v0.2.1` → `v0.3.0` core-update packaging & upgrade simulation.
  - Verified Linux + Windows 11 (`win11-ps5`) test runs + offscreen visual captures.

**Steps:**

- [ ] **Step 1 (RED): Update version expectation and add `v0.2.1` → `v0.3.0` end-to-end upgrade test in `tests/test_updater.py`**
  1. Update `test_version_abi_and_dynamic_user_agents` in `tests/test_updater.py` to assert `hub.__version__ == "0.3.0"` and `hub.RUNTIME_ABI_VERSION == 2`.
  2. Add `test_v021_windows_install_upgrades_cleanly_to_v030_core_zip(tmp_path)`:
     - Call `build_core_update_zip(tmp_path / "PS5RecompHub-v0.3.0-windows-core-update.zip")`.
     - Inspect ZIP contents: assert `manifest.json` has `version == "0.3.0"` and `min_runtime_abi == 2`, and assert all new modules (`hub/artwork.py`, `hub/ps5_ftp.py`, `hub/engine_runner.py`, `hub/mods.py`, `hub/console_ui.py`, `hub/game_workspace.py`) are present while `wsl-rootfs.tar` and `ps5-kit-v1.tar.zst` are absent.
     - Create a simulated `v0.2.1` Windows install via `_make_fake_windows_install(tmp_path / "v021_win")` (setting `__version__ = "0.2.1"`).
     - Run `apply_windows_core_update(core_zip, install)` and verify `manifest["version"] == "0.3.0"`, all new `hub/*.py` modules exist in `install / "project" / "hub"`, `stale_old_module.py` is removed, and `runtime/pythonw.exe`, `wsl-rootfs.tar`, `ps5-kit-v1.tar.zst`, and `out/save.txt` are preserved untouched.

- [ ] **Step 2 (RED Verify): Run `tests/test_updater.py`**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v tests/test_updater.py
  ```
  Verify `build_core_update_zip` + `apply_windows_core_update` assertions execute cleanly (and inspect `scripts/make_windows_hub.py` if any new static assets or packaging filters need adjustment).

- [ ] **Step 3 (GREEN): Run the full Linux verification gate**
  ```bash
  QT_QPA_PLATFORM=offscreen pytest -v -W error
  ```
  Expected: 100% PASS across `test_artwork.py`, `test_ps5_ftp.py`, `test_engine_runner.py`, `test_mods.py`, `test_console_ui.py`, `test_hub.py`, `test_updater.py`.

- [ ] **Step 4 (GREEN): Run Windows 11 (`win11-ps5`) verification & offscreen visual renders**
  1. Build core-update ZIP on Linux:
     ```bash
     python3 scripts/make_windows_hub.py --core-only --out out/PS5RecompHub-v0.3.0-windows-core-update.zip
     ```
  2. Sync/apply or test on `win11-ps5` via `ssh win11-ps5` using `C:\PS5RecompHub\runtime\python.exe`:
     - Verify all `tests/*.py` pass under Windows embedded Python (`python.exe -m pytest -v -W error` or `unittest` runner if `pytest` isn't in `runtime`).
     - Render offscreen screenshots of Home Carousel, Home Grid, and Game Workspace tabs (`Build & Deploy`, `Mods`, `Saves & Logs`, `Artwork`, `Settings`) to confirm zero clipping, zero missing fonts/icons, and clean dark-obsidian + accent theming.
     - Verify `apply_windows_core_update()` upgrades a staged copy of `C:\PS5RecompHub` from `v0.2.x` to `v0.3.0` and launches `--windowed` / `--fullscreen` without rebuilding `PS5RecompHub.exe`.

- [ ] **Step 5: Atomic Commit**
  ```bash
  git add tests/test_updater.py scripts/make_windows_hub.py
  git commit -m "test(release): verify v0.2.1 to v0.3.0 core update and cross-platform gates"
  ```
