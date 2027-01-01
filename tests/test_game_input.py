# ps5-recomp-windows — Unit tests for per-port game input layouts (Switch, Wii, Wii U).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify how Wii and Wii U game folders are resolved, found, rejected, and passed to engines."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub.catalog import PortEntry  # noqa: E402
from hub.diagnostics import validate_dump_dir  # noqa: E402
from hub.game_input import find_game_root, game_input_problem, resolve_game_input  # noqa: E402


def _port(**extra: object) -> PortEntry:
    return PortEntry.from_dict({"id": "example", "title_id": "PPSA99999", "name": "Example", **extra})


def _wii(root: Path) -> Path:
    (root / "sys").mkdir(parents=True)
    (root / "files").mkdir()
    (root / "sys" / "main.dol").write_bytes(b"dol")
    return root


def _wiiu(root: Path) -> Path:
    for name in ("code", "content", "meta"):
        (root / name).mkdir(parents=True)
    (root / "code" / "game.rpx").write_bytes(b"rpx")
    return root


def test_resolve_game_input_priority_and_default() -> None:
    assert resolve_game_input(_port()) == "switch"
    assert resolve_game_input(_port(game_input="WiiU")) == "wiiu"
    assert resolve_game_input(_port(capabilities={"game_input": "wii"})) == "wii"
    assert resolve_game_input(_port(game_input="wiiu"), {"game_input": "wii"}) == "wii"
    assert resolve_game_input(_port(game_input="unknown")) == "switch"


def test_find_game_root_direct_nested_and_mixed_case(tmp_path: Path) -> None:
    wii = _wii(tmp_path / "wii" / "DATA")
    wiiu = _wiiu(tmp_path / "wiiu" / "a" / "b")
    assert find_game_root(wii, "wii") == wii
    assert find_game_root(tmp_path / "wii", "wii") == wii
    assert find_game_root(tmp_path / "wiiu", "wiiu") == wiiu
    assert find_game_root(tmp_path, "wiiu") is None  # three levels down
    assert find_game_root(wii, "wiiu") is None
    upper = tmp_path / "upper"
    (upper / "SYS").mkdir(parents=True)
    (upper / "Files").mkdir()
    (upper / "SYS" / "MAIN.DOL").write_bytes(b"dol")
    assert find_game_root(upper, "wii") == upper


def test_folders_without_program_and_disc_images_are_rejected(tmp_path: Path) -> None:
    empty = _wiiu(tmp_path / "empty")
    (empty / "code" / "game.rpx").unlink()
    assert validate_dump_dir(empty, "wiiu").status == "fail"
    disc = tmp_path / "game.iso"
    disc.write_bytes(b"iso")
    check = validate_dump_dir(disc, "wii")
    assert check.status == "fail" and "not supported" in check.fix_hint
    assert "sys/ + files/" in game_input_problem(tmp_path, "wii")
    assert validate_dump_dir(_wii(tmp_path / "ok"), "wii").status == "ok"


def test_engine_receives_the_found_folder(tmp_path: Path) -> None:
    pytest.importorskip("PyQt6.QtCore")
    from hub.engine_runner import BuildRequest, normalize_port_options

    root = _wiiu(tmp_path / "dump" / "game")
    request = BuildRequest(port=_port(), game_path=tmp_path / "dump", out_root=tmp_path / "out")
    opts = normalize_port_options(request, {"game_input": "wiiu"})
    assert opts["game_dir"] == opts["game_input"] == str(root)
    with pytest.raises(ValueError, match="Wii game folder"):
        normalize_port_options(request, {"game_input": "wii"})
    # Ports that declare nothing keep the Switch path untouched.
    assert normalize_port_options(request)["game_dir"] == str(tmp_path / "dump")
