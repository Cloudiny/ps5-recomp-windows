# PS5RecompHub — Universal Windows 10/11 & Linux Hub

**One hub. Every Cloudiny PS5 Static Recompilation.**

![PS5RecompHub 3D Carousel](assets/hub-preview-v0.2.0.jpg)

`PS5RecompHub` replaces per-game `~750 MB` Windows builder ZIPs with a single, universal desktop launcher for **Windows 10/11** and **Linux** that auto-syncs with **[cloudiny.github.io](https://cloudiny.github.io)** and runs **any port's lightweight `~15–26 MB` Linux `.AppImage`**.

> Official Catalog: **https://cloudiny.github.io** · Author: **https://github.com/Cloudiny** · Shared SDK: **https://github.com/Cloudiny/ps5-kit**

---

## Why PS5RecompHub?

- **Built-in 1-Click Self-Updater (Windows & Linux):** Shows your current version (`v0.2.0`) in the header, checks GitHub Releases automatically on startup, and updates directly from inside the app — replacing the `~1.1 MB` Linux `.AppImage` atomically or applying a tiny `~200 KB` core update on Windows (SHA-256 verified, zero need to re-download the 717 MB WSL2 ZIP).
- **One shared runtime on Windows 10/11:** Install once (`PS5RecompHub-v2` offline WSL2 distro + shared `ps5-kit-v1` + embedded Python 3.14 / PyQt6) — never duplicate `750 MB` per game.
- **100% Native on Linux (~1.1 MB AppImage):** Runs natively with zero WSL overhead, automatic `~/ps5-kit` installation on first launch (shared automatically across all ports), and direct `.AppImage` launching.
- **100% Linux ↔ Windows Parity:** Every fix, shader update, or Fast Update shipped in a game's Linux `.AppImage` works immediately on Windows with zero separate Windows build step.
- **Zero interference with personal WSL:** Runs strictly inside its own isolated `PS5RecompHub-v2` distribution (`--user ps5builder`), never modifying Ubuntu or other personal WSL distros.
- **2:3 3D Collector Carousel, Live GitHub Stars & PS5 Gameplay Previews:** Smooth 60 FPS 2-layer cached 3D tilt cards with live `★` GitHub Stars, clickable `PS5 Hardware Capture` YouTube gameplay previews, `Repository ↗` links, optional custom local cover art per card, Grid View, and **+ Local .AppImage** support.

---

## Quick Start

### Windows 10 / 11
1. Make sure **WSL2** is enabled on Windows (once per PC, in an elevated PowerShell):
   ```powershell
   wsl --install --no-distribution
   ```
   *(Reboot if Windows prompts.)*
2. Download and extract **`PS5RecompHub-v0.2.0-windows-x64.zip`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
3. Double-click **`PS5RecompHub.exe`**.
4. Pick any game card (e.g. **`PPSA99206` — Fire Emblem: Fortune's Weave**) and click **Launch →** (or click **+ Local .AppImage**).
   - First launch imports `PS5RecompHub-v2` and unpacks the bundled `ps5-kit-v1` automatically.
   - Then it downloads the port's `~15–26 MB` Linux `.AppImage` (SHA-256 verified), extracts it cleanly inside WSL2 ext4, and opens that port's native PS5 Builder GUI!
   - Built PS5 output bundles are saved to `<PS5RecompHub_folder>\out\<TITLE_ID>-vulkan\` by default (or any folder you choose via `Browse...`).
   - Future Hub updates install directly from the top-left **`↑ Update`** button (~200 KB core patch) without re-downloading the full ZIP.

### Linux (x86_64)
1. Download **`PS5RecompHub-v0.2.0-linux-x64.AppImage`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
2. Make it executable and launch:
   ```bash
   chmod +x PS5RecompHub-v0.2.0-linux-x64.AppImage
   ./PS5RecompHub-v0.2.0-linux-x64.AppImage
   ```
3. On your first **Launch →** (or by clicking the top-right **`Linux · Install ps5-kit`** badge), the Hub automatically downloads and SHA-256-verifies shared `ps5-kit-v1` into `~/ps5-kit` from [`Cloudiny/ps5-kit`](https://github.com/Cloudiny/ps5-kit) — reused automatically by every port you open afterwards.
4. Future Hub updates can be applied in 1 click directly from the top-left version badge.

---

## Keyboard Shortcuts

- `←` / `→`, mouse wheel, or click-drag — Browse the 3D Carousel
- `Enter` — Launch the centered port
- `G` — Toggle **3D Carousel** ↔ **Grid View**
- `Ctrl+F` — Focus search (filter by Title ID or game name)
- Hover top-right image icon (or right-click any card) — Set or reset a custom local cover image

---

## Packaging from Source (Maintainers)

```bash
# Linux AppImage (~1.1 MB)
python3 scripts/make_linux_appimage.py

# Windows lightweight Core Update ZIP (~190 KB, for in-app self-updates)
python3 scripts/make_windows_hub.py --core-only

# Windows 10/11 Full Offline ZIP (~717 MB + core-update ZIP, requires Pillow + lief==0.17.6)
python3 scripts/build_universal_rootfs.py \
  --src /path/to/base-wsl-rootfs.tar \
  --out build/wsl-rootfs.tar

python3 scripts/make_windows_hub.py \
  --cache build/windows-downloads \
  --rootfs build/wsl-rootfs.tar \
  --rootfs-sha256 build/wsl-rootfs.tar.sha256 \
  --package-manifest /path/to/wsl-rootfs-packages.txt \
  --sdk-archive /path/to/ps5-kit-v1.tar.zst \
  --out out/PS5RecompHub-v0.2.0-windows-x64.zip
```

---

## License

GPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE](NOTICE). No copyrighted game files, covers, ROMs, keys, or proprietary Sony SDK files are included.
