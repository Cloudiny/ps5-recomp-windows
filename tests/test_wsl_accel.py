# ps5-recomp-windows — Tests for WSL ext4 output staging, dump read cache & engine relocation.
# SPDX-License-Identifier: GPL-3.0-or-later
"""TDD tests for hub/wsl_accel.py, bridge integration, classifier tokens and move_wsl_distro."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import wsl_accel, wsl_entry_bridge, wsl_runtime  # noqa: E402
from hub.engine_runner import BuildProgressTracker, classify_build_stage  # noqa: E402

DISTRO = "PS5RecompHub-v2"
GIB = 1024**3


@pytest.fixture
def fake_mnt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the drvfs automount root (/mnt) and WSL caches into tmp_path."""
    mnt = tmp_path / "mnt"
    (mnt / "f").mkdir(parents=True)
    monkeypatch.setattr(wsl_accel, "DRVFS_ROOT", str(mnt))
    monkeypatch.setattr(wsl_accel, "CACHE_ROOT", tmp_path / "home" / ".cache" / "ps5recomp-hub")
    return mnt


def _unc(path: Path) -> str:
    return "\\\\wsl.localhost\\" + DISTRO + str(path).replace("/", "\\")


# ---------------------------------------------------------------- path helpers
def test_to_linux_path_and_drvfs_detection(fake_mnt: Path) -> None:
    assert wsl_accel.to_linux_path("F:\\fefw\\dump\\out") == f"{fake_mnt}/f/fefw/dump/out"
    assert wsl_accel.to_linux_path("F:/fefw/out") == f"{fake_mnt}/f/fefw/out"
    assert wsl_accel.to_linux_path("\\\\wsl.localhost\\X\\home\\a") == "/home/a"
    assert wsl_accel.to_linux_path("/home/a/b") == "/home/a/b"
    assert wsl_accel.to_linux_path("relative/x") is None
    assert wsl_accel.is_drvfs_path("F:\\x")
    assert wsl_accel.is_drvfs_path(f"{fake_mnt}/f/x")
    assert not wsl_accel.is_drvfs_path("/home/ps5builder/out")
    assert not wsl_accel.is_drvfs_path("\\\\wsl.localhost\\X\\home\\a")


# ---------------------------------------------------------------- output remap
def test_plan_output_staging_family_a_windows_paths(fake_mnt: Path) -> None:
    opts = {
        "family": "A",
        "title_dir": "F:\\fefw\\dump\\out\\PPSA99206-vulkan",
        "shader_cache_dir": "F:\\fefw\\dump\\out\\shader_cache",
        "shaders_dir": "F:\\fefw\\dump\\out\\shader_cache",
        "out_ffpkg": "F:\\fefw\\dump\\out\\PPSA99206.ffpkg",
        "ffpkg_out": "F:\\fefw\\dump\\out\\PPSA99206.ffpkg",
        "game_dir": "F:\\fefw\\dump\\game",
        "cover_image": "C:\\Users\\a\\cover.png",
    }
    new, plan = wsl_accel.plan_output_staging(opts, None, slug="fefw", distro=DISTRO)
    assert plan is not None
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    assert plan.stage_root == stage
    assert plan.real_root == Path(f"{fake_mnt}/f/fefw/dump/out")
    assert new["title_dir"] == _unc(stage / "PPSA99206-vulkan")
    assert new["title_dir"].endswith("PPSA99206-vulkan")  # basename preserved
    assert new["shader_cache_dir"] == _unc(stage / "shader_cache")
    assert new["out_ffpkg"] == _unc(stage / "PPSA99206.ffpkg")
    assert new["ffpkg_out"] == _unc(stage / "PPSA99206.ffpkg")
    # inputs untouched
    assert new["game_dir"] == opts["game_dir"]
    assert new["cover_image"] == opts["cover_image"]
    # original dict not mutated
    assert opts["title_dir"] == "F:\\fefw\\dump\\out\\PPSA99206-vulkan"


def test_plan_output_staging_family_b_mnt_paths(fake_mnt: Path) -> None:
    root = f"{fake_mnt}/f/orb/out"
    opts = {
        "family": "B",
        "title_dir": f"{root}/PPSA99201",
        "shader_cache_dir": f"{root}/shader_cache",
        "out_ffpkg": f"{root}/PPSA99201.ffpkg",
        "game_input": f"{fake_mnt}/f/orb/game.zip",
    }
    new, plan = wsl_accel.plan_output_staging(opts, None, slug="orbitals", distro=DISTRO)
    assert plan is not None
    stage = wsl_accel.CACHE_ROOT / "staging" / "orbitals"
    assert new["title_dir"] == _unc(stage / "PPSA99201")
    assert new["out_ffpkg"] == _unc(stage / "PPSA99201.ffpkg")
    assert new["game_input"] == opts["game_input"]
    # mapping back to user-facing /mnt form
    assert plan.to_user(_unc(stage / "PPSA99201")) == f"{root}/PPSA99201"
    assert plan.to_user(str(stage / "PPSA99201" / "eboot.bin")) == f"{root}/PPSA99201/eboot.bin"


def test_plan_output_staging_family_c_cli_args(fake_mnt: Path) -> None:
    opts = {"family": "C", "title_dir": "F:/totk/out/PPSA99199", "game_dir": "F:/totk/dump"}
    cli = ["--out", "F:/totk/out", "--exefs", "F:/totk/dump/exefs", "--romfs", "F:/totk/dump/romfs", "--res", "1"]
    opts["cli_args"] = list(cli)
    new, plan = wsl_accel.plan_output_staging(opts, list(cli), slug="totk", distro=DISTRO)
    assert plan is not None
    stage = wsl_accel.CACHE_ROOT / "staging" / "totk"
    assert new["title_dir"] == _unc(stage / "PPSA99199")
    assert new["cli_args"][:2] == ["--out", _unc(stage)]
    assert new["cli_args"][2:] == cli[2:]  # dump flags untouched by output staging
    assert plan.to_user(_unc(stage / "PPSA99199")) == "F:\\totk\\out\\PPSA99199"


def test_plan_output_staging_ignores_non_drvfs_outputs(fake_mnt: Path) -> None:
    opts = {"title_dir": "/home/ps5builder/out/PPSA99206-vulkan", "shader_cache_dir": "/home/ps5builder/out/sc"}
    new, plan = wsl_accel.plan_output_staging(opts, None, slug="fefw", distro=DISTRO)
    assert plan is None
    assert new == opts
    already = {"title_dir": _unc(wsl_accel.CACHE_ROOT / "staging" / "fefw" / "PPSA99206-vulkan")}
    assert wsl_accel.plan_output_staging(already, None, slug="fefw", distro=DISTRO)[1] is None


def test_rewrite_result_payload_maps_staging_back(fake_mnt: Path) -> None:
    opts = {"title_dir": "F:\\fefw\\out\\PPSA99206-vulkan", "out_ffpkg": "F:\\fefw\\out\\PPSA99206.ffpkg"}
    _new, plan = wsl_accel.plan_output_staging(opts, None, slug="fefw", distro=DISTRO)
    assert plan is not None
    stage = plan.stage_root
    payload = {
        "ok": True,
        "title_dir": _unc(stage / "PPSA99206-vulkan"),
        "ffpkg_path": "\\\\wsl.localhost\\" + DISTRO + str(stage / "PPSA99206.ffpkg").replace("/", "\\"),
        "raw": str(stage / "PPSA99206-vulkan" / "eboot.bin"),
        "port_config": {"slug": "fefw"},
        "nested": [str(stage / "x"), "unrelated"],
    }
    out = wsl_accel.rewrite_result_payload(payload, plan)
    assert out["title_dir"] == "F:\\fefw\\out\\PPSA99206-vulkan"
    assert out["ffpkg_path"] == "F:\\fefw\\out\\PPSA99206.ffpkg"
    assert out["raw"] == "F:\\fefw\\out\\PPSA99206-vulkan\\eboot.bin"
    assert out["nested"] == ["F:\\fefw\\out\\x", "unrelated"]
    assert out["port_config"] == {"slug": "fefw"}


