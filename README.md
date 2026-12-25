# PS5RecompHub — Universal PS5 Static Recompilation Hub (Windows 10/11 & Linux)

**One unified hub for PS5 Static Recompilations on Windows 10/11 and Linux.**

![PS5RecompHub 3D Carousel](assets/hub-preview.jpg)

`PS5RecompHub` is a single desktop application for **Windows 10/11** and **Linux** that auto-syncs with **[cloudiny.github.io](https://cloudiny.github.io)**, downloads each port's lightweight `~15–26 MB` Linux `.AppImage` engine, builds PS5 packages from your **already-decrypted game dump**, and deploys/updates directly to your PS5 over FTP — all from one unified interface.

> Developed by **Cloudiny** · GitHub: **https://github.com/Cloudiny** · Fallback Mirror: **https://codeberg.org/Cloudiny** · Web Mirror: **https://cloudiny.codeberg.page** · Shared SDK: **https://github.com/Cloudiny/ps5-kit**

---

> [!TIP]
> ### 💙 Enjoying PS5RecompHub?
>
> If you've gotten some enjoyment out of this project, voluntary tips are always appreciated. Every bit helps support ongoing open-source PS5 homebrew and porting work — thank you!
>
> [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/Cloudiny)

---

## What's New & Full Feature Set (`v0.4.8`)

### Loose-Files-Only Builds (`.ffpkg` Removed) & Empty Shader-Cache Fail-Fast Guard
- **Loose Files Only (`.ffpkg` Option Removed):** Removed the single-file `.ffpkg` build option from `Build & Deploy` so all builds use **Loose Files** for fast `eboot.bin` updates and reliable runtime behavior. A clear bilingual (EN/ES) notice explains that the next major version will run **natively on PS5**, where `.ffpkg` will not be supported. Existing `.ffpkg` installs on your PS5 are still detected and can be cleanly uninstalled from the workspace.
- **Empty `shader-cache.pack` Fail-Fast Protection:** Automatically inspects generated `shader-cache.pack` headers (`TKSPACK1`, `NXSPACK1`, `B2SPACK1`) and blocks both auto-deploy and manual FTP deployment if a pack is 0 bytes, truncated, or contains `0` translated shaders — preventing silent black-screen deployments on PS5.

### First-Class 4K Native, 4K FSR & 1440p Native Contract Support + Low-RAM OOM Protection
- **Explicit 4K Native vs. 4K FSR vs. 1440p Native Contract Display:** Supports optional `default_upscaler` (`"native"`, `"fsr3"`, `"fsr1"`, `"taau"`, `"nis"`) and `default_render_res` (including arbitrary `WxH` internal targets such as `2560x1440` or `1707x960`) in `port_config.json` and `ports.json`, clearly displaying **`4K Native (3840x2160)`**, **`4K FSR 3.1 (1440p → 3840x2160)`**, or **`1440p Native (2560x1440)`** in each port workspace and build log.
- **Forward-Compatible Options Propagation & Updated Built-In Defaults:** Forwards optional `"upscaler"` and `"render_res"` alongside `"res": "3840x2160"` / `"2560x1440"` for Family A engines without breaking older ports, and updates offline built-in fallbacks (`dkb` 4K FSR / 60 Hz / FrameGen OFF, `totk` FrameGen OFF, `smpj` 4K Native).
- **Low-RAM Shader Worker Capping, OOM (`SIGKILL`) Guidance & Hardware Note:** Automatically exports a RAM-safe `PS5_SHADER_WORKERS` cap inside Linux/WSL2 (`~1.8 GiB`/worker), enriches `SIGKILL: 9` build failures with actionable `%USERPROFILE%\.wslconfig` (`memory=10GB` / `swap=8GB`) instructions, adds a WSL2 memory tip to Environment Doctor on `≤16 GB` Windows PCs, and displays a clear Build & Deploy note explaining that systems with less RAM automatically use fewer workers (so builds may take longer to stay crash-free).

### Automatic WSL2 Python Lifter Provisioning (`unicorn` / `capstone`) & Updated Offline Catalog
- **Automatic `unicorn` / `capstone` Provisioning in WSL2 (Windows):** Automatically verifies and installs missing Python lifting dependencies (`unicorn`, `capstone`) inside `PS5RecompHub-v2` on build prep (fixing `ModuleNotFoundError: No module named 'unicorn'` on existing and fresh Windows installs for ports such as **Echoes of Wisdom** and **Hyrule Warriors: Age of Imprisonment** without re-downloading the full WSL2 bundle).
- **Linux Environment Doctor Lifter Check & Refreshed Offline Fallback Catalog:** Environment Doctor on Linux now surfaces missing `unicorn` / `capstone` packages with a 1-line `pip` hint, and the bundled offline fallback catalog is synced with the latest port lineup.

### Decrypted `.nup` / `.nx` Container Support & Pre-Stream Validation
- **Native `.nup` / `.nx` Decrypted Dump Support:** Select decrypted `.nup` or `.nx` containers directly via **`.nup / .nx File...`** (or select a folder containing a single `.nup` / `.nx` container) across all port families including **Tears of the Kingdom (`v0.1.16+`)** — with Windows WSL2 single-file fast streaming and automatic `--nup` cache path remapping.
- **Instant Fail-Fast Before WSL2 Copy:** Rejects unsupported file types (`.nsp`, `.xci`, `.nsz`, `.xcz`, `.zip`, etc.) immediately with an actionable message before copying gigabytes into the WSL2 cache, and updates Environment Doctor to validate `.nx` alongside `.nup`.

### Pre-Install WSL2 Drive Selection, Direct Engine Drive Shortcuts, Smart Issue Routing & Case-Insensitive Dump Discovery
- **Choose WSL2 Engine Drive Before First Install (Windows):** Open **`Change Drive...`** right beside the **`Engine (C:)`** disk bar inside any port workspace, click **`● Kit`** in the top bar, or use **`⋮ → Build Engine Location...`** to pick a non-`C:` SSD/NVMe **before** the first WSL2 import so `C:` is never touched on fresh setups (and relocate existing `ext4.vhdx` disks seamlessly at any time).
- **Smart Issue Destination Routing (`Saves & Logs`):** A clear **`Report Destination`** selector routes **`Game / Port Bug`** reports straight to each port author's repository (including Community Ports) and **`PS5RecompHub App Bug`** reports to `Cloudiny/ps5-recomp-windows`, with safe Codeberg fallback handling.
- **Case-Insensitive & Nested `ExeFS/` / `RomFS/` Dump Auto-Detection (Linux & WSL2):** Automatically locates decrypted `ExeFS/` + `RomFS/` dumps regardless of folder capitalization (e.g. NxDumpTool/Ryujinx `ExeFS` / `RomFS` on case-sensitive WSL2 `ext4`), supports nested `<title_id>/ExeFS` and `updates/<ver>/exefs` layouts up to 2 levels deep (or direct `ExeFS/` selection), and reports a clear actionable error if `exefs/` is missing.

### Automatic Codeberg Fallback, Community Ports & Polished Minimalist Bar
- **Automatic GitHub → Codeberg Fallback Mirror:** If GitHub is ever unreachable, `PS5RecompHub` transparently fails over to the official **Codeberg** mirror (`codeberg.org/Cloudiny`) for the port catalog (`ports.json` + `community_ports.json`), port update checks, `.AppImage` + `.sha256` downloads, shared `ps5-kit-v1.tar.zst`, and Hub self-updates — displaying a clear amber **`⚠ Using Fallback Repositories (Codeberg)`** pill while keeping strict SHA-256 verification active.
- **Community Ports Support (`All` · `Official` · `Community`):** Centered filter pills in the top bar let you browse official Cloudiny ports and community-maintained ports (`data/community_ports.json`). Every card, showcase strip, and workspace clearly shows **`★ Official · by Cloudiny`** vs **`◆ Community · by @author`**, and opening a third-party Community Port for the first time shows a one-time disclaimer notice.
- **Hub Update "What's New" Changelog Popup:** Whenever a new `PS5RecompHub` release is available, a styled in-app **What's New** dialog displays the Markdown release notes (with **`Update Now`**, **`Open Release ↗`**, and **`Later`**) — matching the port release experience.
- **Minimalist Green Status Indicators:** Compact **`● Kit`** and **`● PS5`** pills keep the top bar clean while showing full runtime/IP/SSD details in tooltips and click dialogs.

### Frameless Console UI, 5-Card 3D Carousel & Responsive Grid View
- **Frameless Fullscreen by Default:** Launches in clean fullscreen (`F11` to toggle, with built-in Minimize / Fullscreen / Close controls and native header dragging across Windows 11, X11, and KDE/GNOME Wayland).
- **5-Card 3D Cover-Flow Carousel:** Smooth 1440p@144Hz-optimized 3D tilt and hover effects with instant click-through across all 5 visible cards, live GitHub star counters, top-right PS5 install format pills (**`Loose`** / **`.ffpkg`** / **`Loose+.ffpkg`**), and explicit PS5 version/update badges (`[PS5 vX.Y.Z]` + `[▲ New vA.B.C]` when an update is available, or green `[✓ PS5 vA.B.C · Up to date]` when current on PS5).
- **Obsidian Cosmic Lounge Ambient Audio & Console Micro-SFX:** Original procedurally synthesized 32-second looping console soundtrack plus subtle semantic UI sound effects across carousel navigation, tab switches, dialogs/browse pickers, Build/Deploy start, back navigation, and completion chimes — with a top-bar **`🔊 / 🔇`** mute toggle (saved in preferences), auto-pause when minimized or watching gameplay videos, and optional `custom_theme.{ogg,mp3,wav}` user override.
- **WIP (`Release Soon`) Guard:** Ports still in development show a styled **Work in Progress** modal notice instead of opening an unbuildable workspace.
- **5-Column Responsive Grid View (`G`):** Scales card dimensions smoothly to your monitor resolution (1080p / 1440p / 4K).
- **Instant Bilingual UI (`EN / ES`) & Environment Doctor:** Switch between English and Spanish live from the footer, or open **`Doctor`** for a 1-click read-only check of RAM, free disk space, toolchain/WSL2/SDK status, and PS5 connectivity (with **Copy Report**).

### Contract-Driven Clean Workspace & Smart Update Guidance
Click any port in the **3D Carousel** or **Grid View** to enter its dedicated workspace:
- **Zero-Clutter Contract-Driven Build Options:** Each port's optimal initial graphics & HUD settings (`Resolution`, `Target Hz`, `FrameGen`, `FPS HUD / Position`) are applied automatically from its `port_config.json` contract and clearly summarized in the workspace — players can adjust resolution, FrameGen, and FPS HUD live anytime from each game's **in-game PS5 menu**. Only essential build/deploy controls remain visible (**PlayStation Prompts**, **Auto-Deploy to PS5 after Build**, and **Pack `.ffpkg` (Single File)**).
- **Strictly Decrypted Dumps Only:** Select your decrypted game dump (`exefs/` + `romfs/` folder or `.nup` file). Never asks for `prod.keys`, `title.keys`, or encrypted `.nsp` / `.xci` / `.nsz` / `.xcz` files.
- **Smart Port Update Banner, In-App "What's New" & Pulsing Action Guidance:**
  - Automatically classifies new releases as **`Fast Update (Send eboot.bin)`** vs **`Full Rebuild Required`** (with an offline-safe `releases.atom` fallback and 15-minute cache) and opens an in-app **`What's New`** changelog popup.
  - **Pulsing CTA Highlight & `.ffpkg` Fast Update Guard:** When a Fast Update is available for a game installed as **Loose Files** on your PS5, **`⚡ Send eboot.bin (Fast Update)`** lights up and pulses automatically (and rebuilds `eboot.bin` automatically if your local copy is outdated or deleted). If a game is installed as **`.ffpkg`** (or **Pack `.ffpkg`** is checked), Fast Update is disabled with an explicit **`Full Rebuild Required`** banner and **`▲ Build PS5`** pulses instead.
  - **PS5 Version Tracking:** Stamps `hub_version.json` on PS5 after deploy / Fast Update so Home cards and Workspace badges accurately reflect your installed PS5 build.
- **Live Color-Coded Disk Space Bars & RAM Worker Estimator:**
  - Displays projected free space bars (**Blue** `>30%` free, **Orange** `10–30%`, **Red** `≤10%`) for both your **Output Drive** and **Build Engine Drive** (including Windows WSL2 `.vhdx` size), recalculating instantly when toggling `.ffpkg` and blocking builds if free space is insufficient.
  - Estimates optimal parallel compiler workers from available RAM and shows live `[cc] X/N` chunk progress inside the **6-Stage Live Progress Bar** (`Engine → Dump → Build → Shaders → Pack → Deploy`) with real process-tree cancellation.
- **Automatic Build Log History:** Automatically archives previous build logs into timestamped `.txt` files (`build_logs/<port>_<timestamp>.txt`) and clears the console whenever you start a new build or switch games.

### Fast Windows WSL2 Engine & Relocatable Storage (`Build Engine Location...`)
- **Zero 9P Bottleneck:** On Windows 10/11, dumps are streamed natively via `tar.exe | wsl tar -xf -` into the private WSL2 `ext4` filesystem (`PS5RecompHub-v2`), compiled at full native Linux speed with cached `.work-*` trees (strictly excluded from 9P sync and FTP upload), and synced back incrementally to your chosen Windows output folder.
- **Where the Build Engine Lives (Windows):**
  - Default path: `%LOCALAPPDATA%\PS5RecompHub\wsl\PS5RecompHub-v2\` (inside your Windows user profile on `C:\`).
  - Cached AppImages & build staging live inside that isolated WSL2 `ext4.vhdx` disk (`~/ps5builder/.cache/ps5recomp-hub/`).
  - **Never touches personal WSL distros** (Ubuntu, Debian, Arch, etc.).
- **How to Move the Build Engine to Another SSD (Windows):**
  1. Open **`PS5RecompHub`** and click the **`⋮`** menu button in the top-right header bar.
  2. Click **`Build Engine Location...`**.
  3. Inspect the current drive, `.vhdx` size, and free space, then click **`Move Engine to Another Drive...`** and pick any internal or external SSD/NVMe folder (e.g., `G:\PS5RecompHub-Engine`).
  4. The Hub safely shuts down `PS5RecompHub-v2`, migrates it with **live percentage, GB, and MB/s progress** (automatically retrying on file locks with verified export/import fallback), and resumes with all caches intact.
- **Automatic WSL2 Tooling & Headers:** First run automatically provisions `p7zip-full` and C/C++ build headers (`libopus-dev`, `glslang-dev`, `libshaderc-dev`, `libvulkan-memory-allocator-dev`) inside `PS5RecompHub-v2`.

### Built-In PS5 FTP Deployment, Fast Updates & Save-Safe Uninstall
- **First-Run PS5 Setup & Auto-Deploy Guard:** Prompts to configure your PS5 IP, FTP port (`2121`), and target storage (**Internal SSD `/data`** default or **M.2 Expansion SSD `/mnt/ext1`** — USB is excluded to prevent slow-I/O issues) on first launch, auto-checks **`Auto-Deploy to PS5 after Build`** when connected, and verifies PS5 reachability before starting a build (offering a clean offline build fallback if your PS5 is off).
- **Hardware-Verified Split FTP Layout:** Automatically routes `eboot.bin`, `sce_module/`, `sce_sys/` (`param.json` strictly last), and `<slug>_data_root.txt` to `<storage>/homebrew/<TITLE_ID>/`, while routing `game/`, `shader_cache/`, and `*.ini` to `<storage>/<data_slug>/`.
- **`Send eboot.bin (Fast Update)`:**
  - Uploads only `eboot.bin` + `.ini` + `sce_sys` over FTP in **~15 seconds** without touching RomFS or saves.
  - If a newer release is available or your local `out/` folder was deleted, automatically downloads the latest engine, runs an `eboot_only=True` build (skipping RomFS and shaders), and uploads the fresh `eboot.bin` to your PS5.
- **`Uninstall from PS5...` (Save-Safe):** Double-confirmed clean removal of loose game files or `.ffpkg` from your PS5 over FTP while **strictly preserving `saves/` and `/user/home/*/savedata*`**. Ideal for switching cleanly between `.ffpkg` and loose files.

### Unified PS5 Save Game Manager, Emulator Auto-Import, Mods, Artwork & Diagnostics
- **Unified PS5 Save Game Manager (with Real PS5 Usernames & Switch Emulator Auto-Import):**
  - **Automatic PS5 Username Resolution (Read-Only):** Reads `/user/home/<uid>/username.dat` so PS5 profiles display as real console names (e.g. `Player (user_16xxxxxx)`) instead of raw hex IDs.
  - **Auto-Detect Local PC Emulator Saves:** Automatically scans decrypted save folders from **Eden, Ryujinx, Ryubing, Kenji-NX, Citron, Sudachi, Suyu, Torzu, and Yuzu** (Windows, Linux, and Flatpak) and lets you send them straight to your chosen PS5 user in 1 click — or manually pick any decrypted save folder / `.zip` (JKSV, etc.).
  - **Exact Per-Port Save Routing & Overwrite Protection:** Automatically strips redundant emulator wrapper folders, routes files into each port's exact PS5 save slot (including `account.uid` hex slots, `save_0/`, `account/<id>/`, `user/`, `saves/save/`, and `user/save/`), explicitly warns before overwriting an existing PS5 save, and **always creates a timestamped pre-import `.zip` backup first**.
- **Mods Tab (Conditional per Port):** Appears automatically on ports with mod support (`totk`, `bayo2`, `bayo3`, `fefw`, etc.). Browse and download mods from GameBanana with full previews, stage local `.zip`/`.7z`/`.rar` mod archives, and upload/manage installed mods directly on PS5 over FTP.
- **PS5 Crash Logs & 1-Click GitHub Bug Report:** Pull live PS5 runtime logs over FTP, or click **`Report Error on GitHub...`** to generate a sanitized diagnostic `.zip` (`hub_build.log` + PS5 logs + `diagnostics.json` with IPs/usernames redacted) and open a pre-filled GitHub Issue.
- **Unified 1-Image Artwork Tab:** Pick a local cover image or fetch one by URL, adjust **Zoom / Offset X / Offset Y** with live previews, and apply in 1 click:
  - **Hub 2:3 Card:** Always rendered as **`Contain (Blurred Backdrop)`**.
  - **PS5 `icon0.png` (512×512) & `pic0`/`pic1` (1920×1080):** Always rendered as **`Cover (Fill Crop)`** and deployable directly to PS5 over FTP.
- **Built-In 1-Click Self-Updater (Windows & Linux):** Checks GitHub Releases automatically and updates from the top-left version pill (`~400 KB` Windows core patch or `~1.3 MB` Linux AppImage, SHA-256 verified) without re-downloading the full WSL2 bundle.
- **Headless Port Standard:** See [`docs/PORT_CONTRACT.md`](docs/PORT_CONTRACT.md) for the mandatory headless port contract (`port_config.json` defaults) and private `local_ports.json` developer integration.

---

## Quick Start

### Windows 10 / 11
1. Enable **WSL2** once per PC (in an elevated PowerShell):
   ```powershell
   wsl --install --no-distribution
   ```
   *(Reboot if Windows prompts.)*
2. **Already on `v0.2.x` / `v0.3.x`?** Just open `PS5RecompHub.exe` and click the top-left **`↑ Update`** badge — it applies the tiny `~400 KB` core update automatically while keeping your `PS5RecompHub-v2` engine and caches intact.
3. **Fresh install:** Download and extract **`PS5RecompHub-v0.4.8-windows-x64.zip`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases) (or [Codeberg Mirror](https://codeberg.org/Cloudiny/ps5-recomp-windows/releases)) and double-click **`PS5RecompHub.exe`**.
4. Configure your PS5 IP/port/SSD via the top-right **`● PS5`** pill, open any game card, select your **Decrypted Game Dump**, and click **`Build PS5`** (with **Auto-Deploy** enabled).

### Linux (x86_64)
1. Install the host prerequisites for your distro (the lightweight `~1.3 MB` AppImage uses your system Python 3 + PyQt6 + Pillow, plus native build tools for compiling ports):
   - **Arch / CachyOS / SteamOS:**
     ```bash
     sudo pacman -S --needed python python-pyqt6 python-pillow base-devel clang ninja glslang spirv-tools zstd dotnet-sdk
     ```
   - **Ubuntu / Debian / Mint:**
     ```bash
     sudo apt update && sudo apt install -y python3 python3-pyqt6 python3-pil build-essential clang ninja-build glslang-tools spirv-tools zstd
     ```
   - **Fedora:**
     ```bash
     sudo dnf install -y python3 python3-pyqt6 python3-pillow gcc-c++ clang ninja-build glslang spirv-tools zstd dotnet-sdk-8.0
     ```
   *(GUI minimum: `python` + `PyQt6` + `Pillow`. The compiler/shader tools are used when building ports locally.)*
2. Download **`PS5RecompHub-v0.4.8-linux-x64.AppImage`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases) (or [Codeberg Mirror](https://codeberg.org/Cloudiny/ps5-recomp-windows/releases)).
3. Make it executable and launch:
   ```bash
   chmod +x PS5RecompHub-v0.4.8-linux-x64.AppImage
   ./PS5RecompHub-v0.4.8-linux-x64.AppImage
   ```
4. On first build (or via the top-right **`● Kit`** pill), the Hub automatically downloads and SHA-256-verifies shared `ps5-kit-v1` into `~/ps5-kit` from [`Cloudiny/ps5-kit`](https://github.com/Cloudiny/ps5-kit) (with automatic Codeberg fallback).
5. Future Hub updates open an in-app **What's New** dialog and install in 1 click directly from the top-left version badge.

---

## Bundled Software & Runtime Stack

`PS5RecompHub` ships a unified, version-pinned software environment so ports do not duplicate toolchains or require manual setup on Windows:

| Layer | Bundled Software & Versions |
|---|---|
| **Windows Host GUI Runtime** *(embedded in full `.zip`)* | Python `3.14.10` (embeddable x64), `PyQt6` `6.12.1` + `Qt6` `6.12.1` + `PyQt6-sip` `13.13.1`, `Pillow` `13.0.0`, `distlib` `0.4.4`, bundled Mozilla CA roots (`cacert.pem`) |
| **Shared WSL2 Distro (`PS5RecompHub-v2`, Ubuntu 24.04)** | `clang-20` + `lld-20` (`20.1.2`), `gcc-13` / `g++-13` (`13.3.0`), `make` (`4.3`), `ninja-build` (`1.11.1`), `pkg-config` (`1.8.1`), `git` (`2.43.0`), `curl` (`8.5.0`), `tar`, `zstd`, `ca-certificates` |
| **Shared PS5 SDK (`ps5-kit-v1`)** | `x86_64-sie-ps5` cross-compiler toolchain, sysroot, linker scripts, and FSELF signer (bundled on Windows; auto-downloaded + SHA-256 verified on Linux) |
| **Shaders, Vulkan & Media Headers** | `glslang-tools` (`15.1.0`), `libvulkan-dev` (`1.3.275`), plus auto-provisioned C/C++ headers on first launch: `libopus-dev`, `glslang-dev`, `libshaderc-dev`, `libvulkan-memory-allocator-dev` (`/usr/include/vma/vk_mem_alloc.h`) |
| **`.ffpkg` UFS2 & Archive Tools** | `.NET 10.0` (`dotnet-sdk-10.0` / `dotnet-runtime-10.0` `10.0.15` for `UFS2Tool.dll`), plus auto-provisioned `p7zip-full` (`7z`) |
| **WSL2 Python `3.12.3` Packages** | `capstone` (`4.0.2`), `lz4` (`4.0.2`), `numpy` (`1.26.4`), `Pillow` (`10.2.0`), `cryptography`, `packaging`, `pytest`, plus auto-provisioned `unicorn` (for ports using Unicorn-based lifters) |

> [!IMPORTANT]
> **Notice for Port Maintainers (Official & Community Ports):**
> Port engines must target the bundled runtime stack above (plus any self-contained prebuilt x64 tools shipped inside the port's own `.AppImage`). **If a new port requires any additional system library, compiler, header, CLI tool, or Python package not listed above, you MUST notify the Hub maintainers first** (open an issue on [`Cloudiny/ps5-recomp-windows`](https://github.com/Cloudiny/ps5-recomp-windows/issues) before submitting a release or Community Port PR) so it can be evaluated and added cleanly to the shared Hub runtime and Linux prerequisites.

---

## Keyboard Shortcuts

- `←` / `→`, mouse wheel, or click-drag — Browse the 3D Carousel
- `Enter` — Open the centered port workspace
- `Esc` — Return to Home from workspace
- `G` — Toggle **3D Carousel** ↔ **Grid View**
- `Ctrl+F` — Focus search (filter by Title ID or game name)
- `F11` — Toggle Fullscreen

---

## Packaging from Source (Maintainers)

```bash
# Linux AppImage (~1.3 MB)
python3 scripts/make_linux_appimage.py

# Windows lightweight Core Update ZIP (~375 KB, for in-app self-updates)
python3 scripts/make_windows_hub.py --core-only

# Windows 10/11 Full Offline ZIP (requires Pillow + lief==0.17.6 + wsl-rootfs.tar + ps5-kit-v1.tar.zst)
python3 scripts/make_windows_hub.py \
  --cache build/windows-downloads \
  --rootfs build/wsl-rootfs.tar \
  --rootfs-sha256 build/wsl-rootfs.tar.sha256 \
  --package-manifest /path/to/wsl-rootfs-packages.txt \
  --sdk-archive /path/to/ps5-kit-v1.tar.zst \
  --out out/PS5RecompHub-v0.4.8-windows-x64.zip
```

---

## License, Forking & Attribution

Licensed under **GPL-3.0-or-later**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). No copyrighted game files, covers, ROMs, keys, or proprietary Sony SDK files are included.

**Forking / Adapting this project:** You are welcome to fork, modify, or adapt `PS5RecompHub`, provided you comply with **GPLv3 (Sections 4, 5, and 7(b))**:
- **Preserve original author credits & copyright notices** (`Cloudiny` / `https://github.com/Cloudiny/ps5-recomp-windows`) in the source tree, `NOTICE`, `README.md`, and visible UI attributions — do not strip or replace original credits.
- **Release derivative works under GPL-3.0-or-later** with full source code made available.
- **Clearly state your modifications** and do not misrepresent an unofficial fork as an official Cloudiny release.
