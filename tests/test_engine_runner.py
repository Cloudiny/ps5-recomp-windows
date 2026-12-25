# ps5-recomp-windows — Tests for hub/engine_runner.py, extract_appimage_linux, and wsl_entry_bridge hub modes.
# SPDX-License-Identifier: GPL-3.0-or-later
"""TDD tests for unified headless Family A/B/C engine runner, Linux extractor, and bridge."""

from __future__ import annotations

import ast
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PyQt6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import wsl_entry_bridge, wsl_runtime  # noqa: E402
from hub.catalog import PortEntry, set_custom_cover  # noqa: E402
from hub.engine_runner import (  # noqa: E402
    BUILD_STAGES,
    BuildRequest,
    EngineBuildWorker,
    EngineRunner,
    classify_build_stage,
    normalize_port_options,
)
from hub.ps5_ftp import PS5ConnectionConfig  # noqa: E402


def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


def _make_port(port_id: str, title_id: str, name: str = "Test Port") -> PortEntry:
    return PortEntry(
        id=port_id,
        title_id=title_id,
        name=name,
        series="Test",
        repo=f"Cloudiny/{port_id}-ps5-recomp",
        status="playable",
        resolution="1440p",
        fps="60 FPS",
        accent="#1a75ff",
        accent2="#f5c542",
    )


def test_build_stages_and_classify_build_stage_all_six_stages() -> None:
    assert BUILD_STAGES == ("Engine", "Dump", "Build", "Shaders", "Pack", "Deploy")
    assert EngineRunner is EngineBuildWorker

    # Stage 0: Engine
    assert classify_build_stage(2, "[AppImage] Extracting fefw.AppImage...") == 0
    assert classify_build_stage(5, "[SDK] Shared ps5-kit-v1 ready") == 0
    assert classify_build_stage(8, "Running readiness check") == 0

    # Stage 1: Dump
    assert classify_build_stage(12, "[1/7] Resolving game dump...") == 1
    assert classify_build_stage(18, "Reading unpacked ExeFS and RomFS dump") == 1

    # Stage 2: Build
    assert classify_build_stage(35, "Lifting Switch executable via recomp") == 2
    assert classify_build_stage(52, "Compiling C++ with clang and linking eboot.bin") == 2
    # Regression: subsdk / Lifting sdk / /dump/ output paths MUST NOT bounce back to Engine (0) or Dump (1)
    assert classify_build_stage(15, "[lift] Lifting sdk @ 0x7500000000 (50 shards)...") == 2
    assert classify_build_stage(15, "[ok] subsdk1: 15 TUs (built=15, cached=0) -> libfefw_subsdk1.a (11.2 MiB) in 79.9s") == 2
    assert classify_build_stage(15, "[lifted] Cross-compiling 6 PS5 lifted archives -> /mnt/f/fefw/dump/out/fefw/.work-PPSA99206/ps5_libs...") == 2
    # Regression: "PS5 build pipeline" must NOT falsely jump to Shaders (3)
    assert classify_build_stage(12, "[2/7] Running PS5FefwBuilder PS5 build pipeline...") != 3

    # Stage 3: Shaders
    assert classify_build_stage(70, "Translating Maxwell shaders to SPIR-V pipeline") == 3

    # Stage 4: Pack
    assert classify_build_stage(88, "[ffpkg] Packing All-in-One UFS2 .ffpkg...") == 4
    assert classify_build_stage(92, "Encoding 4K BC7 DDS artwork into sce_sys") == 4

    # Stage 5: Deploy
    assert classify_build_stage(96, "[Deploy] Uploading eboot.bin to PS5 via FTP") == 5


def test_normalize_port_options_family_a_b_c_and_custom_cover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)
    out_root = tmp_path / "out"
    dump_dir = tmp_path / "dump"
    dump_dir.mkdir()
    (dump_dir / "exefs").mkdir()
    (dump_dir / "romfs").mkdir()

    cover = tmp_path / "custom_cover.png"
    cover.write_bytes(b"png-bytes")
    set_custom_cover("fefw", cover)

    # Family A: fefw -> <out>/PPSA99206-vulkan, game_dir + game_input, pack_ffpkg, eboot_only, custom cover
    fefw = _make_port("fefw", "PPSA99206", "Fire Emblem: Fortune's Weave")
    req_a = BuildRequest(
        port=fefw,
        action="build",
        game_path=dump_dir,
        out_root=out_root,
        pack_ffpkg=True,
        eboot_only=True,
    )
    opt_a = normalize_port_options(req_a)
    assert opt_a["family"] == "A"
    assert opt_a["action"] == "build"
    assert Path(opt_a["title_dir"]).name == "PPSA99206-vulkan"
    assert opt_a["game_dir"] == str(dump_dir)
    assert opt_a["game_input"] == str(dump_dir)
    assert opt_a["pack_ffpkg"] is True
    assert opt_a["eboot_only"] is True
    assert opt_a["cover_image"] == str(cover)
    assert opt_a["logo_image"] is None

    # Family B: orbitals -> <out>/PPSA99201, shader_cache_dir, game_input, ffpkg -> build + pack_ffpkg=True
    orb = _make_port("orbitals", "PPSA99201", "Orbitals")
    req_b = BuildRequest(
        port=orb,
        action="ffpkg",
        game_path=dump_dir,
        out_root=out_root,
    )
    opt_b = normalize_port_options(req_b)
    assert opt_b["family"] == "B"
    assert opt_b["action"] == "build"
    assert opt_b["pack_ffpkg"] is True
    assert Path(opt_b["title_dir"]).name == "PPSA99201"
    assert opt_b["shader_cache_dir"] == str(out_root / "shader_cache")
    assert opt_b["game_input"] == str(dump_dir)

    # Family B check still populates title_dir strictly as PPSA99201
    opt_b_chk = normalize_port_options(BuildRequest(port=orb, action="check", out_root=out_root))
    assert Path(opt_b_chk["title_dir"]).name == "PPSA99201"

    # Family C: totk -> CLI args list
    totk = _make_port("totk", "PPSA99199", "Tears of the Kingdom")
    req_c = BuildRequest(
        port=totk,
        action="build",
        game_path=dump_dir,
        out_root=out_root,
        res="2560x1440",
        hz=120,
        frame_gen="fsr3",
    )
    opt_c = normalize_port_options(req_c)
    assert opt_c["family"] == "C"
    assert isinstance(opt_c["cli_args"], list)
    assert "--out" in opt_c["cli_args"]
    assert str(out_root) in opt_c["cli_args"]
    assert "--exefs" in opt_c["cli_args"]
    assert "--romfs" in opt_c["cli_args"]

    # Family C: when exefs_dir is None and BOTH game_path/romfs and romfs_dir exist, --romfs appears ONCE (using romfs_dir)
    custom_romfs = tmp_path / "custom_romfs"
    custom_romfs.mkdir()
    opt_c_override = normalize_port_options(
        BuildRequest(
            port=totk,
            action="build",
            game_path=dump_dir,
            romfs_dir=custom_romfs,
            out_root=out_root,
        )
    )
    cli_c = opt_c_override["cli_args"]
    assert cli_c.count("--romfs") == 1
    assert cli_c[cli_c.index("--romfs") + 1] == str(custom_romfs)
    assert "--exefs" in cli_c


def test_extract_appimage_linux_extracts_and_reuses_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)

    # Create a fake executable AppImage script that supports --appimage-extract
    extract_counter = tmp_path / "extract_count.txt"
    appimage = tmp_path / "fefw-ps5-recomp-x86_64.AppImage"
    appimage.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--appimage-extract\" ]; then\n"
        f"  echo x >> {str(extract_counter)!r}\n"
        "  mkdir -p squashfs-root/usr/share/fefw/builder\n"
        "  echo '# fake builder' > squashfs-root/usr/share/fefw/builder/__init__.py\n"
        "  echo '{\"slug\": \"fefw\", \"title_id\": \"PPSA99206\"}' > squashfs-root/usr/share/fefw/port_config.json\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    appimage.chmod(0o755)

    events: list[tuple[int, str]] = []
    first = wsl_runtime.extract_appimage_linux(appimage, progress=lambda p, m: events.append((p, m)))
    assert first.slug == "fefw"
    assert Path(first.linux_project_root).is_dir()
    assert (Path(first.linux_project_root) / "builder" / "__init__.py").is_file()
    assert first.windows_project_root == Path(first.linux_project_root)
    assert first.port_config["title_id"] == "PPSA99206"
    meta_path = first.windows_project_root.parents[3] / "meta.json"
    assert meta_path.is_file()
    assert len(extract_counter.read_text(encoding="utf-8").splitlines()) == 1

    # Second call with same AppImage must hit cache and NOT re-run --appimage-extract
    second = wsl_runtime.extract_appimage_linux(appimage, progress=lambda p, m: events.append((p, m)))
    assert second == first
    assert len(extract_counter.read_text(encoding="utf-8").splitlines()) == 1