# ---------------------------------------------------------------- sync back
def _mk(path: Path, data: bytes, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_sync_tree_excludes_work_dirs_preserves_mtime_and_is_incremental(tmp_path: Path) -> None:
    src = tmp_path / "stage"
    dst = tmp_path / "real"
    _mk(src / "PPSA99206-vulkan" / "eboot.bin", b"E" * 1000, 1_600_000_000)
    _mk(src / "PPSA99206-vulkan" / "sce_sys" / "param.json", b"{}", 1_600_000_100)
    _mk(src / ".work-PPSA99206" / "obj" / "a.o", b"OBJ")
    _mk(src / "PPSA99206-vulkan" / ".work-nested" / "b.o", b"OBJ")
    lines: list[str] = []
    stats = wsl_accel.sync_tree(src, dst, emit=lambda pct, msg: lines.append(msg), label="F:\\out")
    assert (dst / "PPSA99206-vulkan" / "eboot.bin").read_bytes() == b"E" * 1000
    assert not (dst / ".work-PPSA99206").exists()
    assert not (dst / "PPSA99206-vulkan" / ".work-nested").exists()
    assert int((dst / "PPSA99206-vulkan" / "eboot.bin").stat().st_mtime) == 1_600_000_000
    assert stats.copied == 2 and stats.skipped == 0 and not stats.cancelled
    assert lines and all(ln.startswith("[sync] ") for ln in lines)
    assert any("Copying build output to F:\\out (2 files" in ln for ln in lines)

    # Second run: nothing changed -> everything skipped; untouched dst mtime proves no rewrite.
    os.utime(dst / "PPSA99206-vulkan" / "eboot.bin", (1_600_000_000, 1_600_000_000))
    stats2 = wsl_accel.sync_tree(src, dst, emit=lambda pct, msg: None, label="F:\\out")
    assert stats2.copied == 0 and stats2.skipped == 2

    # Changed size -> recopied; extra user files in dst are never deleted.
    _mk(src / "PPSA99206-vulkan" / "eboot.bin", b"E" * 2000, 1_600_000_500)
    _mk(dst / "user_notes.txt", b"keep me")
    stats3 = wsl_accel.sync_tree(src, dst, emit=lambda pct, msg: None, label="F:\\out")
    assert stats3.copied == 1 and stats3.skipped == 1
    assert (dst / "user_notes.txt").read_bytes() == b"keep me"
    assert not list(dst.rglob("*.hubsync-part"))


def test_sync_tree_stops_on_cancel(tmp_path: Path) -> None:
    src = tmp_path / "stage"
    for i in range(5):
        _mk(src / f"f{i}.bin", b"x" * 10)
    calls = {"n": 0}

    def cancel() -> bool:
        calls["n"] += 1
        return calls["n"] > 2

    stats = wsl_accel.sync_tree(src, tmp_path / "real", emit=lambda p, m: None, label="x", cancel_check=cancel)
    assert stats.cancelled
    assert stats.copied < 5


# ---------------------------------------------------------------- dump cache
def _free(nbytes: int):
    return lambda _p: (nbytes * 2, 0, nbytes)


def test_dump_cache_copy_update_delete_and_never_touch_source(fake_mnt: Path) -> None:
    src = fake_mnt / "f" / "fefw" / "dump"
    _mk(src / "exefs" / "main", b"M" * 100, 1_600_000_000)
    _mk(src / "romfs" / "a" / "b.bin", b"B" * 50, 1_600_000_000)
    _mk(src / "romfs" / "gone.bin", b"G", 1_600_000_000)
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in src.rglob("*") if p.is_file()}
    lines: list[str] = []
    res = wsl_accel.prepare_dump_cache(
        [(src, ".")], slug="fefw", emit=lambda p, m: lines.append(m), disk_usage=_free(100 * GIB)
    )
    assert res is not None
    cache = wsl_accel.CACHE_ROOT / "dumps" / "fefw"
    assert res["."] == cache
    assert (cache / "exefs" / "main").read_bytes() == b"M" * 100
    assert (cache / "romfs" / "a" / "b.bin").stat().st_mtime_ns == (src / "romfs" / "a" / "b.bin").stat().st_mtime_ns
    manifest = json.loads(wsl_accel.dump_manifest_path("fefw").read_text())
    assert set(manifest["files"]) == {"exefs/main", "romfs/a/b.bin", "romfs/gone.bin"}
    assert sorted(p.name for p in cache.iterdir()) == ["exefs", "romfs"]  # builder sees only the dump
    assert lines and all(ln.startswith("[cache] ") for ln in lines)

    # update: change one, delete one, add one
    _mk(src / "exefs" / "main", b"N" * 120, 1_600_000_900)
    (src / "romfs" / "gone.bin").unlink()
    _mk(src / "romfs" / "new.bin", b"Z", 1_600_000_000)
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in src.rglob("*") if p.is_file()}
    copied: list[str] = []
    res2 = wsl_accel.prepare_dump_cache(
        [(src, ".")], slug="fefw", emit=lambda p, m: copied.append(m), disk_usage=_free(100 * GIB)
    )
    assert res2 is not None
    assert (cache / "exefs" / "main").read_bytes() == b"N" * 120
    assert not (cache / "romfs" / "gone.bin").exists()
    assert (cache / "romfs" / "new.bin").is_file()
    assert any("2 changed" in m or "(2 files" in m for m in copied)
    after = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in src.rglob("*") if p.is_file()}
    assert after == before  # source dump never modified


def test_dump_cache_lru_evicts_other_ports(fake_mnt: Path) -> None:
    other = wsl_accel.CACHE_ROOT / "dumps" / "bayo3"
    _mk(other / "exefs" / "main", b"old")
    src = fake_mnt / "f" / "fefw" / "dump"
    _mk(src / "exefs" / "main", b"M")
    res = wsl_accel.prepare_dump_cache([(src, ".")], slug="fefw", emit=lambda p, m: None, disk_usage=_free(100 * GIB))
    assert res is not None
    assert not other.exists()
    dumps = wsl_accel.CACHE_ROOT / "dumps"
    assert sorted(p.name for p in dumps.iterdir() if p.is_dir()) == ["fefw"]
    assert not wsl_accel.dump_manifest_path("bayo3").exists()


def test_dump_cache_free_space_fallback(fake_mnt: Path) -> None:
    src = fake_mnt / "f" / "fefw" / "dump"
    _mk(src / "exefs" / "main", b"M" * 10)
    lines: list[str] = []
    res = wsl_accel.prepare_dump_cache(
        [(src, ".")], slug="fefw", emit=lambda p, m: lines.append(m), disk_usage=_free(5 * GIB)
    )
    assert res is None
    assert any(ln.startswith("[cache] ") and "free" in ln.lower() for ln in lines)
    assert not (wsl_accel.CACHE_ROOT / "dumps" / "fefw").exists()


