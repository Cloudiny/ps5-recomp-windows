# PS5RecompHub — Port Release Contract & Local Dev Integration

This document defines the exact contract that future **headless** PS5 ports (no per-port GUI / no PyQt6 required) must follow so `PS5RecompHub` can download, build, deploy, update, and manage them automatically on both **Linux** and **Windows 10/11 (WSL2)**.

---

## 1. Future Headless Port Release Rules (e.g. `fefw v0.1.12+`)

You no longer need to ship `builder/gui.py` or bundle PyQt6 inside per-port AppImages.

### Required bundle structure (inside the Linux x64 `.AppImage`)
```
squashfs-root/
└── usr/share/<port-slug>-ps5-recomp/
    ├── port_config.json          # Required metadata (see schema below)
    ├── builder/
    │   ├── __init__.py           # Required marker located by the Hub extractor
    │   ├── cli.py                # Build pipeline entry
    │   ├── wsl_entry.py          # Required: dispatch(action, options) or dispatch(cli_args)
    │   ├── wsl_supervisor.py     # Recommended: cancel-safe process group supervisor
    │   └── wsl_backend.py        # PROGRESS / RESULT / CANCELLED line prefixes
    ├── scripts/                  # Packer, shader translator, helper scripts
    ├── ps5/                      # Runtime libs, linker scripts, templates
    └── <native x64 tools>        # Prebuilt lifters, xlate, spirv_harness, etc.
```

### Required `port_config.json` fields
```json
{
  "version": "0.1.12",
  "slug": "fefw",
  "title": "Fire Emblem: Fortune's Weave",
  "title_id": "PPSA99206",
  "data_slug": "fefw-ps5",
  "ini_name": "fefw.ini",
  "has_gui": false,
  "headless": true,
  "supports_framegen": false,
  "supports_fps_hud": true,
  "supports_hud_position": true,
  "default_hud_pos": "top_right",
  "supports_mods": false,
  "gamebanana_game_id": 0
}
```
- Setting `"has_gui": false` (or `"headless": true`) tells `PS5RecompHub` to hide the `Classic Builder ↗` button automatically.
- **Conditional Per-Port Capabilities** (priority: `port_config.json` > `ports.json` / `local_ports.json` > built-in defaults):
  - `"supports_framegen"` (`bool`): Shows/hides the `FrameGen` selector (`off` / `fsr3`) in **PS5 Build & Deployment Options**. Only `totk`, `dkb`, and `orbitals` enable it by default; all other ports hide it and receive `"frame_gen": "off"`.
  - `"supports_fps_hud"` (`bool`) & `"supports_hud_position"` (`bool`): Shows/hides the `FPS HUD` toggle and its `Position` dropdown (`top_right`, `top_center`, `top_left`, `bottom_left`, `bottom_right` — always `snake_case`, or `"off"` when unchecked). Only `bayo2`, `bayo3`, `fefw`, and `xc3n2` enable it by default; future ports that read `fps_hud` + `fps_hud_pos` opt in by declaring `"supports_hud_position": true` and `"default_hud_pos": "top_right"` (or `"bottom_left"`).
  - `"supports_mods"` (`bool`) / `"gamebanana_game_id"` (`int`): Shows/hides the `Mods` tab.
  - All capability booleans may alternatively be grouped under `"capabilities": {"framegen": true, "fps_hud": true, "hud_position": true, "default_hud_pos": "top_right", "mods": true}`.

### Strict rules for every port builder
1. **Decrypted dumps ONLY:** Never accept, request, or handle `prod.keys`, `title.keys`, or encrypted `.nsp` / `.xci` / `.nsz` / `.xcz` files. Expect decrypted `exefs/` + `romfs/` (or a pre-packed `.nup`).
2. **Respect `options` paths & mandatory `eboot_only=True` Fast Update support:** Read `title_dir`, `game_dir` / `game_input`, `shader_cache_dir`, `storage_root` (`"/data"` or `"/mnt/ext1"`), `res`, `hz`, `frame_gen` (`"off"` / `"fsr3"` when `supports_framegen: true`), `fps_hud` + `fps_hud_pos` (`"top_right"` | `"top_center"` | `"top_left"` | `"bottom_left"` | `"bottom_right"` | `"off"` when `supports_hud_position: true`), `include_prompts`, `include_shaders`, `eboot_only`, and `pack_ffpkg` / `out_ffpkg` from the JSON payload passed to `builder/wsl_entry.py`. Always use `options.get(...)` (never bare `**options` unpacking) so optional capability fields never cause `TypeError`. When `options.get("eboot_only")` is `True`, the builder **MUST** compile/sign `eboot.bin` (+ `.ini` + `sce_sys`) from `exefs/` ONLY and **skip** RomFS packing/copying (`.nup`/`romfs.bin`/`game/`), shader pre-translation, and `.ffpkg` packaging so `Send eboot.bin (Fast Update)` stays fast even if local build output was deleted.
3. **Standard PS5 build output layout inside `title_dir`:**
   - `eboot.bin`, `sce_module/*`, `sce_sys/{param.json,icon0.png,pic0.dds,pic1.dds}` → Hub deploys these to `<storage_root>/homebrew/<TITLE_ID>/` (and writes `<slug>_data_root.txt` + mirrors `sce_sys` artwork to `/user/appmeta/<TITLE_ID>/`, uploading `param.json` strictly LAST).
   - `game/*` (`*.nup`, `exefs/*`, `romfs/*`), `shader_cache/*`, and top-level `*.ini` → Hub deploys these to `<storage_root>/<data_slug>/`.
   - Keep intermediate caches in `.work-<TITLE_ID>/` beside `title_dir` (the Hub keeps `.work-*` in WSL ext4 and never uploads it to PS5).