def _write_fake_family_a_project(root: Path) -> None:
    b = root / "builder"
    b.mkdir(parents=True, exist_ok=True)
    (root / "port_config.json").write_text(
        json.dumps({"slug": "fefw", "title_id": "PPSA99206", "data_slug": "fefw-ps5"}),
        encoding="utf-8",
    )
    (b / "__init__.py").write_text(
        "APP_NAME = 'FEFW'\nENV_PREFIX = 'FEFW'\nPORT_SLUG = 'fefw'\nTITLE_ID = 'PPSA99206'\n",
        encoding="utf-8",
    )
    (b / "bundled_sdk.py").write_text("def installed_sdk(): return None\n", encoding="utf-8")
    (b / "build_cancel.py").write_text("CANCELLED_PREFIX = '__FEFW_CANCELLED__ '\n", encoding="utf-8")
    (b / "wsl_backend.py").write_text(
        "RESULT = 'FEFW_RESULT '\nPROGRESS = 'FEFW_PROGRESS '\n"
        "MARKER = 'fefw-builder-image-v2'\nMARKER_PATH = '/etc/fefw-builder-image'\n",
        encoding="utf-8",
    )
    (b / "wsl_entry.py").write_text(
        "import json, os, platform\n"
        "from pathlib import Path\n"
        "from builder.bundled_sdk import installed_sdk\n"
        "from builder.wsl_backend import MARKER, MARKER_PATH, PROGRESS, RESULT\n"
        "IMAGE_MARKER_PATH = Path(MARKER_PATH)\n"
        "def convert(d, p): raise RuntimeError('wslpath must not run on hub_linux')\n"
        "def dispatch(action, options):\n"
        "    if 'wsl2' not in platform.release().lower(): raise RuntimeError('WSL2 required')\n"
        "    if not IMAGE_MARKER_PATH.is_file() or IMAGE_MARKER_PATH.read_text().strip() != MARKER:\n"
        "        raise RuntimeError('Bad marker')\n"
        "    print(PROGRESS + json.dumps([15, '[1/7] Resolving game dump...']), flush=True)\n"
        "    print(PROGRESS + json.dumps([55, 'Compiling eboot.bin with clang']), flush=True)\n"
        "    tdir = Path(options['title_dir'])\n"
        "    tdir.mkdir(parents=True, exist_ok=True)\n"
        "    (tdir / 'eboot.bin').write_bytes(b'ELF')\n"
        "    return str(tdir / 'eboot.bin')\n",
        encoding="utf-8",
    )
    (b / "wsl_supervisor.py").write_text(
        "import json, sys, subprocess\n"
        "from pathlib import Path\n"
        "from builder.build_cancel import CANCELLED_PREFIX\n"
        "def linux_path(p): return Path(p)\n"
        "def supervise(options, cancel_file, child_command=None, convert=linux_path, *, action='build'):\n"
        "    if Path(convert(cancel_file)).exists():\n"
        "        print(CANCELLED_PREFIX + json.dumps('Cancelled early'), flush=True)\n"
        "        return 0\n"
        "    proc = subprocess.run(child_command, input=(json.dumps(options)+'\\n').encode(), check=False)\n"
        "    return proc.returncode\n",
        encoding="utf-8",
    )


def _write_fake_family_b_project(root: Path) -> None:
    b = root / "builder"
    b.mkdir(parents=True, exist_ok=True)
    (root / "port_config.json").write_text(
        json.dumps({"slug": "orbitals", "title_id": "PPSA99201", "data_slug": "orbitals-ps5"}),
        encoding="utf-8",
    )
    (b / "__init__.py").write_text(
        "APP_NAME = 'Orbitals'\nPORT_SLUG = 'orbitals'\nTITLE_ID = 'PPSA99201'\n",
        encoding="utf-8",
    )
    (b / "bundled_sdk.py").write_text("def installed_sdk(): return None\n", encoding="utf-8")
    (b / "build_cancel.py").write_text("CANCELLED = 'ORBITALS_CANCELLED '\n", encoding="utf-8")
    (b / "wsl_backend.py").write_text(
        "RESULT = 'ORBITALS_RESULT '\nPROGRESS = 'ORBITALS_PROGRESS '\n"
        "MARKER = 'orbitals-builder-image-v2'\nMARKER_PATH = '/etc/orbitals-builder-image'\n",
        encoding="utf-8",
    )
    (b / "wsl_entry.py").write_text(
        "import json, platform\n"
        "from pathlib import Path\n"
        "from builder.wsl_backend import PROGRESS, RESULT\n"
        "def convert(d, p): raise RuntimeError('wslpath must not run on hub_linux')\n"
        "def dispatch(action, options):\n"
        "    if action not in ('check', 'build', 'artwork'):\n"
        "        raise ValueError('Unknown WSL operation')\n"
        "    if 'wsl2' not in platform.release().lower(): raise RuntimeError('WSL2 required')\n"
        "    tdir = Path(options['title_dir'])\n"
        "    assert tdir.name == 'PPSA99201'\n"
        "    print(PROGRESS + json.dumps([40, 'Compiling Orbitals']), flush=True)\n"
        "    tdir.mkdir(parents=True, exist_ok=True)\n"
        "    (tdir / 'eboot.bin').write_bytes(b'ORB')\n"
        "    return str(tdir / 'eboot.bin')\n",
        encoding="utf-8",
    )
    # Intentionally NO action= parameter in supervise()!
    (b / "wsl_supervisor.py").write_text(
        "import json, subprocess\n"
        "from pathlib import Path\n"
        "from builder.build_cancel import CANCELLED\n"
        "def linux_path(p): return Path(p)\n"
        "def supervise(options, cancel_file, child_command=None, convert=linux_path):\n"
        "    if Path(convert(cancel_file)).exists():\n"
        "        print(CANCELLED + json.dumps('Orbitals cancelled'), flush=True)\n"
        "        return 0\n"
        "    proc = subprocess.run(child_command, input=(json.dumps(options)+'\\n').encode(), check=False)\n"
        "    return proc.returncode\n",
        encoding="utf-8",
    )


def _write_fake_family_c_project(root: Path, *, interactive: bool = False) -> None:
    b = root / "builder"
    b.mkdir(parents=True, exist_ok=True)
    (root / "port_config.json").write_text(
        json.dumps({"slug": "totk", "title_id": "PPSA99199", "data_slug": "totk-ps5"}),
        encoding="utf-8",
    )
    (b / "__init__.py").write_text(
        "APP_NAME = 'TOTK'\nENV_PREFIX = 'TOTK'\nPORT_SLUG = 'totk-ps5'\n"
        "from pathlib import Path\nPROJECT_ROOT = Path(__file__).resolve().parent.parent\n",
        encoding="utf-8",
    )
    (b / "bundled_sdk.py").write_text("def installed_sdk(**kw): return None\n", encoding="utf-8")
    (b / "wsl_backend.py").write_text(
        "DISTRO = 'TOTK-v2'\nUSER = 'totk'\nMARKER = 'totk-builder-image-v2'\n"
        "MARKER_PATH = '/etc/totk-builder-image'\n",
        encoding="utf-8",
    )
    body = (
        "import platform\n"
        "from pathlib import Path\n"
        "from builder.bundled_sdk import installed_sdk\n"
        "from builder.wsl_backend import MARKER, MARKER_PATH\n"
        "def convert_win_to_wsl(p, **kw): raise RuntimeError('wslpath must not run')\n"
        "def dispatch(cli_args, *, sdk_archive_win=None):\n"
        "    if 'wsl2' not in platform.release().lower(): raise RuntimeError('WSL2 required')\n"
    )
    if interactive:
        body += (
            "    print('Select game archive layout:', flush=True)\n"
            "    input('Enter number: ')\n"
            "    return 1\n"
        )
    else:
        body += (
            "    print('[totk] Extracting romfs dump...', flush=True)\n"
            "    print('[totk] Compiling shaders to SPIR-V...', flush=True)\n"
            "    out_idx = cli_args.index('--out') + 1 if '--out' in cli_args else -1\n"
            "    if out_idx > 0:\n"
            "        tdir = Path(cli_args[out_idx]) / 'PPSA99199'\n"
            "        tdir.mkdir(parents=True, exist_ok=True)\n"
            "        (tdir / 'eboot.bin').write_bytes(b'TOTK')\n"
            "    return 0\n"
        )
    (b / "wsl_entry.py").write_text(body, encoding="utf-8")