def test_dump_cache_family_c_exefs_romfs_layout(fake_mnt: Path) -> None:
    exefs = fake_mnt / "f" / "totk" / "dump" / "exefs"
    romfs = fake_mnt / "f" / "totk" / "dump" / "romfs"
    _mk(exefs / "main", b"M")
    _mk(romfs / "Pack" / "x.pack", b"P")
    res = wsl_accel.prepare_dump_cache(
        [(exefs, "exefs"), (romfs, "romfs")], slug="totk", emit=lambda p, m: None, disk_usage=_free(100 * GIB)
    )
    assert res is not None
    cache = wsl_accel.CACHE_ROOT / "dumps" / "totk"
    assert res == {"exefs": cache / "exefs", "romfs": cache / "romfs"}
    assert (cache / "romfs" / "Pack" / "x.pack").read_bytes() == b"P"


# ---------------------------------------------------------------- orchestration
def test_accelerate_payload_family_a_and_finish_sync(fake_mnt: Path) -> None:
    src = fake_mnt / "f" / "fefw" / "dump"
    _mk(src / "exefs" / "main", b"M")
    out_win = "F:\\fefw\\out"
    payload = {
        "action": "build",
        "cancel_file": "C:\\Temp\\ps5hub-cancel\\cancel.flag",
        "options": {
            "title_dir": out_win + "\\PPSA99206-vulkan",
            "shader_cache_dir": out_win + "\\shader_cache",
            "game_dir": "F:\\fefw\\dump",
            "game_input": "F:\\fefw\\dump",
        },
        "cli_args": None,
    }
    lines: list[str] = []
    ctx = wsl_accel.accelerate_payload(
        "build", payload, slug="fefw", distro=DISTRO, emit=lambda p, m: lines.append(m),
        disk_usage=_free(500 * GIB),
    )
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    cache = wsl_accel.CACHE_ROOT / "dumps" / "fefw"
    opts = ctx.payload["options"]
    assert opts["title_dir"] == _unc(stage / "PPSA99206-vulkan")
    assert opts["game_dir"] == _unc(cache) and opts["game_input"] == _unc(cache)
    assert ctx.cancel_path == Path(f"{fake_mnt}/c/Temp/ps5hub-cancel/cancel.flag")
    assert payload["options"]["title_dir"] == out_win + "\\PPSA99206-vulkan"  # caller payload untouched

    # pretend the builder produced output in the staging dir
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"ELF")
    _mk(stage / ".work-PPSA99206" / "x.o", b"o")
    ok = wsl_accel.finish_staging(ctx, emit=lambda p, m: lines.append(m))
    assert ok is True
    real = fake_mnt / "f" / "fefw" / "out"
    assert (real / "PPSA99206-vulkan" / "eboot.bin").read_bytes() == b"ELF"
    assert not (real / ".work-PPSA99206").exists()
    assert any(m.startswith("[sync] Copying build output to F:\\fefw\\out") for m in lines)


def test_accelerate_payload_family_c_rewrites_cli_dump_flags(fake_mnt: Path) -> None:
    _mk(fake_mnt / "f" / "totk" / "dump" / "exefs" / "main", b"M")
    _mk(fake_mnt / "f" / "totk" / "dump" / "romfs" / "r.bin", b"R")
    cli = ["--out", "F:\\totk\\out", "--exefs", "F:\\totk\\dump\\exefs", "--romfs", "F:\\totk\\dump\\romfs"]
    payload = {
        "action": "build",
        "options": {"title_dir": "F:\\totk\\out\\PPSA99199", "game_dir": "F:\\totk\\dump", "cli_args": list(cli)},
        "cli_args": list(cli),
    }
    ctx = wsl_accel.accelerate_payload(
        "build", payload, slug="totk", distro=DISTRO, emit=lambda p, m: None, disk_usage=_free(500 * GIB)
    )
    cache = wsl_accel.CACHE_ROOT / "dumps" / "totk"
    stage = wsl_accel.CACHE_ROOT / "staging" / "totk"
    for args in (ctx.payload["cli_args"], ctx.payload["options"]["cli_args"]):
        assert args == ["--out", _unc(stage), "--exefs", _unc(cache / "exefs"), "--romfs", _unc(cache / "romfs")]
    assert ctx.payload["options"]["game_dir"] == _unc(cache)


def test_accelerate_payload_staging_fallback_on_low_space(fake_mnt: Path) -> None:
    payload = {"action": "build", "options": {"title_dir": "F:\\fefw\\out\\PPSA99206-vulkan"}}
    lines: list[str] = []
    ctx = wsl_accel.accelerate_payload(
        "build", payload, slug="fefw", distro=DISTRO, emit=lambda p, m: lines.append(m), disk_usage=_free(1 * GIB)
    )
    assert ctx.plan is None
    assert ctx.payload["options"]["title_dir"] == "F:\\fefw\\out\\PPSA99206-vulkan"
    assert sum(1 for m in lines if m.startswith("[staging] ")) == 1


def test_accelerate_payload_noop_for_check_and_native_paths(fake_mnt: Path) -> None:
    payload = {"action": "check", "options": {"title_dir": "F:\\fefw\\out\\PPSA99206-vulkan", "game_dir": "F:\\d"}}
    ctx = wsl_accel.accelerate_payload("check", payload, slug="fefw", distro=DISTRO, emit=lambda p, m: None)
    assert ctx.plan is None and ctx.payload == payload
    native = {"action": "build", "options": {"title_dir": "/home/u/out/PPSA99206-vulkan", "game_dir": "/home/u/d"}}
    ctx2 = wsl_accel.accelerate_payload("build", native, slug="fefw", distro=DISTRO, emit=lambda p, m: None)
    assert ctx2.plan is None and ctx2.payload == native


def test_bridge_hub_linux_mode_never_uses_acceleration(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(wsl_accel, "accelerate_payload", lambda *a, **k: called.append("accel"))
    monkeypatch.setattr(wsl_entry_bridge, "run_hub_supervisor", lambda *a, **k: 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"options": {"title_dir": "F:\\o\\T"}}) + "\n"))
    assert wsl_entry_bridge.main(["hub_linux", "build"]) == 0
    assert called == []


