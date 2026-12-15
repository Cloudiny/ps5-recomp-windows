# PS5RecompHub — Universal Windows 10/11 & Linux Hub

**One hub. Every Cloudiny PS5 Static Recompilation.**

![PS5RecompHub 3D Carousel](assets/hub-preview.jpg)

`PS5RecompHub` replaces per-game `~750 MB` Windows builder ZIPs with a single, universal desktop launcher for **Windows 10/11** and **Linux** that auto-syncs with **[cloudiny.github.io](https://cloudiny.github.io)** and runs **any port's lightweight `~15–26 MB` Linux `.AppImage`**.

> Official Catalog: **https://cloudiny.github.io** · Author: **https://github.com/Cloudiny** · Shared SDK: **https://github.com/Cloudiny/ps5-kit**

---

## Why PS5RecompHub?

- **One shared runtime on Windows 10/11:** Install once (`PS5RecompHub-v2` offline WSL2 distro + shared `ps5-kit-v1` + embedded Python 3.14 / PyQt6) — never duplicate `750 MB` per game.
- **100% Native on Linux (~1.1 MB AppImage):** Runs natively with zero WSL overhead, automatic 1-click `~/ps5-kit` installation, and direct `.AppImage` launching.
- **100% Linux ↔ Windows Parity:** Every fix, shader update, or Fast Update shipped in a game's Linux `.AppImage` works immediately on Windows with zero separate Windows build step.
- **Zero interference with personal WSL:** Runs strictly inside its own isolated `PS5RecompHub-v2` distribution (`--user ps5builder`), never modifying Ubuntu or other personal WSL distros.
- **3D Collector Carousel & Grid View:** Browse all 9+ official ports by **Title ID (`PPSAxxxxx`)** or **Game Name**, attach optional local cover art per card, or test any local/WIP build via **+ Local .AppImage**.

---

## Quick Start

### Windows 10 / 11
1. Make sure **WSL2** is enabled on Windows (once per PC, in an elevated PowerShell):
   ```powershell
   wsl --install --no-distribution
   ```
   *(Reboot if Windows prompts.)*
2. Download and extract **`PS5RecompHub-v0.1.0-windows-x64.zip`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
3. Double-click **`PS5RecompHub.exe`**.
4. Pick any game card (e.g. **`PPSA99206` — Fire Emblem: Fortune's Weave**) and click **Launch →** (or click **+ Local .AppImage**).
   - First launch imports `PS5RecompHub-v2` and unpacks the bundled `ps5-kit-v1` automatically.
   - Then it downloads the port's `~15–26 MB` Linux `.AppImage` (SHA-256 verified), extracts it cleanly inside WSL2 ext4, and opens that port's native PS5 Builder GUI!
   - Built PS5 output bundles are saved to `<PS5RecompHub_folder>\out\<TITLE_ID>-vulkan\` by default (or any folder you choose via `Browse...`).

### Linux (x86_64)
1. Download **`PS5RecompHub-v0.1.0-linux-x64.AppImage`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
2. Make it executable and launch:
   ```bash
   chmod +x PS5RecompHub-v0.1.0-linux-x64.AppImage
   ./PS5RecompHub-v0.1.0-linux-x64.AppImage
   ```
3. If `~/ps5-kit` isn't installed yet, click the top-right **`Linux · Install ps5-kit`** badge for automatic 1-click download & SHA-256 verification from [`Cloudiny/ps5-kit`](https://github.com/Cloudiny/ps5-kit).

---

## Keyboard Shortcuts

- `←` / `→` or mouse wheel — Browse the 3D Carousel
- `Enter` — Launch the centered port
- `G` — Toggle **3D Carousel** ↔ **Grid View**
- `Ctrl+F` — Focus search (filter by Title ID or game name)
- Top-right image icon on any card — Set a custom local cover image (right-click to reset)

---

## Packaging from Source (Maintainers)

```bash
# Linux AppImage (~1.1 MB)
python3 scripts/make_linux_appimage.py

# Windows 10/11 Offline ZIP (~717 MB, requires Pillow + lief==0.17.6)
python3 scripts/build_universal_rootfs.py \
  --src /path/to/base-wsl-rootfs.tar \
  --out build/wsl-rootfs.tar

python3 scripts/make_windows_hub.py \
  --cache build/windows-downloads \
  --rootfs build/wsl-rootfs.tar \
  --rootfs-sha256 build/wsl-rootfs.tar.sha256 \
  --package-manifest /path/to/wsl-rootfs-packages.txt \
  --sdk-archive /path/to/ps5-kit-v1.tar.zst \
  --out out/PS5RecompHub-v0.1.0-windows-x64.zip
```

---

## License

GPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE](NOTICE). No copyrighted game files, covers, ROMs, keys, or proprietary Sony SDK files are included.