def test_wsl_entry_bridge_hub_linux_normalizes_family_a_b_c_and_preserves_legacy(
    tmp_path: Path,
) -> None:
    bridge = Path(wsl_entry_bridge.__file__).resolve()
    sdk_dir = tmp_path / "ps5-kit"
    (sdk_dir / "tools" / "bin").mkdir(parents=True)
    (sdk_dir / "tools" / "bin" / "clang").write_text("fake", encoding="utf-8")
    (sdk_dir / "kit").mkdir(parents=True)
    (sdk_dir / "kit" / "kit.json").write_text("{}", encoding="utf-8")

    # 1. Family A hub_linux
    fam_a = tmp_path / "fam_a"
    _write_fake_family_a_project(fam_a)
    out_a = tmp_path / "out_a"
    req_a = {
        "action": "build",
        "cancel_file": str(tmp_path / "cancel_a"),
        "options": {"title_dir": str(out_a / "PPSA99206-vulkan"), "shader_cache_dir": str(out_a / "shader_cache")},
    }
    env = os.environ.copy()
    env["PS5_UNIVERSAL_SDK_DIR"] = str(sdk_dir)
    env["PYTHONPATH"] = str(ROOT)
    res_a = subprocess.run(
        [sys.executable, "-u", str(bridge), "hub_linux", "build"],
        cwd=str(fam_a),
        input=json.dumps(req_a) + "\n",
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    prog_a = [json.loads(ln[len("__HUB_PROGRESS__ ") :]) for ln in res_a.stdout.splitlines() if ln.startswith("__HUB_PROGRESS__ ")]
    res_lines_a = [json.loads(ln[len("__HUB_RESULT__ ") :]) for ln in res_a.stdout.splitlines() if ln.startswith("__HUB_RESULT__ ")]
    assert len(prog_a) >= 2
    assert res_lines_a and res_lines_a[-1]["ok"] is True
    assert Path(res_lines_a[-1]["title_dir"]).name == "PPSA99206-vulkan"

    # Legacy entry mode usage still rejects unknown modes cleanly and preserves legacy behavior
    bad_legacy = subprocess.run(
        [sys.executable, "-u", str(bridge), "unknown_mode"],
        cwd=str(fam_a),
        input="{}\n",
        capture_output=True,
        text=True,
        env=env,
    )
    assert bad_legacy.returncode == 1
    assert "Unknown bridge mode" in bad_legacy.stdout

    # 2. Family B hub_linux (action='ffpkg' mapped + no action= param in supervise() + cancelled mode)
    fam_b = tmp_path / "fam_b"
    _write_fake_family_b_project(fam_b)
    out_b = tmp_path / "out_b"
    cancel_b = tmp_path / "cancel_b"
    cancel_b.write_text("keep", encoding="ascii")
    req_b = {
        "action": "ffpkg",
        "cancel_file": str(cancel_b),
        "options": {"title_dir": str(out_b / "PPSA99201"), "shader_cache_dir": str(out_b / "shader_cache"), "pack_ffpkg": True},
    }
    res_b = subprocess.run(
        [sys.executable, "-u", str(bridge), "hub_linux", "ffpkg"],
        cwd=str(fam_b),
        input=json.dumps(req_b) + "\n",
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    cancel_lines = [json.loads(ln[len("__HUB_CANCELLED__ ") :]) for ln in res_b.stdout.splitlines() if ln.startswith("__HUB_CANCELLED__ ")]
    assert cancel_lines and "Orbitals cancelled" in cancel_lines[-1]["message"]

    # 3. Family C hub_linux (cli_args + interactive prompt fail-fast pointing to Classic Builder)
    fam_c = tmp_path / "fam_c"
    _write_fake_family_c_project(fam_c, interactive=False)
    out_c = tmp_path / "out_c"
    req_c = {
        "action": "build",
        "cli_args": ["--out", str(out_c)],
        "options": {"title_dir": str(out_c / "PPSA99199")},
    }
    res_c = subprocess.run(
        [sys.executable, "-u", str(bridge), "hub_linux", "build"],
        cwd=str(fam_c),
        input=json.dumps(req_c) + "\n",
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    prog_c = [json.loads(ln[len("__HUB_PROGRESS__ ") :]) for ln in res_c.stdout.splitlines() if ln.startswith("__HUB_PROGRESS__ ")]
    res_lines_c = [json.loads(ln[len("__HUB_RESULT__ ") :]) for ln in res_c.stdout.splitlines() if ln.startswith("__HUB_RESULT__ ")]
    assert any("SPIR-V" in p["message"] for p in prog_c)
    assert res_lines_c and res_lines_c[-1]["ok"] is True

    fam_c_prompt = tmp_path / "fam_c_prompt"
    _write_fake_family_c_project(fam_c_prompt, interactive=True)
    res_cp = subprocess.run(
        [sys.executable, "-u", str(bridge), "hub_linux", "build"],
        cwd=str(fam_c_prompt),
        input=json.dumps(req_c) + "\n",
        capture_output=True,
        text=True,
        env=env,
    )
    assert res_cp.returncode != 0
    assert "Classic Builder" in res_cp.stdout


def test_engine_runner_has_no_top_level_posix_imports() -> None:
    src = (ROOT / "hub" / "engine_runner.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden = {"fcntl", "termios", "pty", "pwd", "grp", "resource"}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden


def test_engine_build_worker_streams_progress_and_runs_stage6_auto_deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)
    app = QCoreApplication.instance() or QCoreApplication([])

    fam_a = tmp_path / "fam_a"
    _write_fake_family_a_project(fam_a)
    sdk_dir = tmp_path / "ps5-kit"
    (sdk_dir / "tools" / "bin").mkdir(parents=True)
    (sdk_dir / "tools" / "bin" / "clang").write_text("fake", encoding="utf-8")
    monkeypatch.setenv("PS5_SDK_SRC", str(sdk_dir))

    # Create valid extracted appimage object pointing to fam_a
    extracted = wsl_runtime.ExtractedAppImage(
        cache_id="fefw-test",
        appimage_sha256="abc",
        slug="fefw",
        linux_project_root=str(fam_a),
        windows_project_root=fam_a,
        port_config={"slug": "fefw", "title_id": "PPSA99206", "data_slug": "fefw-ps5"},
    )

    deploy_calls: list[tuple[str, str, Path]] = []

    def _fake_deploy_title(cfg, title_id, data_slug, title_dir, **kwargs):
        deploy_calls.append((title_id, data_slug, Path(title_dir)))
        return {"title_id": title_id, "uploaded": ["eboot.bin"]}

    monkeypatch.setattr("hub.engine_runner.deploy_title", _fake_deploy_title)
    monkeypatch.setattr("hub.engine_runner.ensure_linux_ps5_kit", lambda progress=None: sdk_dir)

    out_root = tmp_path / "build_out"
    req = BuildRequest(
        port=_make_port("fefw", "PPSA99206", "FEFW"),
        action="build",
        out_root=out_root,
        extracted=extracted,
        auto_deploy=True,
        ps5_config=PS5ConnectionConfig(host="192.168.1.50", port=2121),
    )

    stages: list[tuple[int, str]] = []
    finished: list[dict[str, Any]] = []
    failed: list[str] = []

    worker = EngineBuildWorker(req)
    worker.stage_changed.connect(lambda idx, name: stages.append((idx, name)))
    worker.finished_ok.connect(finished.append)
    worker.failed.connect(failed.append)
    worker.start()
    while worker.isRunning():
        app.processEvents()
        worker.wait(20)
    app.processEvents()

    assert not failed
    assert len(finished) == 1
    assert any(idx == 5 and name == "Deploy" for idx, name in stages)
    assert len(deploy_calls) == 1
    assert deploy_calls[0][0] == "PPSA99206"
    assert deploy_calls[0][1] == "fefw-ps5"


def test_engine_build_worker_linux_process_group_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("Linux process-group cancel test")
    _isolated_env(tmp_path, monkeypatch)
    app = QCoreApplication.instance() or QCoreApplication([])

    slow_proj = tmp_path / "slow_proj"
    b = slow_proj / "builder"
    b.mkdir(parents=True)
    (slow_proj / "port_config.json").write_text(json.dumps({"slug": "fefw", "title_id": "PPSA99206"}), encoding="utf-8")
    (b / "__init__.py").write_text("APP_NAME='FEFW'\nENV_PREFIX='FEFW'\nPORT_SLUG='fefw'\nTITLE_ID='PPSA99206'\n", encoding="utf-8")
    (b / "bundled_sdk.py").write_text("def installed_sdk(): return None\n", encoding="utf-8")
    (b / "build_cancel.py").write_text("CANCELLED_PREFIX='__FEFW_CANCELLED__ '\n", encoding="utf-8")
    (b / "wsl_backend.py").write_text("RESULT='FEFW_RESULT '\nPROGRESS='FEFW_PROGRESS '\nMARKER='m'\nMARKER_PATH='/tmp/m'\n", encoding="utf-8")
    (b / "wsl_entry.py").write_text(
        "import json, time\n"
        "from builder.wsl_backend import PROGRESS\n"
        "def dispatch(action, options):\n"
        "    print(PROGRESS + json.dumps([25, 'Compiling slowly...']), flush=True)\n"
        "    time.sleep(30)\n"
        "    return 'done'\n",
        encoding="utf-8",
    )

    sdk_dir = tmp_path / "ps5-kit"
    (sdk_dir / "tools" / "bin").mkdir(parents=True)
    (sdk_dir / "tools" / "bin" / "clang").write_text("fake", encoding="utf-8")
    monkeypatch.setenv("PS5_SDK_SRC", str(sdk_dir))
    monkeypatch.setattr("hub.engine_runner.ensure_linux_ps5_kit", lambda progress=None: sdk_dir)

    extracted = wsl_runtime.ExtractedAppImage(
        cache_id="slow-test",
        appimage_sha256="abc",
        slug="fefw",
        linux_project_root=str(slow_proj),
        windows_project_root=slow_proj,
        port_config={"slug": "fefw", "title_id": "PPSA99206"},
    )
    req = BuildRequest(
        port=_make_port("fefw", "PPSA99206", "FEFW"),
        action="build",
        out_root=tmp_path / "out",
        extracted=extracted,
    )
    cancelled_msgs: list[str] = []
    worker = EngineBuildWorker(req)
    worker.cancelled.connect(cancelled_msgs.append)
    worker.progress.connect(lambda pct, msg: worker.request_cancel("keep") if pct >= 25 else None)
    worker.start()
    while worker.isRunning():
        app.processEvents()
        worker.wait(20)
    app.processEvents()

    assert len(cancelled_msgs) == 1


def test_stage6_ffpkg_auto_deploy_falls_back_to_host_out_ffpkg_and_bridge_converts_cancel_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolated_env(tmp_path, monkeypatch)
    app = QCoreApplication.instance() or QCoreApplication([])

    # 1. Stage 6 .ffpkg fallback: result_payload["ffpkg_path"] is a WSL Linux path (non-existent on host),
    #    while host norm["out_ffpkg"] exists on disk -> EngineBuildWorker deploys host out_ffpkg!
    fam_a = tmp_path / "fam_a_ffpkg"
    _write_fake_family_a_project(fam_a)
    out_root = tmp_path / "build_out_ffpkg"
    out_root.mkdir(parents=True)
    host_ffpkg = out_root / "PPSA99206.ffpkg"
    host_ffpkg.write_bytes(b"HOST_FFPKG_DATA")

    # Patch fake wsl_entry to return a non-existent WSL-style Linux path as ffpkg_path
    (fam_a / "builder" / "wsl_entry.py").write_text(
        "import json, platform\n"
        "from pathlib import Path\n"
        "from builder.wsl_backend import PROGRESS\n"
        "def dispatch(action, options):\n"
        "    print(PROGRESS + json.dumps([88, 'Packing .ffpkg']), flush=True)\n"
        "    return '/mnt/c/nonexistent/wsl/path/PPSA99206.ffpkg'\n",
        encoding="utf-8",
    )

    sdk_dir = tmp_path / "ps5-kit"
    (sdk_dir / "tools" / "bin").mkdir(parents=True)
    (sdk_dir / "tools" / "bin" / "clang").write_text("fake", encoding="utf-8")
    monkeypatch.setenv("PS5_SDK_SRC", str(sdk_dir))
    monkeypatch.setattr("hub.engine_runner.ensure_linux_ps5_kit", lambda progress=None: sdk_dir)

    extracted = wsl_runtime.ExtractedAppImage(
        cache_id="fefw-ffpkg",
        appimage_sha256="abc",
        slug="fefw",
        linux_project_root=str(fam_a),
        windows_project_root=fam_a,
        port_config={"slug": "fefw", "title_id": "PPSA99206", "data_slug": "fefw-ps5"},
    )
    ffpkg_deploys: list[tuple[str, Path]] = []
    monkeypatch.setattr(
        "hub.engine_runner.deploy_ffpkg",
        lambda cfg, tid, p, **kw: (ffpkg_deploys.append((tid, Path(p))), {"mode": "ffpkg", "uploaded": [str(p)]})[1],
    )
    monkeypatch.setattr(
        "hub.engine_runner.deploy_title",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("deploy_title must not run when host out_ffpkg exists")),
    )

    req = BuildRequest(
        port=_make_port("fefw", "PPSA99206", "FEFW"),
        action="build",
        out_root=out_root,
        extracted=extracted,
        pack_ffpkg=True,
        auto_deploy=True,
        ps5_config=PS5ConnectionConfig(host="192.168.1.50", port=2121),
    )
    finished: list[dict[str, Any]] = []
    failed: list[str] = []
    worker = EngineBuildWorker(req)
    worker.finished_ok.connect(finished.append)
    worker.failed.connect(failed.append)
    worker.start()
    while worker.isRunning():
        app.processEvents()
        worker.wait(20)
    app.processEvents()
    assert not failed
    assert len(finished) == 1
    assert ffpkg_deploys == [("PPSA99206", host_ffpkg)]

    # 2. wsl_entry_bridge.run_hub_supervisor(native_linux=False) converts cancel_file_raw via wsl_supervisor.linux_path
    fam_cancel = tmp_path / "fam_cancel_wsl"
    _write_fake_family_a_project(fam_cancel)
    real_cancel = tmp_path / "real_cancel_flag"
    real_cancel.write_text("discard", encoding="ascii")
    (fam_cancel / "builder" / "wsl_supervisor.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "from builder.build_cancel import CANCELLED_PREFIX\n"
        f"REAL_CANCEL = Path({str(real_cancel)!r})\n"
        "def linux_path(p):\n"
        "    if str(p).startswith('C:\\\\'):\n"
        "        return REAL_CANCEL\n"
        "    return Path(p)\n"
        "def supervise(options, cancel_file, child_command=None, convert=linux_path, *, action='build'):\n"
        "    print(CANCELLED_PREFIX + json.dumps({'message': 'Cancelled via converted path'}), flush=True)\n"
        "    return 0\n",
        encoding="utf-8",
    )
    bridge = Path(wsl_entry_bridge.__file__).resolve()
    env = os.environ.copy()
    env["PS5_UNIVERSAL_SDK_DIR"] = str(sdk_dir)
    env["PYTHONPATH"] = str(ROOT)
    # Run a short inline script calling run_hub_supervisor(..., native_linux=False)
    # after creating a temporary marker so _patch_port_modules_hub passes.
    res = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import io, json, sys\n"
                "from pathlib import Path\n"
                "from hub import wsl_entry_bridge as b\n"
                f"b.UNIVERSAL_MARKER_PATH = Path({str(tmp_path / 'marker')!r})\n"
                "b.UNIVERSAL_MARKER_PATH.write_text(b.UNIVERSAL_MARKER + '\\n', encoding='ascii')\n"
                "payload = {'action': 'build', 'cancel_file': 'C:\\\\temp\\\\cancel.flag', 'options': {'title_dir': '/tmp/t'}}\n"
                f"rc = b.run_hub_supervisor('build', payload, Path({str(bridge)!r}), native_linux=False)\n"
                "raise SystemExit(rc)\n"
            ),
        ],
        cwd=str(fam_cancel),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    cancel_lines = [
        json.loads(ln[len("__HUB_CANCELLED__ ") :])
        for ln in res.stdout.splitlines()
        if ln.startswith("__HUB_CANCELLED__ ")
    ]
    assert cancel_lines and cancel_lines[-1]["mode"] == "clean"


