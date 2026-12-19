# PS5RecompHub — Port Engine Specification

This document describes how `PS5RecompHub` discovers, runs, updates, and deploys modular PS5 static recompilation engines on **Linux** and **Windows 10/11 (WSL2)**.

---

## 1. Architecture Overview

`PS5RecompHub` separates the desktop interface from per-game recompilation logic:

- **Hub Frontend (`PS5RecompHub`):** Manages the catalog, shared WSL2 runtime (`PS5RecompHub-v2`), shared PS5 SDK (`ps5-kit-v1`), build progress/cancellation, FTP deployment, artwork generation (512x512 `icon0.png` + 4K `DX10` `BC7_UNORM` `pic0.dds`/`pic1.dds`), mods, saves, and logs.
- **Port Engines (`*-linux-x64.AppImage`):** Self-contained headless Linux x64 packages containing only the game-specific lifter, runtime, shader tools, and build scripts (no per-port GUI or PyQt6 required).

---

## 2. Port Engine Package Layout

Each port release ships a Linux x64 `.AppImage` with a matching `.AppImage.sha256` sidecar. Inside the extracted SquashFS tree, `PS5RecompHub` locates the project root containing `builder/__init__.py`:

```text
squashfs-root/
└── usr/share/<port-slug>-ps5-recomp/
    ├── port_config.json          # Port metadata and capability flags
    ├── builder/
    │   ├── __init__.py           # Required package marker
    │   ├── cli.py                # Build pipeline entry point
    │   ├── wsl_entry.py          # Required: dispatch(action, options) or dispatch(cli_args)
    │   ├── wsl_supervisor.py     # Recommended: cancel-safe process-group supervisor
    │   └── wsl_backend.py        # PROGRESS / RESULT / CANCELLED line prefixes
    ├── scripts/                  # Packaging, shader translation, and helper scripts
    ├── ps5/                      # PS5 runtime libraries, linker scripts, templates
    └── <native x64 tools>        # Prebuilt lifters, translators, and shader tools
```

---

## 3. `port_config.json` Schema

```json
{
  "version": "0.1.0",
  "slug": "example",
  "title": "Example Title",
  "title_id": "PPSA99999",
  "data_slug": "example-ps5",
  "ini_name": "example.ini",
  "has_gui": false,
  "headless": true,
  "default_res": "2560x1440",
  "default_fps_cap": 60,
  "default_framegen": "off",
  "default_fps_hud": true,
  "default_hud_pos": "top_right",
  "supports_framegen": false,
  "supports_fps_hud": true,
  "supports_hud_position": true,
  "supports_mods": false,
  "gamebanana_game_id": 0
}
```

### Mandatory Defaults & Capability Resolution (Contract-Driven Build UI)

`PS5RecompHub` keeps the Build & Deploy tab clean by **hiding** Resolution, Target Hz, FrameGen, and FPS HUD / Position selectors and driving every build automatically from each port's contract defaults (`port_config.json` > catalog metadata `ports.json` / `local_ports.json` > built-in defaults). Players can adjust resolution, frame generation, and HUD overlay settings at any time from each port's **in-game PS5 menu** (and `.ini` file).

| Field | Type | Required | Behavior in `PS5RecompHub` |
|---|---|---|---|
| `has_gui` / `headless` | `bool` | Yes | Set `"has_gui": false`, `"headless": true` for headless engine AppImages. |
| `default_res` | `str` | **Yes** | Recommended initial PS5 output resolution (`"2560x1440"`, `"1920x1080"`, `"3840x2160"`, or `"1280x720"`). Alias: `default_resolution`. |
| `default_fps_cap` | `int` | **Yes** | Recommended initial FPS/Hz target (`60`, `30`, or `120`; e.g., `30` for UE5 titles running 30→60 FG2X). Alias: `default_hz`. |
| `default_framegen` | `str` | **Yes** | Recommended initial Frame Generation mode (`"off"` or `"fsr3"`). Always `"off"` when `supports_framegen` is `false`. Alias: `default_frame_gen`. |
| `default_fps_hud` | `bool` | **Yes** | Whether the in-game FPS HUD starts enabled (`true`) or disabled (`false`). |
| `default_hud_pos` | `str` | **Yes** | Default `snake_case` corner (`"top_right"`, `"top_center"`, `"top_left"`, `"bottom_left"`, `"bottom_right"`). |
| `supports_framegen` | `bool` | Yes | Declares whether the port accepts `"frame_gen": "fsr3"`. When `false`, the Hub always passes `"frame_gen": "off"`. |
| `supports_fps_hud` | `bool` | Yes | Declares whether the port accepts `fps_hud` in its options payload. |
| `supports_hud_position` | `bool` | Yes | Declares whether the port accepts `fps_hud_pos` in its options payload. |
| `supports_mods` | `bool` | Yes | Shows or hides the `Mods` tab in the port workspace. |
| `gamebanana_game_id` | `int` | Yes | Enables the built-in GameBanana browser when `> 0`. |