4. **Save protection:** Never write or delete anything under `<storage_root>/<data_slug>/saves/` or `/user/home/*/savedata*`.
5. **GitHub Release assets & Update Type Notice:** Attach one `*-linux-x64.AppImage` and its matching `*.AppImage.sha256` to the GitHub Release. The Hub resolves `/releases/latest` automatically without needing a Hub update. Every release's GitHub Release Notes **MUST** clearly state at the top whether users only need **`Send eboot.bin (Fast Update)`** (for runtime/code/HUD/audio/input/memory/FrameGen fixes) or a **`Full Build PS5`** (only when precompiled shaders, button prompts, or RomFS packing format changed).

---

## 2. What `PS5RecompHub` Reads from `https://cloudiny.github.io/`

The Hub fetches **`https://cloudiny.github.io/data/ports.json`** (falling back to the bundled `hub/data/ports_fallback.json` when offline).

Each object in that JSON array supports:

| Field | Required? | Example | Purpose |
|---|---|---|---|
| `id` | **Yes** | `"fefw"` | Unique port slug (also used for local cache/output folders) |
| `title_id` | **Yes** | `"PPSA99206"` | PS5 Title ID (`PPSAxxxxx`) |
| `name` | **Yes** | `"Fire Emblem: Fortune's Weave"` | Display title on carousel & workspace |
| `repo` | **Yes** (public) | `"Cloudiny/fefw-ps5-recomp"` | GitHub `owner/repo` for `/releases/latest`, stars, and GitHub Issue links (`null` for unreleased/local) |
| `status` | **Yes** | `"playable"` | `"playable"` or `"wip"` |
| `series` | Optional | `"Fire Emblem"` | Filter/search metadata |
| `resolution` | Optional | `"1440p → 4K"` | Card footer spec |
| `fps` | Optional | `"60 FPS"` | Card footer spec |
| `accent` / `accent2` | Optional | `"#d97706"` / `"#f5c542"` | Card glow, theme & progress bar colors |
| `summary_en` / `summary_es` | Optional | `"..."` | Description text |
| `highlights_en` / `highlights_es` | Optional | `["..."]` | Bullet highlights |
| `youtube_id` | Optional | `"dQw4w9WgXcQ"` | YouTube video ID for card preview thumbnail |
| `badges` | Optional | `["PLAYABLE ON PS5"]` | Pill badges on the card |
| `data_slug` | Optional | `"fefw-ps5"` | PS5 data directory name (defaults to `<id>-ps5`) |
| `gamebanana_game_id` | Optional | `7617` | Enables GameBanana Mods browser when `> 0` |
| `supports_mods` | Optional | `true` | Force-enable/disable Mods tab |
| `supports_framegen` | Optional | `true` | Show/hide `FrameGen` (`off` / `fsr3`) in Build Options (default `true` only for `totk`, `dkb`, `orbitals`) |
| `supports_fps_hud` | Optional | `true` | Show/hide `FPS HUD` toggle in Build Options |
| `supports_hud_position` | Optional | `true` | Show/hide `FPS HUD Position` dropdown (`top_right`, `top_center`, `top_left`, `bottom_left`, `bottom_right`) |
| `default_hud_pos` | Optional | `"top_right"` | Default snake_case corner for `FPS HUD Position` |
| `has_gui` | Optional | `false` | Set `false` for headless ports to hide `Classic Builder ↗` |

---

## 3. Integrating a New Private / Unreleased Port Locally (No Public Repo Needed)

While developing a new port privately (before publishing a GitHub repo or adding it to `cloudiny.github.io/data/ports.json`), create a local overlay file:

- **Linux:** `~/.config/PS5RecompHub/local_ports.json`
- **Windows:** `%APPDATA%\PS5RecompHub\local_ports.json` (or `%LOCALAPPDATA%\PS5RecompHub\local_ports.json` if `APPDATA` is unset)

Any entry in `local_ports.json` appears automatically in the Hub with a **`LOCAL DEV`** badge (and overrides an existing `id` if you want to test a local build of an already-published port).

### Option A — Point directly at your local dev folder (fastest iteration, no AppImage needed)
```json
[
  {
    "id": "mynewport",
    "title_id": "PPSA99999",
    "name": "My Private Port (Dev)",
    "repo": null,
    "status": "wip",
    "data_slug": "mynewport-ps5",
    "has_gui": false,
    "accent": "#38bdf8",
    "accent2": "#f5c542",
    "local_project_root": "/home/saul/Projects/my-new-port"
  }
]
```
*(On Windows, `local_project_root` is the Linux path inside WSL2, e.g. `/mnt/f/dev/my-new-port` or `/home/ps5builder/dev/my-new-port`.)*

### Option B — Point at a local `.AppImage` you built before releasing
```json
[
  {
    "id": "fefw",
    "title_id": "PPSA99206",
    "name": "Fire Emblem: Fortune's Weave (v0.1.12 Local Test)",
    "repo": "Cloudiny/fefw-ps5-recomp",
    "status": "playable",
    "data_slug": "fefw-ps5",
    "has_gui": false,
    "local_appimage": "F:\\dev\\PS5FefwBuilder-v0.1.12-linux-x64.AppImage"
  }
]
```

When you are ready to publish publicly, push the GitHub Release (`.AppImage` + `.sha256`), add the entry to `https://cloudiny.github.io/data/ports.json`, and remove it from `local_ports.json`.