# --- Stage-weighted display progress (fixes 15% stuck badge + absurd ETA) ---
def test_progress_tracker_advances_past_builder_static_pct():
    from hub.engine_runner import BuildProgressTracker

    t = BuildProgressTracker()
    # Builder keeps reporting a static 15% for every log line of its pipeline.
    p0 = t.update(15, "[2/7] Running PS5FefwBuilder PS5 build pipeline...")
    p1 = t.update(15, "[lift] Lifting main @ 0x7100000000 (153 shards)...")
    p2 = t.update(15, "[ok] Built signed FEFW PS5 FSELF: /x/eboot.bin (181.93 MiB)")
    p3 = t.update(15, "[romfs] Packing monolithic RomFS -> /x/fefw.nup...")
    assert p0 <= p1 <= p2 <= p3
    assert t.stage == 4
    assert p3 >= 85  # Pack stage floor, never stuck at 15%


def test_progress_tracker_is_monotonic_and_capped():
    from hub.engine_runner import BuildProgressTracker

    t = BuildProgressTracker()
    seen = [
        t.update(40, "[lift] Lifting sdk @ 0x75 (50 shards)..."),
        t.update(5, "[1/7] Resolving game dump..."),
        t.update(10, "[ok] rtld   :   2 TUs (built=2, cached=0) -> librtld.a"),
        t.update(99, "[romfs] Packing monolithic RomFS"),
        t.update(99, "[romfs] Packing monolithic RomFS"),
    ]
    assert seen == sorted(seen)
    assert max(seen) <= 99