def test_bridge_accelerated_run_rewrites_result_and_syncs(
    fake_mnt: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", DISTRO)
    monkeypatch.delenv(wsl_accel.ACTIVE_ENV, raising=False)
    monkeypatch.setattr(wsl_accel, "_disk_usage", _free(500 * GIB))
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    seen: dict[str, Any] = {}

    def fake_run(payload: dict[str, Any]) -> int:
        seen["payload"] = payload
        seen["env"] = os.environ.get(wsl_accel.ACTIVE_ENV)
        tdir = stage / "PPSA99206-vulkan"
        _mk(tdir / "eboot.bin", b"ELF")
        print("some builder log", flush=True)
        print(
            wsl_entry_bridge.HUB_RESULT_PREFIX
            + json.dumps({"ok": True, "title_dir": payload["options"]["title_dir"], "ffpkg_path": None}),
            flush=True,
        )
        return 0

    payload = {"action": "build", "options": {"title_dir": "F:\\fefw\\out\\PPSA99206-vulkan"}}
    rc = wsl_entry_bridge._run_accelerated("build", payload, fake_run, port_slug="fefw")
    assert rc == 0
    assert seen["env"] == "1"
    assert seen["payload"]["options"]["title_dir"] == _unc(stage / "PPSA99206-vulkan")
    out_lines = capsys.readouterr().out.splitlines()
    results = [json.loads(ln[len("__HUB_RESULT__ "):]) for ln in out_lines if ln.startswith("__HUB_RESULT__ ")]
    assert len(results) == 1
    assert results[0]["title_dir"] == "F:\\fefw\\out\\PPSA99206-vulkan"
    sync_idx = max(i for i, ln in enumerate(out_lines) if "[sync]" in ln)
    res_idx = next(i for i, ln in enumerate(out_lines) if ln.startswith("__HUB_RESULT__ "))
    assert sync_idx < res_idx  # result only after output is synced
    assert (fake_mnt / "f" / "fefw" / "out" / "PPSA99206-vulkan" / "eboot.bin").is_file()


def test_bridge_accelerated_run_skips_when_nested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(wsl_accel.ACTIVE_ENV, "1")
    monkeypatch.delenv(wsl_accel.RESULT_FILE_ENV, raising=False)
    monkeypatch.setattr(wsl_accel, "accelerate_payload", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    payload = {"options": {"title_dir": "F:\\o\\T"}}
    assert wsl_entry_bridge._run_accelerated("build", payload, lambda p: 7, port_slug="x") == 7


_E2E_ENTRY = r'''
import json, re
from pathlib import Path
from builder.wsl_backend import PROGRESS

def convert(direction, path):
    m = re.match(r"^[\\/]{2}wsl\.localhost[\\/][^\\/]+(.*)$", str(path))
    if not m:
        raise RuntimeError("expected a WSL UNC path, got " + str(path))
    return "/" + "/".join(p for p in re.split(r"[\\/]", m.group(1)) if p)

def dispatch(action, options):
    title = Path(convert("-u", options["title_dir"]))
    game = Path(convert("-u", options["game_dir"]))
    assert (game / "exefs" / "main").is_file()
    print(PROGRESS + json.dumps([55, "Compiling eboot.bin with clang"]), flush=True)
    title.mkdir(parents=True, exist_ok=True)
    (title / "eboot.bin").write_bytes(b"ELF")
    work = title.parent / ".work-PPSA99206"
    work.mkdir(exist_ok=True)
    (work / "obj.o").write_bytes(b"o")
    return "\\\\wsl.localhost\\D" + str(title / "eboot.bin").replace("/", "\\")
'''

_E2E_SUPERVISOR = r'''
import json, subprocess
from pathlib import Path

def linux_path(p):
    return Path(p)

def supervise(options, cancel_file, child_command=None, convert=linux_path, *, action="build"):
    proc = subprocess.run(child_command, input=(json.dumps(options) + "\n").encode(), check=False)
    return proc.returncode
'''


def test_bridge_hub_supervisor_end_to_end_stages_caches_and_syncs(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    b = proj / "builder"
    b.mkdir(parents=True)
    (proj / "port_config.json").write_text(json.dumps({"slug": "fefw", "title_id": "PPSA99206"}), encoding="utf-8")
    (b / "__init__.py").write_text("APP_NAME='FEFW'\nPORT_SLUG='fefw'\nTITLE_ID='PPSA99206'\n", encoding="utf-8")
    (b / "bundled_sdk.py").write_text("def installed_sdk(): return None\n", encoding="utf-8")
    (b / "build_cancel.py").write_text("CANCELLED_PREFIX = '__FEFW_CANCELLED__ '\n", encoding="utf-8")
    (b / "wsl_backend.py").write_text(
        "RESULT = 'FEFW_RESULT '\nPROGRESS = 'FEFW_PROGRESS '\nMARKER = 'm'\nMARKER_PATH = '/etc/m'\n", encoding="utf-8"
    )
    (b / "wsl_entry.py").write_text(_E2E_ENTRY, encoding="utf-8")
    (b / "wsl_supervisor.py").write_text(_E2E_SUPERVISOR, encoding="utf-8")

    mnt = tmp_path / "mnt"
    home = tmp_path / "home"
    src_main = _mk(mnt / "f" / "fefw" / "dump" / "exefs" / "main", b"MAIN", 1_600_000_000)
    marker = tmp_path / "marker"
    marker.write_text("ps5recomp-hub-v2\n", encoding="ascii")
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(ROOT),
            "HOME": str(home),
            "WSL_DISTRO_NAME": "D",
            "PS5_UNIVERSAL_WSL_MARKER_PATH": str(marker),
        }
    )
    env.pop(wsl_accel.ACTIVE_ENV, None)
    env.pop(wsl_accel.RESULT_FILE_ENV, None)
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hub import wsl_accel, wsl_entry_bridge as b\n"
        "wsl_accel.DRVFS_ROOT = sys.argv[1]\n"
        "wsl_accel.CACHE_ROOT = Path(sys.argv[2])\n"
        "wsl_accel._disk_usage = lambda p: (1 << 50, 0, 1 << 45)\n"
        "sys.exit(b.main(['hub_supervisor', 'build']))\n"
    )
    payload = {
        "action": "build",
        "cancel_file": "C:\\Temp\\ps5hub-cancel\\cancel.flag",
        "options": {
            "title_dir": "F:\\fefw\\out\\PPSA99206-vulkan",
            "shader_cache_dir": "F:\\fefw\\out\\shader_cache",
            "game_dir": "F:\\fefw\\dump",
            "game_input": "F:\\fefw\\dump",
        },
        "cli_args": None,
    }
    cache_root = home / ".cache" / "ps5recomp-hub"
    res = subprocess.run(
        [sys.executable, "-c", script, str(mnt), str(cache_root)],
        cwd=str(proj),
        input=json.dumps(payload) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    lines = res.stdout.splitlines()
    results = [json.loads(ln[len("__HUB_RESULT__ "):]) for ln in lines if ln.startswith("__HUB_RESULT__ ")]
    assert len(results) == 1, res.stdout
    assert results[0]["title_dir"] == "F:\\fefw\\out\\PPSA99206-vulkan"
    assert results[0]["raw"] == "F:\\fefw\\out\\PPSA99206-vulkan\\eboot.bin"
    msgs = [json.loads(ln[len("__HUB_PROGRESS__ "):])["message"] for ln in lines if ln.startswith("__HUB_PROGRESS__ ")]
    assert any(m.startswith("[cache] ") for m in msgs)
    assert any(m.startswith("[sync] Copying build output to F:\\fefw\\out") for m in msgs)
    res_idx = next(i for i, ln in enumerate(lines) if ln.startswith("__HUB_RESULT__ "))
    assert max(i for i, ln in enumerate(lines) if "[sync]" in ln) < res_idx

    real = mnt / "f" / "fefw" / "out"
    assert (real / "PPSA99206-vulkan" / "eboot.bin").read_bytes() == b"ELF"
    assert not (real / ".work-PPSA99206").exists()
    assert (cache_root / "staging" / "fefw" / ".work-PPSA99206" / "obj.o").is_file()  # persistent ext4 cache
    assert (cache_root / "dumps" / "fefw" / "exefs" / "main").read_bytes() == b"MAIN"
    assert src_main.stat().st_mtime == 1_600_000_000


# ---------------------------------------------------------------- stage state / review fixes
def _build_payload(root_win: str, action: str = "build", game: str | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "title_dir": root_win + "\\PPSA99206-vulkan",
        "shader_cache_dir": root_win + "\\shader_cache",
        "out_ffpkg": root_win + "\\PPSA99206.ffpkg",
    }
    if game:
        opts["game_dir"] = opts["game_input"] = game
    return {"action": action, "cancel_file": "C:\\Temp\\hub\\cancel.flag", "options": opts}


def _accel(payload: dict[str, Any], lines: list[str], free: int = 500 * GIB) -> wsl_accel.AccelContext:
    return wsl_accel.accelerate_payload(
        str(payload["action"]), payload, slug="fefw", distro=DISTRO,
        emit=lambda p, m: lines.append(m), disk_usage=_free(free),
    )


def test_output_folder_switch_clears_stale_stage_but_keeps_work(fake_mnt: Path) -> None:
    (fake_mnt / "d").mkdir()
    (fake_mnt / "e").mkdir()
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    lines: list[str] = []
    ctx1 = _accel(_build_payload("D:\\out1"), lines)
    assert ctx1.plan is not None
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"ONE")
    _mk(stage / "PPSA99206-vulkan" / "old_only.txt", b"stale")
    _mk(stage / ".work-PPSA99206" / "a.o", b"obj")
    assert wsl_accel.finish_staging(ctx1, emit=lambda p, m: lines.append(m))
    assert (fake_mnt / "d" / "out1" / "PPSA99206-vulkan" / "old_only.txt").is_file()

    lines.clear()
    ctx2 = _accel(_build_payload("E:\\out2"), lines)
    assert ctx2.plan is not None
    assert any("clearing stale staged files" in m for m in lines)
    assert not (stage / "PPSA99206-vulkan").exists()
    assert (stage / ".work-PPSA99206" / "a.o").is_file()  # compile cache survives
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"TWO")
    assert wsl_accel.finish_staging(ctx2, emit=lambda p, m: lines.append(m))
    out2 = fake_mnt / "e" / "out2" / "PPSA99206-vulkan"
    assert (out2 / "eboot.bin").read_bytes() == b"TWO"
    assert not (out2 / "old_only.txt").exists()
    assert (fake_mnt / "d" / "out1" / "PPSA99206-vulkan" / "eboot.bin").read_bytes() == b"ONE"


