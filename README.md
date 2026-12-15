# PS5RecompHub — Universal Windows 10/11 Runner

**One Windows install. Every Cloudiny PS5 Static Recompilation.**

`PS5RecompHub` replaces per-game `~750 MB` Windows builder ZIPs with a single, 100% offline Windows 10/11 runtime (`PS5RecompHub-v2` WSL2 distro + shared [`Cloudiny/ps5-kit`](https://github.com/Cloudiny/ps5-kit) + embedded Python 3.14 / PyQt6) that downloads and launches **any port's lightweight `~15–26 MB` Linux `.AppImage`** natively on Windows.

> Official Catalog: **https://cloudiny.github.io** · Author: **https://github.com/Cloudiny**

---

## Why a Universal Windows Runner?

- **Install once, run every port:** Only one shared WSL2 distribution (`PS5RecompHub-v2`) and one shared `ps5-kit-v1` (~263 MB) — never duplicate `750 MB` per game.
- **100% parity with Linux AppImages:** Every hotfix published to a game's Linux `.AppImage` works immediately on Windows with zero separate Windows build step.
- **Zero interference with personal WSL:** Runs strictly inside its own isolated `PS5RecompHub-v2` distribution (`--user ps5builder`), never modifying Ubuntu or other personal WSL distros.
- **3D Collector's Carousel & Grid Hub:** Browse all official ports by **Title ID (`PPSAxxxxx`)** or **Game Name**, add optional local cover art per card, or launch any local/WIP `.AppImage` directly via **+ Local .AppImage**.

---

## Quick Start (Windows 10 / 11)

1. Make sure **WSL2** is enabled on Windows (once per PC, in an elevated PowerShell):
   ```powershell
   wsl --install --no-distribution
   ```
   *(Reboot if Windows asks.)*
2. Download and extract **`PS5RecompHub-v0.1.0-windows-x64.zip`** from [Releases](https://github.com/Cloudiny/ps5-recomp-windows/releases).
3. Double-click **`PS5RecompHub.exe`**.
4. Pick any game card (e.g. **`PPSA99206` — Fire Emblem: Fortune's Weave**) and click **Launch →** (or click **+ Local .AppImage** to run a local build).
   - First launch imports `PS5RecompHub-v2` and unpacks the bundled `ps5-kit-v1` once automatically.
   - Then it downloads the port's `~15–26 MB` Linux `.AppImage` (SHA-256 verified), extracts it cleanly inside WSL2 ext4, and opens that port's native PS5 Builder GUI!

> **Tip for fast PS5 updates:** Leave `.ffpkg` unchecked during early port updates so you can push `eboot.bin` / `.ini` patches in seconds via **Fast Update** without re-uploading 25+ GB of RomFS.

---

## Keyboard Shortcuts

- `←` / `→` or mouse wheel — Browse the 3D Carousel
- `Enter` — Launch the centered port
- `G` — Toggle **3D Carousel** ↔ **Grid View**
- `Ctrl+F` — Focus search (filter by Title ID or game name)
- Top-right image icon on any card — Set a custom local cover image (right-click to reset to steelbook)

---

## Packaging from Source (Maintainers)

```bash
# 1. Generate procedural icon
python3 scripts/generate_hub_icon.py

# 2. Retarget a verified Ubuntu 24.04 PS5 WSL2 rootfs into PS5RecompHub-v2
python3 scripts/build_universal_rootfs.py \
  --src /path/to/base-wsl-rootfs.tar \
  --out build/wsl-rootfs.tar

# 3. Package the self-contained offline Windows x64 ZIP (requires Pillow + lief==0.17.6)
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