def test_progress_tracker_build_subprogress_from_archives():
    from hub.engine_runner import BuildProgressTracker

    t = BuildProgressTracker()
    for mod in ("main", "sdk", "subsdk0", "rtld"):
        t.update(15, f"[lift] Cached {mod} (/w/lift/{mod})")
    before = t.update(15, "[lifted] Cross-compiling 4 PS5 lifted archives -> /w/ps5_libs...")
    mid = t.update(15, "[ok] rtld   :   2 TUs (built=0, cached=2) -> librtld.a (0.1 MiB) in 1.2s")
    mid2 = t.update(15, "[ok] sdk    :  51 TUs (built=0, cached=51) -> libsdk.a (53.4 MiB) in 47.6s")
    assert before < mid < mid2 < 80


# --- Headless ports & local_ports.json private dev overlay ---
def test_local_ports_overlay_merges_and_overrides(tmp_path, monkeypatch):
    import json
    from hub import catalog

    lp = tmp_path / "local_ports.json"
    lp.write_text(
        json.dumps(
            [
                {
                    "id": "secretport",
                    "title_id": "PPSA99999",
                    "name": "Secret Dev Port",
                    "repo": None,
                    "status": "wip",
                    "has_gui": False,
                    "local_project_root": "/tmp/secretport",
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(catalog, "local_ports_path", lambda: lp)
    entries, _live = catalog.load_catalog(prefer_live=False)
    found = [e for e in entries if e.id == "secretport"]
    assert len(found) == 1
    assert found[0].has_gui is False
    assert found[0].local_project_root == "/tmp/secretport"
    assert "LOCAL DEV" in found[0].badges


def test_resolve_extracted_uses_local_project_root(tmp_path):
    import json
    from hub.catalog import PortEntry
    from hub.engine_runner import BuildRequest, EngineBuildWorker

    proj = tmp_path / "my_private_port"
    (proj / "builder").mkdir(parents=True)
    (proj / "port_config.json").write_text(json.dumps({"slug": "mypriv", "has_gui": False}), encoding="utf-8")

    port = PortEntry(
        id="mypriv",
        title_id="PPSA99998",
        name="My Private Port",
        series="",
        repo=None,
        status="wip",
        resolution="",
        fps="",
        accent="#1a75ff",
        accent2="#f5c542",
        has_gui=False,
        local_project_root=str(proj),
    )
    worker = EngineBuildWorker(BuildRequest(port=port, action="check"))
    ext = worker._resolve_extracted()
    assert ext.linux_project_root == str(proj)
    assert ext.slug == "mypriv"
    assert ext.port_config.get("has_gui") is False


def test_port_has_classic_gui_hides_for_headless_ports(tmp_path):
    from hub.catalog import PortEntry
    from hub.game_workspace import GameWorkspaceWidget

    headless_dir = tmp_path / "headless_port"
    (headless_dir / "builder").mkdir(parents=True)

    p_headless_flag = PortEntry(
        id="fefw", title_id="PPSA99206", name="FEFW", series="", repo=None,
        status="playable", resolution="", fps="", accent="#1a75ff", accent2="#f5c542",
        has_gui=False,
    )
    assert GameWorkspaceWidget._port_has_classic_gui(p_headless_flag, {}) is False

    p_local_no_gui = PortEntry(
        id="priv", title_id="PPSA99999", name="Priv", series="", repo=None,
        status="wip", resolution="", fps="", accent="#1a75ff", accent2="#f5c542",
        local_project_root=str(headless_dir),
    )
    assert GameWorkspaceWidget._port_has_classic_gui(p_local_no_gui, {}) is False

    (headless_dir / "builder" / "gui.py").write_text("# gui\n", encoding="utf-8")
    assert GameWorkspaceWidget._port_has_classic_gui(p_local_no_gui, {}) is True
    assert GameWorkspaceWidget._port_has_classic_gui(p_local_no_gui, {"headless": True}) is False


def test_ffpkg_warning_popup_handles_port_without_version_attr(monkeypatch):
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from hub.catalog import PortEntry
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])

    port = PortEntry(
        id="fefw", title_id="PPSA99206", name="Fire Emblem: Fortune's Weave",
        series="Fire Emblem", repo="Cloudiny/fefw-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#d97706", accent2="#f5c542",
    )
    ws = GameWorkspaceWidget()
    ws.set_port(port)
    seen = []

    # Single-file .ffpkg build option is removed from the workspace UI (loose files only)
    assert ws._ffpkg_check.isVisible() is False
    assert ws._ffpkg_check.isEnabled() is False
    assert ws._ffpkg_check.isChecked() is False
    hint = ws._ffpkg_hint_lbl.text().lower()
    assert "loose files" in hint and "ps5" in hint and "not be supported" in hint
    ws.close()


def test_default_out_for_dump_uses_parent_sibling_out_and_no_double_nesting(tmp_path):
    from PyQt6.QtWidgets import QApplication
    from hub.catalog import PortEntry
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])
    dump_dir = tmp_path / "eow" / "dump"
    dump_dir.mkdir(parents=True)
    nup_file = dump_dir / "game.nup"
    nup_file.write_bytes(b"NUP")

    assert GameWorkspaceWidget._default_out_for_dump(str(dump_dir)) == str(tmp_path / "eow" / "out")
    assert GameWorkspaceWidget._default_out_for_dump(str(nup_file)) == str(tmp_path / "eow" / "out")

    port = PortEntry(
        id="eow", title_id="PPSA99203", name="Echoes of Wisdom",
        series="Zelda", repo="Cloudiny/eow-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#38bdf8", accent2="#f5c542",
    )
    ws = GameWorkspaceWidget()
    ws.set_port(port)
    ws._out_edit.setText(str(tmp_path / "eow" / "out"))
    assert ws._resolved_out_root() == tmp_path / "eow" / "out"
    ws.close()


def test_deploy_poka_yoke_blocks_deploy_without_built_output(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from hub.catalog import PortEntry
    from hub.game_workspace import GameWorkspaceWidget

    _app = QApplication.instance() or QApplication([])
    out_dir = tmp_path / "eow" / "out"
    out_dir.mkdir(parents=True)

    port = PortEntry(
        id="eow", title_id="PPSA99203", name="Echoes of Wisdom",
        series="Zelda", repo="Cloudiny/eow-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#38bdf8", accent2="#f5c542",
    )
    ws = GameWorkspaceWidget()
    ws.set_port(port)
    ws._dump_edit.clear()
    ws._out_edit.setText(str(out_dir))
    assert ws._deploy_btn.isEnabled() is False
    assert ws._fast_update_btn.isEnabled() is False

    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: shown.append(a[1]))
    ws._start_smart_deploy()
    assert shown == ["Build Required First"]
    assert ws._progress_bar.state() == "idle"

    # Once eboot.bin exists, deploy buttons enable automatically
    tdir = out_dir / "PPSA99203-vulkan"
    tdir.mkdir(parents=True)
    (tdir / "eboot.bin").write_bytes(b"ELF")
    ws._refresh_deploy_buttons_state()
    assert ws._deploy_btn.isEnabled() is True
    assert ws._fast_update_btn.isEnabled() is True
    ws.close()