def test_staged_then_direct_then_ffpkg_falls_back_to_direct(fake_mnt: Path) -> None:
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    lines: list[str] = []
    ctx1 = _accel(_build_payload("F:\\out"), lines)
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"STAGED")
    assert wsl_accel.finish_staging(ctx1, emit=lambda p, m: None)
    # A packaging run right after the staged build may use the stage.
    assert _accel(_build_payload("F:\\out", "ffpkg"), []).plan is not None
    wsl_accel.finish_staging(_accel(_build_payload("F:\\out"), []), emit=lambda p, m: None)

    lines.clear()
    direct = _accel(_build_payload("F:\\out"), lines, free=1 * GIB)  # forced direct build
    assert direct.plan is None
    assert wsl_accel.load_stage_state(stage)["mode"] == "direct"

    lines.clear()
    pack = _accel(_build_payload("F:\\out", "ffpkg"), lines)
    assert pack.plan is None
    assert pack.payload["options"]["title_dir"] == "F:\\out\\PPSA99206-vulkan"
    assert [m for m in lines if m.startswith("[staging] ")] == [
        "[staging] Building directly in F:\\out (the staged build is missing or out of date for this output folder)."
    ]

    # The next staged build clears the stale stage before building.
    lines.clear()
    assert _accel(_build_payload("F:\\out"), lines).plan is not None
    assert any("clearing stale staged files" in m for m in lines)
    assert not (stage / "PPSA99206-vulkan" / "eboot.bin").exists()


def test_sync_keeps_newer_real_files_not_produced_by_this_build(fake_mnt: Path) -> None:
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    real = fake_mnt / "f" / "out" / "PPSA99206-vulkan"
    ctx1 = _accel(_build_payload("F:\\out"), [])
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"OLD-EBOOT", 1_600_000_000)
    _mk(stage / "PPSA99206-vulkan" / "param.json", b"{}", 1_600_000_000)
    assert wsl_accel.finish_staging(ctx1, emit=lambda p, m: None)

    future = __import__("time").time() + 100
    _mk(real / "eboot.bin", b"USER-EDITED", future)  # changed outside the Hub after the sync
    _mk(real / "param.json", b'{"user": 1}', future)

    lines: list[str] = []
    ctx2 = _accel(_build_payload("F:\\out"), lines)
    assert ctx2.plan is not None and not any("clearing" in m for m in lines)
    _mk(stage / "PPSA99206-vulkan" / "param.json", b'{"rebuilt": 1}')  # produced by this build
    assert wsl_accel.finish_staging(ctx2, emit=lambda p, m: lines.append(m))
    assert (real / "eboot.bin").read_bytes() == b"USER-EDITED"
    assert "[sync] kept newer PPSA99206-vulkan/eboot.bin in F:\\out (changed outside this build)" in lines
    assert (real / "param.json").read_bytes() == b'{"rebuilt": 1}'


def test_staging_evicts_least_recently_used_other_ports(fake_mnt: Path) -> None:
    base = wsl_accel.CACHE_ROOT / "staging"
    for name, used in (("old-a", 1.0), ("recent-b", 2.0)):
        wsl_accel.save_stage_state(base / name, {"real_root": "/x", "mode": "staged", "last_used": used})
    # Also verify a port with a nested .work compile cache keeps its .work/ while bulky outputs are pruned
    _mk(base / "dkb-cached" / "PPSA99200-vulkan" / ".work" / "build" / "chunk_000.o", b"OBJ")
    _mk(base / "dkb-cached" / "PPSA99200-vulkan" / "game" / "romfs.bin", b"BULK")
    wsl_accel.save_stage_state(base / "dkb-cached", {"real_root": "/x", "mode": "staged", "last_used": 1.5})

    lines: list[str] = []
    assert _accel(_build_payload("F:\\out"), lines).plan is not None
    assert sorted(p.name for p in base.iterdir()) == ["dkb-cached", "fefw", "recent-b"]
    assert (base / "dkb-cached" / "PPSA99200-vulkan" / ".work" / "build" / "chunk_000.o").is_file()
    assert not (base / "dkb-cached" / "PPSA99200-vulkan" / "game" / "romfs.bin").exists()
    assert any(m.startswith("[staging] Evicted staged build cache for old-a") for m in lines)
    assert any("kept .work compile cache" in m for m in lines)


def test_sync_tree_excludes_extracted_dumps_sibling_dir(tmp_path: Path) -> None:
    """PR #8: extracted-dumps staged beside <TITLE_ID>-vulkan must never be synced back to Windows."""
    stage = tmp_path / "stage"
    dest = tmp_path / "win_out"
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"EBOOT")
    _mk(stage / "PPSA99206-vulkan" / "game" / "fefw.nup", b"NUP")
    _mk(stage / "extracted-dumps" / "romfs" / "tiny_0001.bin", b"TINY1")
    _mk(stage / "extracted-dumps" / "romfs" / "tiny_0002.bin", b"TINY2")

    summary = wsl_accel.sync_tree(stage, dest, label="F:\\out", emit=lambda p, m: None)
    assert summary.copied == 2
    assert (dest / "PPSA99206-vulkan" / "eboot.bin").is_file()
    assert (dest / "PPSA99206-vulkan" / "game" / "fefw.nup").is_file()
    assert not (dest / "extracted-dumps").exists()


def test_dump_cache_is_not_used_for_ffpkg(fake_mnt: Path) -> None:
    _mk(fake_mnt / "f" / "dump" / "exefs" / "main", b"M")
    lines: list[str] = []
    ctx = _accel(_build_payload("F:\\out", "ffpkg", game="F:\\dump"), lines)
    assert not any(m.startswith("[cache]") for m in lines)
    assert ctx.payload["options"]["game_dir"] == "F:\\dump"
    assert not (wsl_accel.CACHE_ROOT / "dumps").exists()


def test_empty_dirs_are_mirrored_by_sync_and_dump_cache(fake_mnt: Path, tmp_path: Path) -> None:
    src = tmp_path / "stage"
    (src / "T" / "sce_module").mkdir(parents=True)
    _mk(src / "T" / "eboot.bin", b"E")
    wsl_accel.sync_tree(src, tmp_path / "real", emit=lambda p, m: None, label="x")
    assert (tmp_path / "real" / "T" / "sce_module").is_dir()

    dump = fake_mnt / "f" / "dump"
    (dump / "romfs" / "empty").mkdir(parents=True)
    _mk(dump / "exefs" / "main", b"M")
    res = wsl_accel.prepare_dump_cache([(dump, ".")], slug="fefw", emit=lambda p, m: None, disk_usage=_free(100 * GIB))
    assert res is not None and (res["."] / "romfs" / "empty").is_dir()
    # second run (nothing to copy) must not prune the mirrored empty dir
    wsl_accel.prepare_dump_cache([(dump, ".")], slug="fefw", emit=lambda p, m: None, disk_usage=_free(100 * GIB))
    assert (res["."] / "romfs" / "empty").is_dir()


