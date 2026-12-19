# PS5RecompHub — Universal PS5 Static Recompilation Hub (Windows 10/11 & Linux)

**One unified hub for PS5 Static Recompilations on Windows 10/11 and Linux.**

![PS5RecompHub 3D Carousel](assets/hub-preview-v0.2.0.jpg)

`PS5RecompHub` is a single desktop application for **Windows 10/11** and **Linux** that auto-syncs with **[cloudiny.github.io](https://cloudiny.github.io)**, downloads each port's lightweight `~15–26 MB` Linux `.AppImage` engine, builds PS5 packages from your **already-decrypted game dump**, and deploys/updates directly to your PS5 over FTP — all from one unified interface.

> Developed by **Cloudiny** · GitHub: **https://github.com/Cloudiny** · Shared SDK: **https://github.com/Cloudiny/ps5-kit**

---

> [!TIP]
> ### 💙 Enjoying PS5RecompHub?
>
> If you've gotten some enjoyment out of this project, voluntary tips are always appreciated. Every bit helps support ongoing open-source PS5 homebrew and porting work — thank you!
>
> [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20Me%20a%20Coffee-FFDD00?style=for-the-badge&logo=buy-me-a-coffee&logoColor=black)](https://buymeacoffee.com/Cloudiny)

---

## What's New & Full Feature Set (`v0.3.0`)

### Unified Per-Game Workspace (No Per-Port GUI Required)
Click any port in the **3D Carousel** or **Grid View** to enter its dedicated workspace:
- **Build & Deploy:** Select your decrypted game dump (`exefs/` + `romfs/` folder or `.nup` file). Output folder defaults automatically to a sibling `out/` folder one level above your dump (e.g., `F:\Game\dump` → `F:\Game\out`).
- **Strictly Decrypted Dumps Only:** Never asks for `prod.keys`, `title.keys`, or encrypted `.nsp` / `.xci` / `.nsz` / `.xcz` files.
- **Per-Port Conditional Build Options:** Only displays options the selected port actually implements:
  - **Resolution** (`2560x1440`, `3840x2160`, `1920x1080`, `1280x720`) & **Target Hz** (`60`, `120`, `30`)
  - **FrameGen (`off` / `fsr3`):** Shown only on ports that support AMD FSR 3 Frame Generation (`totk`, `dkb`, `orbitals`, and future opt-in ports).
  - **FPS HUD + Corner Position (`Top-Right`, `Top-Center`, `Top-Left`, `Bottom-Left`, `Bottom-Right`):** Shown only on ports that support configurable HUD placement (`bayo2`, `bayo3`, `fefw`, `xc3n2`, and future opt-in ports).
  - **PlayStation Prompts**, **Pack `.ffpkg` (Single File)** (loose files recommended by default for fast updates, with version warning popup when enabling `.ffpkg`), and **Auto-Deploy to PS5 after Build**.
- **Pre-Build Disk Space Guard:** Automatically calculates dump size vs. required space (`~1.15× dump + 2 GiB` for loose files, `~2.25× dump + 3 GiB` for `.ffpkg`) before starting a build, warning you if the target drive lacks free space.
- **6-Stage Live Progress Bar with ETA & Real Cancel:** Tracks `Engine → Dump → Build → Shaders → Pack → Deploy` monotonically (including live Ninja `[N/M]` compile progress and intra-file sync progress for large files) with real process-tree cancellation.

### Fast Windows WSL2 Engine & Relocatable Storage (`Build Engine Location...`)
- **Zero 9P Bottleneck:** On Windows 10/11, dumps are streamed natively via `tar.exe | wsl tar -xf -` into the private WSL2 `ext4` filesystem (`PS5RecompHub-v2`), compiled at full native Linux speed with cached `.work-*` trees, and synced back incrementally to your chosen Windows output folder.
- **Where the Build Engine Lives (Windows):**
  - Default path: `%LOCALAPPDATA%\PS5RecompHub\wsl\PS5RecompHub-v2\` (inside your Windows user profile on `C:\`).
  - Cached AppImages & build staging live inside that isolated WSL2 `ext4.vhdx` disk (`~/ps5builder/.cache/ps5recomp-hub/`).
  - **Never touches personal WSL distros** (Ubuntu, Debian, Arch, etc.).
- **How to Move the Build Engine to Another SSD (Windows):**
  1. Open **`PS5RecompHub`** and click the **`⋮`** menu button in the top-right header bar.
  2. Click **`Build Engine Location...`**.
  3. Inspect the current drive, `.vhdx` size, and free space, then click **`Move Engine to Another Drive...`** and pick any internal or external SSD/NVMe folder (e.g., `F:\PS5RecompHub-Engine`).
  4. The Hub safely shuts down `PS5RecompHub-v2`, migrates it using `wsl --manage --move` (with an automatic verified export/import fallback and free-space check), and resumes with all caches intact.
- **Automatic WSL2 Tooling & Headers:** First run automatically provisions `p7zip-full` and C/C++ build headers (`libopus-dev`, `glslang-dev`, `libshaderc-dev`, `libvulkan-memory-allocator-dev`) inside `PS5RecompHub-v2`.

### Built-In PS5 FTP Deployment, Fast Updates & Save-Safe Uninstall
- **PS5 Setup (`PS5 Setup...`):** Configure your PS5 IP, FTP port (`2121`), and target storage (**Internal SSD `/data`** default or **M.2 Expansion SSD `/mnt/ext1`** — USB is excluded to prevent slow-I/O issues) with 1-click connection & storage probing.
- **Hardware-Verified Split FTP Layout:** Automatically routes `eboot.bin`, `sce_module/`, `sce_sys/` (`param.json` strictly last), and `<slug>_data_root.txt` to `<storage>/homebrew/<TITLE_ID>/`, while routing `game/`, `shader_cache/`, and `*.ini` to `<storage>/<data_slug>/`.
- **`Send eboot.bin (Fast Update)`:**
  - If `eboot.bin` is already built locally, uploads only `eboot.bin` + `.ini` + `sce_sys` over FTP in **~15 seconds** without touching RomFS or saves.
  - If local output was deleted but your dump is selected, runs an `eboot_only` build (skipping RomFS/shaders on supported ports) and deploys `eboot.bin` automatically.
- **`Uninstall from PS5...` (Save-Safe):** Double-confirmed clean removal of loose game files or `.ffpkg` from your PS5 over FTP while **strictly preserving `saves/` and `/user/home/*/savedata*`**. Ideal for switching cleanly between `.ffpkg` and loose files.

### Mods, Saves & Logs, Artwork & Diagnostics
- **Mods Tab (Conditional per Port):** Appears automatically on ports with mod support (`totk`, `dkb`, etc.). Browse and download mods from GameBanana with full previews, stage local `.zip`/`.7z`/`.rar` mod archives, and upload/manage installed mods directly on PS5 over FTP.
- **Saves & Logs Tab:**
  - Export and import PS5 save backups (`<storage>/<data_slug>/saves/`).
  - Pull live PS5 runtime logs over FTP.
  - **1-Click GitHub Bug Report:** Whenever a build or FTP step fails, a **`Report Error on GitHub...`** button appears right next to the Build Log — generating a sanitized diagnostic `.zip` (including `hub_build.log` + PS5 logs with IPs/usernames redacted) and opening a pre-filled GitHub Issue.
- **Unified 1-Image Artwork Tab:** Pick a local cover image or fetch one by URL, adjust **Zoom / Offset X / Offset Y** with live previews, and apply in 1 click:
  - **Hub 2:3 Card:** Always rendered as **`Contain (Blurred Backdrop)`**.
  - **PS5 `icon0.png` (512×512) & `pic0`/`pic1` (1920×1080):** Always rendered as **`Cover (Fill Crop)`** and deployable directly to PS5 over FTP.
- **Built-In 1-Click Self-Updater (Windows & Linux):** Checks GitHub Releases automatically and updates from the top-left version pill (`~375 KB` Windows core patch or `~1.3 MB` Linux AppImage, SHA-256 verified) without re-downloading the full WSL2 bundle.
- **Headless Port Ready:** Automatically hides `Classic Builder ↗` on future headless ports (`has_gui: false`). See [`docs/PORT_CONTRACT.md`](docs/PORT_CONTRACT.md) for the headless port contract and private `local_ports.json` developer integration.

---

## Quick Start

### Windows 10 / 11
1. Enable **WSL2** once per PC (in an elevated PowerShell):
   ```powershell
   wsl --install --no-distribution
   ```
   *(Reboot if Windows prompts.)*
2. **Already on `v0.2.0` / `v0.2.1`?** Just open `PS5RecompHub.exe` and click the top-left **`↑ Update`** badge — it applies the tiny `~375 KB` core update automatically while keeping your `PS5RecompHub-v2` engine and caches intact.
3. **Fresh install:** Download and extract **`PS5RecompHub-v0.3.0-windows-x64.zip`** (or extract `v0.2.0` + self-update) from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases) and double-click **`PS5RecompHub.exe`**.
4. Configure your PS5 IP/port/SSD via the top-right **`PS5`** badge, open any game card, select your **Decrypted Game Dump**, and click **`Build PS5`** → **`Deploy to PS5 (FTP)`**.

### Linux (x86_64)
1. Download **`PS5RecompHub-v0.3.0-linux-x64.AppImage`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
2. Make it executable and launch:
   ```bash
   chmod +x PS5RecompHub-v0.3.0-linux-x64.AppImage
   ./PS5RecompHub-v0.3.0-linux-x64.AppImage
   ```
3. On first build (or via the top-right **`Linux · Install ps5-kit`** badge), the Hub automatically downloads and SHA-256-verifies shared `ps5-kit-v1` into `~/ps5-kit` from [`Cloudiny/ps5-kit`](https://github.com/Cloudiny/ps5-kit).
4. Future Hub updates install in 1 click directly from the top-left version badge.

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
  --out out/PS5RecompHub-v0.3.0-windows-x64.zip
```

---

## License, Forking & Attribution

Licensed under **GPL-3.0-or-later**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). No copyrighted game files, covers, ROMs, keys, or proprietary Sony SDK files are included.

**Forking / Adapting this project:** You are welcome to fork, modify, or adapt `PS5RecompHub`, provided you comply with **GPLv3 (Sections 4, 5, and 7(b))**:
- **Preserve original author credits & copyright notices** (`Cloudiny` / `https://github.com/Cloudiny/ps5-recomp-windows`) in the source tree, `NOTICE`, `README.md`, and visible UI attributions — do not strip or replace original credits.
- **Release derivative works under GPL-3.0-or-later** with full source code made available.
- **Clearly state your modifications** and do not misrepresent an unofficial fork as an official Cloudiny release.