def test_estimate_build_disk_space_loose_vs_ffpkg_and_blocks_low_space(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from hub.catalog import PortEntry
    from hub.engine_runner import estimate_build_disk_space
    from hub import game_workspace as gw

    dump = tmp_path / "game" / "dump"
    (dump / "romfs").mkdir(parents=True)
    (dump / "romfs" / "data.bin").write_bytes(b"X" * (10 * 1024 * 1024))  # 10 MiB
    out = tmp_path / "game" / "out"
    out.mkdir(parents=True)

    gib = 1024**3
    # 2.5 GiB free: enough for loose (~2.01 GiB), NOT enough for .ffpkg (~3.02 GiB)
    fake_du = lambda _p: SimpleNamespace(total=100 * gib, used=97 * gib, free=int(2.5 * gib))
    est_loose = estimate_build_disk_space(dump, out, pack_ffpkg=False, disk_usage=fake_du)
    est_ffpkg = estimate_build_disk_space(dump, out, pack_ffpkg=True, disk_usage=fake_du)
    assert est_loose.enough is True
    assert est_ffpkg.enough is False
    assert est_ffpkg.required_bytes > est_loose.required_bytes

    _app = QApplication.instance() or QApplication([])
    port = PortEntry(
        id="eow", title_id="PPSA99203", name="Echoes of Wisdom",
        series="Zelda", repo="Cloudiny/eow-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#38bdf8", accent2="#f5c542",
    )
    ws = gw.GameWorkspaceWidget()
    ws.set_port(port)
    ws._dump_edit.setText(str(dump))
    ws._out_edit.setText(str(out))

    warnings = []
    monkeypatch.setattr(gw, "estimate_build_disk_space", lambda *a, **kw: est_ffpkg)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: warnings.append((a[1], a[2])))
    monkeypatch.setattr(gw, "EngineBuildWorker", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not start")))
    ws._start_build("build")
    assert len(warnings) == 1
    assert warnings[0][0] == "Not Enough Disk Space"
    assert "Loose files" in warnings[0][1]
    ws.close()


def test_fast_update_builds_eboot_only_when_no_local_eboot_exists(tmp_path, monkeypatch):
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import QApplication
    from hub.catalog import PortEntry
    from hub.ps5_ftp import PS5ConnectionConfig
    from hub import game_workspace as gw

    _app = QApplication.instance() or QApplication([])
    dump = tmp_path / "eow" / "dump"
    dump.mkdir(parents=True)
    out = tmp_path / "eow" / "out"
    out.mkdir(parents=True)

    port = PortEntry(
        id="eow", title_id="PPSA99203", name="Echoes of Wisdom",
        series="Zelda", repo="Cloudiny/eow-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#38bdf8", accent2="#f5c542",
    )
    ws = gw.GameWorkspaceWidget()
    ws.set_port(port)
    ws.set_ps5_config(PS5ConnectionConfig(host="10.0.0.195", port=2121, storage_root="/mnt/ext1"))
    ws._dump_edit.setText(str(dump))
    ws._out_edit.setText(str(out))

    # Full Deploy stays blocked, while Send eboot.bin (Fast Update) is enabled!
    assert ws._deploy_btn.isEnabled() is False
    assert ws._fast_update_btn.isEnabled() is True

    captured = []

    class _FakeWorker(QObject):
        stage_changed = pyqtSignal(int, str)
        progress = pyqtSignal(int, str)
        log_line = pyqtSignal(str)
        finished_ok = pyqtSignal(dict)
        failed = pyqtSignal(str)
        cancelled = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, req, parent=None):
            super().__init__(parent)
            captured.append(req)

        def start(self):
            pass

        def isRunning(self):
            return False

    monkeypatch.setattr(gw, "EngineBuildWorker", _FakeWorker)
    ws._fast_update_btn.click()
    assert len(captured) == 1
    assert captured[0].eboot_only is True
    assert captured[0].fast_update is True
    assert captured[0].auto_deploy is True
    assert captured[0].include_shaders is False
    assert captured[0].pack_ffpkg is False
    ws.close()


def test_normalize_port_options_prefers_source_cover_over_blurred_hub_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Port builders must receive source_cover.png (clean), never hub_card.png (blurred 2:3)."""
    _isolated_env(tmp_path, monkeypatch)
    from PIL import Image
    from hub.artwork import apply_port_cover, source_cover_path
    from hub.catalog import get_custom_cover

    raw_cover = tmp_path / "eow_wide.png"
    Image.new("RGB", (1920, 1080), (40, 140, 220)).save(raw_cover, format="PNG")
    apply_port_cover("eow", raw_cover)

    # Hub card is stored as custom cover (2:3 contain), while source_cover.png is the clean original
    hub_card = get_custom_cover("eow")
    src_cover = source_cover_path("eow")
    assert hub_card is not None and hub_card.name == "hub_card.png"
    assert src_cover is not None and src_cover.name == "source_cover.png"

    opts = normalize_port_options(BuildRequest(port=_make_port("eow", "PPSA99203", "EoW")))
    assert opts["cover_image"] == str(src_cover)


def test_family_c_eboot_only_and_python_abi_site_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Family C forwards --eboot-only (skipping shaders) and never prepends mismatched Python ABI wheels."""
    _isolated_env(tmp_path, monkeypatch)
    from hub import wsl_entry_bridge

    totk = _make_port("totk", "PPSA99199", "TOTK")
    opts = normalize_port_options(BuildRequest(port=totk, eboot_only=True, include_shaders=True))
    assert "--eboot-only" in opts["cli_args"]
    assert "--pretranslate-shaders" not in opts["cli_args"]

    derived = wsl_entry_bridge._derive_family_c_cli_args("build", {"eboot_only": True, "include_shaders": True})
    assert "--eboot-only" in derived
    assert "--pretranslate-shaders" not in derived

    # ABI-mismatched python3.99/site-packages must be appended at the END of sys.path, never index 0
    proj = tmp_path / "totk_proj"
    cur_sp = proj / "python" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    other_sp = proj / "python" / "lib" / "python3.99" / "site-packages"
    cur_sp.mkdir(parents=True)
    other_sp.mkdir(parents=True)
    orig_sys_path = list(sys.path)
    orig_pp = os.environ.get("PYTHONPATH")
    try:
        wsl_entry_bridge._prepare_port_env(proj)
        assert sys.path.index(str(cur_sp)) < sys.path.index(str(other_sp))
        assert sys.path[-1] == str(other_sp)
    finally:
        sys.path[:] = orig_sys_path
        if orig_pp is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = orig_pp