def test_windows_drive_paths_compare_case_insensitively(fake_mnt: Path) -> None:
    opts = {"title_dir": "F:\\Out\\PPSA99206-vulkan", "out_ffpkg": "f:\\OUT\\PPSA99206.ffpkg"}
    new, plan = wsl_accel.plan_output_staging(opts, None, slug="fefw", distro=DISTRO)
    assert plan is not None
    assert new["out_ffpkg"] == _unc(plan.stage_root / "PPSA99206.ffpkg")


def test_finish_staging_sweeps_partial_copy_leftovers(fake_mnt: Path) -> None:
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"
    real = fake_mnt / "f" / "out"
    _mk(real / "PPSA99206-vulkan" / ".eboot.bin.hubsync-part", b"half")
    ctx = _accel(_build_payload("F:\\out"), [])
    _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"E")
    assert wsl_accel.finish_staging(ctx, emit=lambda p, m: None)
    assert not list(real.rglob("*.hubsync-part"))


def _bridge_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", DISTRO)
    monkeypatch.delenv(wsl_accel.ACTIVE_ENV, raising=False)
    monkeypatch.delenv(wsl_accel.RESULT_FILE_ENV, raising=False)
    monkeypatch.setattr(wsl_accel, "_disk_usage", _free(500 * GIB))


def _result_print(title: str) -> None:
    print(wsl_entry_bridge.HUB_RESULT_PREFIX + json.dumps({"ok": True, "title_dir": title}), flush=True)