Capability and default fields may alternatively be nested under `"capabilities": { "framegen": ..., "fps_hud": ..., "hud_position": ..., "default_res": ..., "default_fps_cap": ..., "default_framegen": ..., "default_fps_hud": ..., "default_hud_pos": ..., "mods": ... }`.

---

## 4. Engine Runtime Contract

1. **Decrypted Game Dumps Only:**
   Port engines operate strictly on user-supplied, already-decrypted dumps (`exefs/` + `romfs/` directory or pre-packed `.nup`). Engines must never request or process encryption keys (`prod.keys`, `title.keys`) or encrypted container formats (`.nsp`, `.xci`, `.nsz`, `.xcz`).
2. **Options Payload & Forward Compatibility:**
   `builder/wsl_entry.py` receives a JSON options dictionary containing `title_dir`, `game_dir` / `game_input`, `shader_cache_dir`, `storage_root` (`"/data"` or `"/mnt/ext1"`), `res`, `hz`, `frame_gen`, `fps_hud`, `fps_hud_pos`, `include_prompts`, `include_shaders`, `eboot_only`, and `pack_ffpkg` / `out_ffpkg`. Engines should read fields via `options.get(...)` rather than strict keyword unpacking so newly added Hub options remain backwards-compatible.
3. **Fast `eboot.bin` Updates (`eboot_only=True`):**
   When `options.get("eboot_only")` is `True` (or `--eboot-only` for CLI-style engines), the engine compiles and signs `eboot.bin` (+ `.ini` and `sce_sys`) from `exefs/` only, skipping RomFS packing/copying, shader pre-translation, and `.ffpkg` packaging.
4. **PS5 Output Directory Layout (`title_dir`) — Mandatory Complete Loose-Files Output:**
   - Every port in Loose Files mode (`pack_ffpkg=False`, `eboot_only=False`) **MUST** produce a complete, ready-to-deploy output without requiring manual assembly by the user:
     - `title_dir/` (`<TITLE_ID>/`): `eboot.bin`, `sce_module/*`, `sce_sys/{param.json, icon0.png, pic0.dds, pic1.dds}` -> Hub deploys these to `<storage_root>/homebrew/<TITLE_ID>/` (writing `<slug>_data_root.txt`, mirroring `sce_sys` artwork to `/user/appmeta/<TITLE_ID>/`, and uploading `param.json` strictly last).
     - Game data (`game/*` / `romfs/` / `romfs.bin` / `.nup` / `exefs/`), precompiled `shader_cache/*` (`*.pack`), button prompt patches, and `*.ini`: staged either inside `title_dir/` or in a sibling **`data_<data_slug_underscored>/`** folder beside `title_dir/` (e.g. `data_orbitals_ps5/`, `data_totk_ps5/`, `data_dkb_ps5/`) -> Hub deploys all of it automatically to `<storage_root>/<data_slug>/`. Never emit an `eboot.bin`-only 700 MB folder on a full loose build.
     - Intermediate build/compile caches **MUST** live in `.work`, `.work-<TITLE_ID>`, `_work`, or `_work-<TITLE_ID>` so `PS5RecompHub` keeps them on fast WSL2 `ext4` and never syncs them to Windows or uploads them to PS5.
5. **Save Data Protection:**
   Engines and deployment routines must never modify or delete `<storage_root>/<data_slug>/saves/` or `/user/home/*/savedata*`.
6. **Automatic Release Resolution:**
   Before each build, `PS5RecompHub` checks the port repository's GitHub `/releases/latest` endpoint for the `*-linux-x64.AppImage` asset and its `.sha256` sidecar, updating the cached engine automatically (with an automatic fallback to the cached `.AppImage` when offline).