def test_resolve_extracted_updates_stale_cached_appimage_and_supports_offline_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EngineBuildWorker checks latest GitHub release even when an older AppImage is cached."""
    import hub.engine_runner as er
    from hub.catalog import PortEntry, ReleaseAsset
    from hub.wsl_runtime import ExtractedAppImage

    old_app = tmp_path / "ps5totkbuilder-v0.1.13-linux-x64.AppImage"
    new_app = tmp_path / "ps5totkbuilder-v0.1.14-linux-x64.AppImage"
    old_app.write_bytes(b"old")
    new_app.write_bytes(b"new")

    port = PortEntry(
        id="totk",
        title_id="PPSA99199",
        name="TOTK",
        series="",
        repo="Cloudiny/totk-ps5-recomp",
        status="playable",
        resolution="",
        fps="",
        accent="#1a75ff",
        accent2="#f5c542",
    )

    extracted_seen: list[Path] = []

    def fake_extract(path: Path, **_kw):
        extracted_seen.append(path)
        return ExtractedAppImage(
            cache_id=path.stem,
            appimage_sha256="deadbeef",
            slug="totk",
            linux_project_root="/tmp/totk",
            windows_project_root=tmp_path,
            port_config={},
        )

    monkeypatch.setattr(er, "cached_appimage_for", lambda _pid: ("v0.1.13", old_app))
    monkeypatch.setattr(er, "ensure_linux_ps5_kit", lambda **_kw: tmp_path)
    monkeypatch.setattr(er, "extract_appimage_linux", fake_extract)
    monkeypatch.setattr(er, "extract_appimage_windows", fake_extract)

    # 1. Online: newer v0.1.14 release must replace stale cached v0.1.13
    monkeypatch.setattr(
        er,
        "resolve_latest_appimage",
        lambda _repo, **_kw: ReleaseAsset(
            tag="v0.1.14",
            name=new_app.name,
            url="https://example.invalid/new.AppImage",
            size=3,
        ),
    )
    monkeypatch.setattr(er, "download_appimage", lambda _pid, _asset, **_kw: new_app)

    worker = er.EngineBuildWorker(er.BuildRequest(port=port, action="build"))
    worker._resolve_extracted()
    assert extracted_seen[-1] == new_app

    # 2. Offline / rate-limit: must cleanly fall back to cached v0.1.13
    monkeypatch.setattr(
        er,
        "resolve_latest_appimage",
        lambda _repo, **_kw: (_ for _ in ()).throw(OSError("network unreachable")),
    )
    worker._resolve_extracted()
    assert extracted_seen[-1] == old_app

    # 3. Offline with NO cached AppImage: must raise a clear RuntimeError
    monkeypatch.setattr(er, "cached_appimage_for", lambda _pid: None)
    with pytest.raises(RuntimeError, match="Cloudiny/totk-ps5-recomp"):
        worker._resolve_extracted()


def test_orbitals_family_b_forwards_eboot_only_and_varkw_bridge(tmp_path, monkeypatch):
    import types
    import hub.engine_runner as er

    port = PortEntry(
        id="orbitals",
        title_id="PPSA99201",
        name="Orbitals",
        series="",
        repo="Cloudiny/orb-ps5-recomp",
        status="playable",
        resolution="1080p / 1440p",
        fps="30 FPS / 60 FG2X",
        accent="#8b5cf6",
        accent2="#06b6d4",
        data_slug="orbitals-ps5",
        has_gui=False,
        supports_framegen=True,
        supports_fps_hud=False,
        supports_hud_position=False,
    )
    req = BuildRequest(
        port=port,
        action="build",
        out_root=tmp_path / "out",
        game_path=tmp_path / "game",
        eboot_only=True,
        storage_root="/mnt/ext1",
        res="2560x1440",
        hz=30,
        frame_gen="2x",
    )
    opts = er.normalize_port_options(req, {"family": "B"})
    assert opts["eboot_only"] is True
    assert opts["storage_root"] == "/mnt/ext1"
    assert opts["resolution"] == "1440"
    assert "fps_hud" not in opts
    assert "fps_hud_pos" not in opts
    assert "frame_gen" not in opts

    # Now test wsl_entry_bridge.run_hub_entry with both **kwargs (v0.3.0+) and fixed kwargs (<v0.3.0)
    monkeypatch.chdir(tmp_path)
    captured: list[dict[str, Any]] = []

    def fake_builder_setup(has_varkw: bool):
        builder_mod = types.ModuleType("builder")
        builder_mod.PORT_SLUG = "orbitals"
        builder_mod.TITLE_ID = "PPSA99201"
        cli_mod = types.ModuleType("builder.cli")
        if has_varkw:
            def run_full_build(*, game_input=None, title_dir=None, **_ignored):
                return title_dir
        else:
            def run_full_build(*, game_input=None, title_dir=None):
                return title_dir
        cli_mod.run_full_build = run_full_build
        wsl_backend_mod = types.ModuleType("builder.wsl_backend")
        wsl_backend_mod.PROGRESS = "__PROG__"
        wsl_backend_mod.RESULT = "__RES__"
        wsl_entry_mod = types.ModuleType("builder.wsl_entry")
        wsl_entry_mod.dispatch = lambda action, opt: captured.append(dict(opt)) or {"ok": True}
        monkeypatch.setitem(sys.modules, "builder", builder_mod)
        monkeypatch.setitem(sys.modules, "builder.cli", cli_mod)
        monkeypatch.setitem(sys.modules, "builder.wsl_backend", wsl_backend_mod)
        monkeypatch.setitem(sys.modules, "builder.wsl_entry", wsl_entry_mod)
        monkeypatch.setattr(
            wsl_entry_bridge,
            "_patch_port_modules_hub",
            lambda **_kw: (builder_mod, wsl_backend_mod, wsl_entry_mod),
        )

    fake_builder_setup(True)
    rc = wsl_entry_bridge.run_hub_entry("build", dict(opts), native_linux=True)
    assert rc == 0
    assert captured[-1]["eboot_only"] is True
    assert captured[-1]["storage_root"] == "/mnt/ext1"
    assert captured[-1]["out_ffpkg"] == str(tmp_path / "out" / "PPSA99201.ffpkg")

    fake_builder_setup(False)
    rc2 = wsl_entry_bridge.run_hub_entry("build", dict(opts), native_linux=True)
    assert rc2 == 0
    assert "eboot_only" not in captured[-1]
    assert "storage_root" not in captured[-1]
    assert "out_ffpkg" not in captured[-1]


def test_find_decrypted_dump_dirs_case_insensitive_nested_and_updates(tmp_path: Path) -> None:
    """Case-insensitive ExeFS/RomFS, nested title dirs, updates/ overlay, and direct ExeFS/ pointer."""
    # 1. Windows/NxDumpTool casing: ExeFS + RomFS
    d1 = tmp_path / "case_dump"
    (d1 / "ExeFS").mkdir(parents=True)
    (d1 / "ExeFS" / "main").write_bytes(b"NSO0")
    (d1 / "RomFS").mkdir(parents=True)
    ex1, rm1 = wsl_entry_bridge.find_decrypted_dump_dirs(d1)
    assert ex1 == d1 / "ExeFS"
    assert rm1 == d1 / "RomFS"

    # 2. Nested 1 level: <root>/<title_id>/ExeFS + RomFS
    d2 = tmp_path / "nested_dump"
    (d2 / "0100F2C0115B6000" / "ExeFS").mkdir(parents=True)
    (d2 / "0100F2C0115B6000" / "ExeFS" / "main").write_bytes(b"NSO0")
    (d2 / "0100F2C0115B6000" / "RomFS").mkdir(parents=True)
    ex2, rm2 = wsl_entry_bridge.find_decrypted_dump_dirs(d2)
    assert ex2 == d2 / "0100F2C0115B6000" / "ExeFS"
    assert rm2 == d2 / "0100F2C0115B6000" / "RomFS"

    # 3. Nested 2 levels with updates/ overlay: prefers updates/<ver>/ExeFS and falls back to base/romfs
    d3 = tmp_path / "split_update_dump"
    (d3 / "base" / "exefs").mkdir(parents=True)
    (d3 / "base" / "exefs" / "main").write_bytes(b"NSO0-base")
    (d3 / "base" / "romfs").mkdir(parents=True)
    (d3 / "updates" / "v1.2.1" / "ExeFS").mkdir(parents=True)
    (d3 / "updates" / "v1.2.1" / "ExeFS" / "main").write_bytes(b"NSO0-upd")
    ex3, rm3 = wsl_entry_bridge.find_decrypted_dump_dirs(d3)
    assert ex3 == d3 / "updates" / "v1.2.1" / "ExeFS"
    assert rm3 == d3 / "base" / "romfs"

    # 4. Direct pointer to ExeFS/ finds sibling RomFS/
    ex4, rm4 = wsl_entry_bridge.find_decrypted_dump_dirs(d1 / "ExeFS")
    assert ex4 == d1 / "ExeFS"
    assert rm4 == d1 / "RomFS"

    # 5. Empty folder returns (None, None)
    empty = tmp_path / "empty_dump"
    empty.mkdir()
    assert wsl_entry_bridge.find_decrypted_dump_dirs(empty) == (None, None)


def test_family_c_cli_args_and_diagnostics_handle_mixed_case_and_missing_exefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOTK #17/#20: ExeFS/RomFS mixed case passes --exefs/--romfs; missing exefs fails clearly."""
    from hub.diagnostics import validate_dump_dir

    _isolated_env(tmp_path, monkeypatch)
    dump = tmp_path / "totk_dump"
    (dump / "ExeFS").mkdir(parents=True)
    (dump / "ExeFS" / "main").write_bytes(b"NSO0")
    (dump / "RomFS").mkdir(parents=True)

    # _derive_family_c_cli_args (inside WSL2 bridge)
    args = wsl_entry_bridge._derive_family_c_cli_args(
        "build",
        {"game_dir": str(dump), "title_dir": str(tmp_path / "out" / "PPSA99199")},
    )
    assert "--exefs" in args and args[args.index("--exefs") + 1] == str(dump / "ExeFS")
    assert "--romfs" in args and args[args.index("--romfs") + 1] == str(dump / "RomFS")

    # normalize_port_options (host engine_runner)
    totk = _make_port("totk", "PPSA99199", "Tears of the Kingdom")
    opt = normalize_port_options(
        BuildRequest(port=totk, action="build", game_path=dump, out_root=tmp_path / "out")
    )
    cli = opt["cli_args"]
    assert "--exefs" in cli and cli[cli.index("--exefs") + 1] == str(dump / "ExeFS")
    assert "--romfs" in cli and cli[cli.index("--romfs") + 1] == str(dump / "RomFS")

    # Missing exefs raises actionable RuntimeError instead of letting cli.py exit 2 silently
    bad_dump = tmp_path / "bad_dump"
    bad_dump.mkdir()
    (bad_dump / "game.nsp").write_bytes(b"fake")
    with pytest.raises(RuntimeError, match="Could not find a decrypted 'exefs/' folder"):
        wsl_entry_bridge._derive_family_c_cli_args(
            "build",
            {"game_dir": str(bad_dump), "title_dir": str(tmp_path / "out" / "PPSA99199")},
        )

    # deploy_only does not require exefs/
    deploy_args = wsl_entry_bridge._derive_family_c_cli_args(
        "build",
        {"game_dir": str(bad_dump), "title_dir": str(tmp_path / "out" / "PPSA99199"), "deploy_only": True},
    )
    assert "--exefs" not in deploy_args

    # diagnostics.validate_dump_dir passes mixed-case, nested, and direct ExeFS/ without error
    chk_mixed = validate_dump_dir(dump)
    assert chk_mixed.status == "ok"
    assert "ExeFS" in chk_mixed.detail and "RomFS" in chk_mixed.detail

    chk_direct = validate_dump_dir(dump / "ExeFS")
    assert chk_direct.status == "ok"
    assert "ExeFS" in chk_direct.detail and "RomFS" in chk_direct.detail