def test_bridge_cancel_during_sync_reports_cancelled_without_result(
    fake_mnt: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bridge_setup(monkeypatch)
    stage = wsl_accel.CACHE_ROOT / "staging" / "fefw"

    def fake_run(payload: dict[str, Any]) -> int:
        _mk(stage / "PPSA99206-vulkan" / "eboot.bin", b"E")
        _result_print(payload["options"]["title_dir"])
        _mk(fake_mnt / "c" / "Temp" / "hub" / "cancel.flag", b"keep")  # user cancels during sync
        return 0

    rc = wsl_entry_bridge._run_accelerated("build", _build_payload("F:\\out"), fake_run, port_slug="fefw")
    out = capsys.readouterr().out.splitlines()
    assert rc == 0
    assert not any(ln.startswith("__HUB_RESULT__ ") for ln in out)
    cancelled = [json.loads(ln[len("__HUB_CANCELLED__ "):]) for ln in out if ln.startswith("__HUB_CANCELLED__ ")]
    assert cancelled and cancelled[0]["mode"] == "keep" and "WSL cache" in cancelled[0]["message"]
    assert not (fake_mnt / "f" / "out" / "PPSA99206-vulkan" / "eboot.bin").exists()


def test_bridge_failed_build_forwards_rewritten_result_without_sync(
    fake_mnt: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bridge_setup(monkeypatch)

    def fake_run(payload: dict[str, Any]) -> int:
        _result_print(payload["options"]["title_dir"])
        return 3

    rc = wsl_entry_bridge._run_accelerated("build", _build_payload("F:\\out"), fake_run, port_slug="fefw")
    out = capsys.readouterr().out.splitlines()
    assert rc == 3
    results = [json.loads(ln[len("__HUB_RESULT__ "):]) for ln in out if ln.startswith("__HUB_RESULT__ ")]
    assert results == [{"ok": True, "title_dir": "F:\\out\\PPSA99206-vulkan"}]
    assert not any("[sync]" in ln for ln in out)
    assert not (fake_mnt / "f" / "out").exists()


def test_bridge_nested_child_writes_result_only_to_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result_file = tmp_path / "result.txt"
    monkeypatch.setenv(wsl_accel.ACTIVE_ENV, "1")
    monkeypatch.setenv(wsl_accel.RESULT_FILE_ENV, str(result_file))

    def fake_run(payload: dict[str, Any]) -> int:
        print("builder log line", flush=True)
        _result_print("\\\\wsl.localhost\\X\\stage\\T")
        return 0

    assert wsl_entry_bridge._run_accelerated("build", {"options": {}}, fake_run, port_slug="x") == 0
    out = capsys.readouterr().out
    assert "builder log line" in out and "__HUB_RESULT__" not in out
    assert result_file.read_text(encoding="utf-8").startswith("__HUB_RESULT__ ")
    assert json.loads(result_file.read_text(encoding="utf-8")[len("__HUB_RESULT__ "):])["title_dir"].endswith("T")


# ---------------------------------------------------------------- classifier
def test_classifier_maps_sync_and_cache_tokens() -> None:
    assert classify_build_stage(90, "[sync] Copying build output to F:\\ftp\\dump\\out (10 files, 5.0 MiB)...") == 4
    assert classify_build_stage(7, "[cache] Copying game dump into WSL cache (exefs/romfs, 120 files)...") == 1
    t = BuildProgressTracker()
    t.update(7, "[cache] Copying game dump into WSL cache...")
    assert t.stage == 1
    t.update(90, "[sync] Copying build output to F:\\out (1 files, 1.0 MiB)...")
    assert t.stage == 4


def test_classifier_staging_lines_never_jump_ahead() -> None:
    msg = "[staging] Building directly in F:\\ftp\\deploy\\pack\\out (only 1.0 GiB free on the WSL disk)."
    assert classify_build_stage(9, msg) == 1
    t = BuildProgressTracker()
    t.update(9, msg)
    assert t.stage == 1
    t.update(55, "Compiling eboot.bin with clang")
    t.update(9, "[staging] Evicted staged build cache for ftp-deploy (keeping the most recent ports only).")
    assert t.stage == 2  # stays put, never regresses or jumps to Deploy


# ---------------------------------------------------------------- engine relocation
class _Proc:
    def __init__(self, rc: int = 0, out: str = "") -> None:
        self.returncode = rc
        self.stdout = out.encode("utf-8")
        self.stderr = b""


@pytest.fixture
def win_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    old = tmp_path / "old"
    old.mkdir()
    (old / "ext4.vhdx").write_bytes(b"v" * 1000)
    state: dict[str, Any] = {"calls": [], "base": old, "uid_set": None}
    monkeypatch.setattr(wsl_runtime, "_is_windows", lambda: True)
    monkeypatch.setattr(wsl_runtime, "_read_lxss_base_path", lambda distro=wsl_runtime.DISTRO: state["base"])
    monkeypatch.setattr(wsl_runtime, "_set_default_uid", lambda uid, distro=wsl_runtime.DISTRO: state.__setitem__("uid_set", uid))
    monkeypatch.setattr(wsl_runtime.shutil, "disk_usage", lambda p: (100 * GIB, 0, 100 * GIB))
    return state


def _install_wsl(
    monkeypatch: pytest.MonkeyPatch,
    state: dict[str, Any],
    *,
    move_rc: int,
    move_out: str = "",
    export_fails: bool = False,
    import_fails_at: Path | None = None,
) -> None:
    def fake_wsl(*args: Any, timeout: int = 120, timeout_msg: str | None = None) -> _Proc:
        a = [str(x) for x in args]
        state["calls"].append(a)
        if a[:1] == ["--manage"] and "--move" in a:
            if move_rc == 0:
                state["base"] = Path(a[3])
            return _Proc(move_rc, move_out)
        if a[:1] == ["--export"]:
            Path(a[2]).write_bytes(b"partial" if export_fails else b"tar")
            return _Proc(1, "Export failed: disk full") if export_fails else _Proc(0)
        if a[:1] == ["--import"]:
            if import_fails_at is not None and a[2] == str(import_fails_at):
                return _Proc(1, "Import failed")
            state["base"] = Path(a[2])
            return _Proc(0)
        if "/bin/cat" in a:
            return _Proc(0, wsl_runtime.MARKER)
        if "id" in a:
            return _Proc(0, "1000")
        return _Proc(0)

    monkeypatch.setattr(wsl_runtime, "_wsl", fake_wsl)


def test_wsl_distro_location_and_disk_usage(win_runtime: dict[str, Any]) -> None:
    assert wsl_runtime.wsl_distro_location() == win_runtime["base"]
    assert wsl_runtime.wsl_disk_usage() == 1000


def test_move_wsl_distro_uses_manage_move(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wsl(monkeypatch, win_runtime, move_rc=0)
    target = tmp_path / "ssd" / "engine"
    msgs: list[str] = []
    new = wsl_runtime.move_wsl_distro(target, lambda p, m: msgs.append(m), build_running=False)
    assert new == target
    cmds = win_runtime["calls"]
    assert cmds[0] == ["--terminate", wsl_runtime.DISTRO]
    assert cmds[1] == ["--terminate", wsl_runtime.DISTRO]  # re-terminated right before the move
    assert cmds[2] == ["--manage", wsl_runtime.DISTRO, "--move", str(target)]
    assert not any(c[:1] in (["--export"], ["--unregister"], ["--import"]) for c in cmds)
    assert any("/bin/cat" in c for c in cmds)  # verified marker
    assert msgs


def test_move_wsl_distro_falls_back_to_export_import(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wsl(monkeypatch, win_runtime, move_rc=1, move_out="Invalid command line argument: --manage\nUsage: wsl.exe")
    target = tmp_path / "ssd" / "engine"
    new = wsl_runtime.move_wsl_distro(target, None, build_running=False)
    assert new == target
    seq = [c[0] for c in win_runtime["calls"] if c[0].startswith("--")]
    i_exp, i_unreg, i_imp = seq.index("--export"), seq.index("--unregister"), seq.index("--import")
    assert seq.index("--manage") < i_exp < i_unreg < i_imp
    imp = next(c for c in win_runtime["calls"] if c[0] == "--import")
    assert imp[1] == wsl_runtime.DISTRO and imp[2] == str(target) and imp[-2:] == ["--version", "2"]
    assert win_runtime["uid_set"] == 1000
    assert not list(target.glob("*.tar"))  # temporary export removed after verification


def test_move_wsl_distro_genuine_move_failure_never_unregisters(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wsl(monkeypatch, win_runtime, move_rc=1, move_out="The system cannot find the path specified.")
    with pytest.raises(RuntimeError, match="failed"):
        wsl_runtime.move_wsl_distro(tmp_path / "ssd" / "engine", None, build_running=False)
    assert not any(c[0] in ("--export", "--unregister", "--import") for c in win_runtime["calls"])


_UNSUPPORTED = "Invalid command line argument: --manage\nUsage: wsl.exe"


def test_move_wsl_distro_fallback_requires_twice_the_disk(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    (win_runtime["base"] / "ext4.vhdx").unlink()
    monkeypatch.setattr(wsl_runtime, "wsl_disk_usage", lambda distro=wsl_runtime.DISTRO: 20 * GIB)
    monkeypatch.setattr(wsl_runtime.shutil, "disk_usage", lambda p: (100 * GIB, 0, 40 * GIB))  # >30, <50
    _install_wsl(monkeypatch, win_runtime, move_rc=1, move_out=_UNSUPPORTED)
    with pytest.raises(RuntimeError, match="2x engine disk"):
        wsl_runtime.move_wsl_distro(tmp_path / "ssd" / "engine", None, build_running=False)
    assert not any(c[0] in ("--export", "--unregister", "--import") for c in win_runtime["calls"])


def test_move_wsl_distro_export_failure_removes_partial_archive_and_never_unregisters(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wsl(monkeypatch, win_runtime, move_rc=1, move_out=_UNSUPPORTED, export_fails=True)
    target = tmp_path / "ssd" / "engine"
    with pytest.raises(RuntimeError, match="Exporting the build engine failed"):
        wsl_runtime.move_wsl_distro(target, None, build_running=False)
    assert not list(target.glob("*.tar"))
    assert not any(c[0] in ("--unregister", "--import") for c in win_runtime["calls"])


def test_move_wsl_distro_import_failure_restores_old_location(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "ssd" / "engine"
    old = win_runtime["base"]
    _install_wsl(monkeypatch, win_runtime, move_rc=1, move_out=_UNSUPPORTED, import_fails_at=target)
    with pytest.raises(RuntimeError, match="restored at its previous location"):
        wsl_runtime.move_wsl_distro(target, None, build_running=False)
    imports = [c for c in win_runtime["calls"] if c[0] == "--import"]
    assert [c[2] for c in imports] == [str(target), str(old)]
    assert imports[1][3] == imports[0][3]  # restored from the same export archive
    assert win_runtime["base"] == old and win_runtime["uid_set"] == 1000
    assert Path(imports[0][3]).is_file()  # archive kept as a backup after a failed move


def test_move_wsl_distro_refuses_insufficient_space_and_running_build(
    tmp_path: Path, win_runtime: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_wsl(monkeypatch, win_runtime, move_rc=0)
    with pytest.raises(RuntimeError, match="build"):
        wsl_runtime.move_wsl_distro(tmp_path / "t1", None, build_running=True)
    monkeypatch.setattr(wsl_runtime.shutil, "disk_usage", lambda p: (100 * GIB, 0, 5 * GIB))
    with pytest.raises(RuntimeError, match="free space"):
        wsl_runtime.move_wsl_distro(tmp_path / "t2", None, build_running=False)
    assert win_runtime["calls"] == []  # nothing was terminated or moved


def test_move_wsl_distro_not_available_on_linux(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(wsl_runtime, "_is_windows", lambda: False)
    assert wsl_runtime.wsl_distro_location() is None
    assert wsl_runtime.wsl_disk_usage() is None
    with pytest.raises(NotImplementedError):
        wsl_runtime.move_wsl_distro(tmp_path, None)


# --- Native Windows tar -> WSL dump streaming & cancel/stage-0 fixes ---
def test_stream_dump_to_wsl_cache_warm_hit_skips_tar(tmp_path, monkeypatch):
    import json as _json
    import subprocess as _sp
    from hub import wsl_runtime as wr

    dump = tmp_path / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "romfs").mkdir(parents=True)
    (dump / "out" / "PPSA99206-vulkan").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"MAIN")
    (dump / "romfs" / "a.bin").write_bytes(b"DATA" * 10)
    (dump / "out" / "PPSA99206-vulkan" / "old.bin").write_bytes(b"OLD")

    norm = {
        "family": "A",
        "title_dir": str(dump / "out" / "PPSA99206-vulkan"),
        "game_dir": str(dump),
        "game_input": str(dump),
    }

    groups, _ = wr._collect_windows_dump_groups(norm)
    assert len(groups) == 1
    assert "out" not in groups[0][1]
    assert set(groups[0][1]) == {"exefs", "romfs"}

    count, total_bytes, max_mtime_ns = wr._scan_windows_groups(
        groups, cancel_event=None, progress_cb=lambda _p, _m: None
    )
    assert count == 2
    assert total_bytes == 44

    expected_fp = {
        "version": 1,
        "slug": "fefw",
        "sources": [[str(groups[0][0]), groups[0][1], "."]],
        "file_count": count,
        "total_bytes": total_bytes,
        "max_mtime_ns": max_mtime_ns,
    }

    def fake_wsl(*args, **kwargs):
        return _sp.CompletedProcess(
            args,
            0,
            stdout=_json.dumps({"free": 200 * 1024**3, "others_bytes": 0, "others": [], "exists": True, "stamp": expected_fp}).encode("utf-8"),
            stderr=b"",
        )

    def fail_popen(*args, **kwargs):
        raise AssertionError("tar.exe / Popen must not run on warm cache hit")

    monkeypatch.setattr(wr, "_wsl", fake_wsl)
    monkeypatch.setattr(wr.subprocess, "Popen", fail_popen)

    logs = []
    out = wr.stream_dump_to_wsl_cache(
        norm, slug="fefw", progress_cb=lambda p, m: logs.append((p, m)), distro="PS5RecompHub-v2", wsl_user="ps5builder"
    )
    assert out["game_dir"] == r"\\wsl.localhost\PS5RecompHub-v2\home\ps5builder\.cache\ps5recomp-hub\dumps\fefw"
    assert out["game_input"] == out["game_dir"]
    assert any("up to date" in m for _p, m in logs)


def test_stream_dump_to_wsl_cache_cold_streams_and_excludes_out(tmp_path, monkeypatch):
    import io as _io
    import json as _json
    import subprocess as _sp
    from hub import wsl_runtime as wr

    dump = tmp_path / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "romfs").mkdir(parents=True)
    (dump / "out").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"MAIN" * 100)
    (dump / "romfs" / "f.bin").write_bytes(b"ROMF" * 100)
    (dump / "out" / "ignored.bin").write_bytes(b"IGNORE")

    norm = {
        "family": "A",
        "title_dir": str(dump / "out" / "PPSA99206-vulkan"),
        "game_dir": str(dump),
        "game_input": str(dump),
    }

    wsl_calls = []

    def fake_wsl(*args, **kwargs):
        wsl_calls.append(args)
        if len(wsl_calls) == 1:
            return _sp.CompletedProcess(
                args,
                0,
                stdout=_json.dumps({"free": 100 * 1024**3, "others_bytes": 0, "others": ["oldport"], "exists": False, "stamp": None}).encode("utf-8"),
                stderr=b"",
            )
        return _sp.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    popen_cmds = []
    received = bytearray()

    class FakeStdin:
        def write(self, data):
            received.extend(data)
            return len(data)
        def close(self):
            pass

    class FakeProc:
        def __init__(self, cmd):
            self.cmd = cmd
            self.stdout = _io.BytesIO(b"TAR_BYTES" * 128) if cmd[0] == "tar.exe" else None
            self.stdin = FakeStdin() if cmd[0] == "wsl.exe" else None
            self.returncode = 0
        def poll(self):
            return self.returncode
        def wait(self, timeout=None):
            return 0
        def terminate(self):
            pass

    def fake_popen(cmd, **kwargs):
        popen_cmds.append(cmd)
        return FakeProc(cmd)

    monkeypatch.setattr(wr, "_wsl", fake_wsl)
    monkeypatch.setattr(wr.subprocess, "Popen", fake_popen)

    logs = []
    out = wr.stream_dump_to_wsl_cache(
        norm, slug="fefw", progress_cb=lambda p, m: logs.append((p, m)), distro="PS5RecompHub-v2", wsl_user="ps5builder"
    )
    assert out["game_dir"] == r"\\wsl.localhost\PS5RecompHub-v2\home\ps5builder\.cache\ps5recomp-hub\dumps\fefw"
    assert len(popen_cmds) == 2
    assert popen_cmds[0][:4] == ["tar.exe", "-cf", "-", "-C"]
    assert "out" not in popen_cmds[0]
    assert set(popen_cmds[0][5:]) == {"exefs", "romfs"}
    assert received == b"TAR_BYTES" * 128
    assert any("Evicting" in m and "oldport" in m for _p, m in logs)
    assert any("Game dump cached in WSL" in m for _p, m in logs)


def test_stream_dump_to_wsl_cache_low_space_sets_skip_flag(tmp_path, monkeypatch):
    import json as _json
    import subprocess as _sp
    from hub import wsl_runtime as wr

    dump = tmp_path / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"X" * 1024)
    norm = {"family": "A", "title_dir": str(tmp_path / "out" / "PPSA99206-vulkan"), "game_dir": str(dump)}

    monkeypatch.setattr(
        wr,
        "_wsl",
        lambda *a, **kw: _sp.CompletedProcess(
            a, 0, stdout=_json.dumps({"free": 1024, "others_bytes": 0, "others": [], "exists": False, "stamp": None}).encode("utf-8"), stderr=b""
        ),
    )
    out = wr.stream_dump_to_wsl_cache(norm, slug="fefw", progress_cb=lambda _p, _m: None)
    assert out["game_dir"] == str(dump)
    assert out.get("_hub_skip_wsl_dump_cache") is True


def test_stream_dump_to_wsl_cache_cancel_during_scan(tmp_path):
    import threading
    from hub import wsl_runtime as wr

    dump = tmp_path / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"X")
    norm = {"family": "A", "title_dir": str(tmp_path / "out" / "PPSA99206-vulkan"), "game_dir": str(dump)}
    evt = threading.Event()
    evt.set()
    with pytest.raises(wr.DumpStreamCancelled):
        wr.stream_dump_to_wsl_cache(norm, slug="fefw", progress_cb=lambda _p, _m: None, cancel_event=evt)


def test_accelerate_payload_skips_9p_dump_cache_when_flag_set(tmp_path, monkeypatch):
    from hub import wsl_accel

    monkeypatch.setattr(wsl_accel, "CACHE_ROOT", tmp_path / "cache")
    dump = tmp_path / "mnt_f" / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"M")
    payload = {
        "action": "build",
        "options": {
            "family": "A",
            "title_dir": r"F:\out\PPSA99206-vulkan",
            "game_dir": r"F:\dump",
            "_hub_skip_wsl_dump_cache": True,
        },
    }
    monkeypatch.setattr(wsl_accel, "prepare_dump_cache", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("9P cache should be skipped")))
    ctx = wsl_accel.accelerate_payload(
        "build",
        payload,
        slug="fefw",
        distro="PS5RecompHub-v2",
        emit=lambda _p, _m: None,
        disk_usage=lambda _p: (100 * wsl_accel.GIB, 0, 100 * wsl_accel.GIB),
    )
    assert "_hub_skip_wsl_dump_cache" not in ctx.payload["options"]


def test_prepare_dump_cache_respects_cancel_during_scan(tmp_path, monkeypatch):
    from hub import wsl_accel

    monkeypatch.setattr(wsl_accel, "CACHE_ROOT", tmp_path / "cache")
    dump = tmp_path / "dump"
    (dump / "exefs").mkdir(parents=True)
    (dump / "exefs" / "main").write_bytes(b"M")
    with pytest.raises(wsl_accel.AccelCancelled):
        wsl_accel.prepare_dump_cache(
            [(dump, ".")],
            slug="fefw",
            emit=lambda _p, _m: None,
            cancel_check=lambda: True,
        )


def test_sync_excludes_include_orbitals_work_and_session():
    from hub import wsl_accel

    assert "_work" in wsl_accel.SYNC_EXCLUDES
    assert ".orbitals-build-session.json" in wsl_accel.SYNC_EXCLUDES