---

## 5. Catalog Schema (`ports.json`)

The Hub synchronizes its official catalog from `https://cloudiny.github.io/data/ports.json` (with an offline fallback in `hub/data/ports_fallback.json`).

| Field | Required | Example | Description |
|---|---|---|---|
| `id` | Yes | `"example"` | Unique port slug used for cache and output folders |
| `title_id` | Yes | `"PPSA99999"` | PS5 Title ID (`PPSAxxxxx`) |
| `name` | Yes | `"Example Title"` | Display name in the carousel and workspace |
| `repo` | Yes (public) | `"Cloudiny/example-ps5-recomp"` | GitHub `owner/repo` used for release checks and issue links (`null` for local-only entries) |
| `status` | Yes | `"playable"` | `"playable"` or `"wip"` |
| `series` | Optional | `"Series"` | Search and filter metadata |
| `resolution` | Optional | `"1440p -> 4K"` | Displayed resolution spec |
| `fps` | Optional | `"60 FPS"` | Displayed frame rate spec |
| `accent` / `accent2` | Optional | `"#d97706"` / `"#f5c542"` | Card glow and progress bar theme colors |
| `summary_en` / `summary_es` | Optional | `"..."` | Localized summary text |
| `highlights_en` / `highlights_es` | Optional | `["..."]` | Localized feature highlights |
| `youtube_id` | Optional | `"..."` | YouTube video ID for preview thumbnail |
| `badges` | Optional | `["PLAYABLE ON PS5"]` | Status pill badges |
| `data_slug` | Optional | `"example-ps5"` | PS5 data directory name (defaults to `<id>-ps5`) |
| `gamebanana_game_id` | Optional | `7617` | Enables GameBanana Mods browser when `> 0` |
| `supports_mods` | Optional | `true` | Enables or disables the Mods tab |
| `default_res` | Optional | `"2560x1440"` | Recommended default PS5 output resolution (`2560x1440`, `1920x1080`, `3840x2160`, `1280x720`) |
| `default_fps_cap` | Optional | `60` | Recommended default FPS/Hz cap (`60`, `30`, `120`) |
| `default_framegen` | Optional | `"off"` | Recommended default FrameGen mode (`"off"` or `"fsr3"`) |
| `default_fps_hud` | Optional | `true` | Recommended default FPS HUD state (`true` or `false`) |
| `default_hud_pos` | Optional | `"top_right"` | Default `snake_case` HUD corner |
| `supports_framegen` | Optional | `true` | Whether the port supports `frame_gen="fsr3"` |
| `supports_fps_hud` | Optional | `true` | Whether the port accepts `fps_hud` |
| `supports_hud_position` | Optional | `true` | Whether the port accepts `fps_hud_pos` |
| `has_gui` | Optional | `false` | Set `false` for headless engines |

---

## 6. Local Development Override (`local_ports.json`)

For testing an unreleased or locally modified port engine without publishing a GitHub release, place a JSON array at:

- **Linux:** `~/.config/PS5RecompHub/local_ports.json`
- **Windows:** `%APPDATA%\PS5RecompHub\local_ports.json` (fallback: `%LOCALAPPDATA%\PS5RecompHub\local_ports.json`)

Entries in `local_ports.json` are marked with a `LOCAL DEV` badge and override any catalog entry with the same `id`.

### Pointing to a local source tree
```json
[
  {
    "id": "example",
    "title_id": "PPSA99999",
    "name": "Example Port (Local Dev)",
    "repo": null,
    "status": "wip",
    "data_slug": "example-ps5",
    "has_gui": false,
    "local_project_root": "/path/to/example-ps5-recomp"
  }
]
```
*(On Windows, `local_project_root` is the Linux path inside WSL2, such as `/mnt/f/dev/example-ps5-recomp` or `/home/ps5builder/dev/example-ps5-recomp`.)*

### Pointing to a local `.AppImage`
```json
[
  {
    "id": "example",
    "title_id": "PPSA99999",
    "name": "Example Port (Local AppImage)",
    "repo": "Cloudiny/example-ps5-recomp",
    "status": "playable",
    "data_slug": "example-ps5",
    "has_gui": false,
    "local_appimage": "F:\\dev\\ExampleBuilder-linux-x64.AppImage"
  }
]
```