def test_family_c_nup_and_nx_containers_wsl_remapping_and_fast_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TOTK #20: decrypted .nup/.nx files and single-container dirs emit --nup; bad files fail fast."""
    from hub.diagnostics import validate_dump_dir
    from hub.wsl_runtime import _collect_windows_dump_groups, _remap_norm_to_wsl_dump

    _isolated_env(tmp_path, monkeypatch)
    totk = _make_port("totk", "PPSA99199", "Tears of the Kingdom")

    # 1. Direct .nup and .nx files (mixed case)
    for fname in ("totk.nup", "totk_v121.NX"):
        f = tmp_path / fname
        f.write_bytes(b"NUP0-dummy")

        args = wsl_entry_bridge._derive_family_c_cli_args(
            "build",
            {"game_dir": str(f), "title_dir": str(tmp_path / "out" / "PPSA99199")},
        )
        assert "--nup" in args and args[args.index("--nup") + 1] == str(f)
        assert "--exefs" not in args

        opt = normalize_port_options(
            BuildRequest(port=totk, action="build", game_path=f, out_root=tmp_path / "out")
        )
        cli = opt["cli_args"]
        assert "--nup" in cli and cli[cli.index("--nup") + 1] == str(f)
        assert "--exefs" not in cli

        # Windows WSL2 streaming groups + UNC remapping rewrite --nup too
        groups, is_single = _collect_windows_dump_groups(opt)
        assert is_single is True
        assert groups == [(f.parent, [f.name], ".")]
        remapped = _remap_norm_to_wsl_dump(
            opt,
            unc_cache_root=r"\\wsl.localhost\PS5RecompHub-v2\home\ps5builder\.cache\ps5recomp-hub\dumps\totk",
            groups=groups,
            is_single_file=is_single,
        )
        expected_unc = rf"\\wsl.localhost\PS5RecompHub-v2\home\ps5builder\.cache\ps5recomp-hub\dumps\totk\{f.name}"
        assert remapped["game_dir"] == expected_unc
        assert remapped["cli_args"][remapped["cli_args"].index("--nup") + 1] == expected_unc

    # 2. Folder containing a single .nx file (no exefs/)
    nup_dir = tmp_path / "nx_folder"
    nup_dir.mkdir()
    single_nx = nup_dir / "game_decrypted.nx"
    single_nx.write_bytes(b"NX-dummy")
    (nup_dir / "readme.txt").write_text("notes", encoding="utf-8")

    opt_dir = normalize_port_options(
        BuildRequest(port=totk, action="build", game_path=nup_dir, out_root=tmp_path / "out")
    )
    assert opt_dir["cli_args"][opt_dir["cli_args"].index("--nup") + 1] == str(single_nx)
    # Streaming only picks the single .nx file, not unrelated folder clutter
    g_dir, is_single_dir = _collect_windows_dump_groups(opt_dir)
    assert is_single_dir is True
    assert g_dir == [(nup_dir, ["game_decrypted.nx"], ".")]

    args_dir = wsl_entry_bridge._derive_family_c_cli_args(
        "build",
        {"game_dir": str(nup_dir), "title_dir": str(tmp_path / "out" / "PPSA99199")},
    )
    assert args_dir[args_dir.index("--nup") + 1] == str(single_nx)

    # 3. Unsupported single files fail fast BEFORE WSL2 streaming
    zip_file = tmp_path / "dump.zip"
    zip_file.write_bytes(b"PK\x03\x04")
    with pytest.raises(ValueError, match="Unsupported game dump file"):
        normalize_port_options(
            BuildRequest(port=totk, action="build", game_path=zip_file, out_root=tmp_path / "out")
        )
    with pytest.raises(RuntimeError, match="Unsupported game dump file"):
        wsl_entry_bridge._derive_family_c_cli_args(
            "build",
            {"game_dir": str(zip_file), "title_dir": str(tmp_path / "out" / "PPSA99199")},
        )

    # 4. diagnostics.validate_dump_dir accepts .nx (file and folder) and rejects encrypted .xci
    assert validate_dump_dir(single_nx).status == "ok"
    assert validate_dump_dir(nup_dir).status == "ok"
    xci = tmp_path / "game.xci"
    xci.write_bytes(b"HEAD")
    assert validate_dump_dir(xci).status == "fail"


def test_oom_sigkill_hint_and_safe_shader_worker_capping() -> None:
    """Issue #11: cap shader workers by WSL2 RAM and surface actionable .wslconfig hint on SIGKILL."""
    # RAM-aware worker capping (~1.8 GiB/worker)
    assert wsl_entry_bridge.compute_safe_shader_workers(6.5, cpu_cores=12) == 3
    assert wsl_entry_bridge.compute_safe_shader_workers(4.0, cpu_cores=12) == 2
    assert wsl_entry_bridge.compute_safe_shader_workers(1.5, cpu_cores=12) == 1
    assert wsl_entry_bridge.compute_safe_shader_workers(32.0, cpu_cores=12) == 6
    assert wsl_entry_bridge.compute_safe_shader_workers(None, cpu_cores=12) == 2

    # SIGKILL error gets Windows .wslconfig hint (idempotent) or Linux hint
    sigkill_err = "subprocess.CalledProcessError: Command '[...ps5_shader_prep...]' died with <Signals.SIGKILL: 9>."
    win_msg = wsl_entry_bridge.format_oom_hint(sigkill_err, is_windows=True)
    assert ".wslconfig" in win_msg and "swap=8GB" in win_msg and "wsl --shutdown" in win_msg
    assert wsl_entry_bridge.format_oom_hint(win_msg, is_windows=True) == win_msg

    lin_msg = wsl_entry_bridge.format_oom_hint(sigkill_err, is_windows=False)
    assert "PS5_SHADER_WORKERS=2" in lin_msg

    # Non-OOM errors stay untouched
    plain = "RuntimeError: missing file"
    assert wsl_entry_bridge.format_oom_hint(plain, is_windows=True) == plain


def test_empty_shader_cache_pack_guard(tmp_path: Path) -> None:
    """Empty (0-byte or 0-entry TKSPACK1/NXSPACK1) shader-cache.pack fails fast before deploy."""
    import struct
    from hub.ps5_ftp import inspect_shader_pack_file, validate_built_shader_packs

    # 1. 0-byte file -> rejected
    empty_pack = tmp_path / "empty.pack"
    empty_pack.write_bytes(b"")
    err_zero = inspect_shader_pack_file(empty_pack)
    assert err_zero is not None and "0 bytes" in err_zero

    # 2. TKSPACK1 with count=0 -> rejected
    zero_count_pack = tmp_path / "zero_count.pack"
    zero_count_pack.write_bytes(b"TKSPACK1" + struct.pack("<II", 0, 0))
    err_cnt = inspect_shader_pack_file(zero_count_pack)
    assert err_cnt is not None and "0 translated shaders" in err_cnt

    # 3. NXSPACK1 truncated header -> rejected
    trunc_pack = tmp_path / "trunc.pack"
    trunc_pack.write_bytes(b"NXSPACK1\x00\x00")
    err_trunc = inspect_shader_pack_file(trunc_pack)
    assert err_trunc is not None and "truncated" in err_trunc

    # 4. Valid TKSPACK1 with count=42 -> accepted
    valid_pack = tmp_path / "valid.pack"
    valid_pack.write_bytes(b"TKSPACK1" + struct.pack("<II", 42, 0) + b"\x00" * 64)
    assert inspect_shader_pack_file(valid_pack) is None

    # 5. validate_built_shader_packs catches sibling data_<slug>/shader-cache/shader-cache.pack
    out_root = tmp_path / "build_out"
    title_dir = out_root / "PPSA99202-vulkan"
    title_dir.mkdir(parents=True)
    sib_sc = out_root / "data_hwai_ps5" / "shader-cache"
    sib_sc.mkdir(parents=True)
    (sib_sc / "shader-cache.pack").write_bytes(b"TKSPACK1" + struct.pack("<II", 0, 0))
    sib_err = validate_built_shader_packs(title_dir, data_slug="hwai-ps5")
    assert sib_err is not None and "0 translated shaders" in sib_err

    # 6. Replacing with non-empty pack clears the error
    (sib_sc / "shader-cache.pack").write_bytes(b"TKSPACK1" + struct.pack("<II", 12, 0))
    assert validate_built_shader_packs(title_dir, data_slug="hwai-ps5") is None




