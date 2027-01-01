# ps5-recomp-windows — Per-port game input layouts (Switch, Wii, Wii U).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Describe and locate the already-decrypted game dump layout that a port engine expects.

Ports declare ``"game_input"`` in ``port_config.json`` or the catalog. Ports that do not declare it
keep the Switch behaviour. Only extracted folders are accepted for Wii and Wii U: disc images hold
encrypted partitions, and neither the Hub nor an engine may ask for keys.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GAME_INPUT_SWITCH = "switch"


@dataclass(frozen=True)
class FolderLayout:
    """An extracted game dump recognised by the folders and the main program it contains."""

    label: str
    folders: tuple[str, ...]
    example: str
    disc_exts: tuple[str, ...]
    has_program: Callable[[Path], bool]


def _child_ci(parent: Path, name: str) -> Path | None:
    exact = parent / name
    if exact.exists():
        return exact
    try:
        return next((c for c in parent.iterdir() if c.name.lower() == name), None)
    except OSError:
        return None


def _has_wii_program(root: Path) -> bool:
    sys_dir = _child_ci(root, "sys")
    dol = _child_ci(sys_dir, "main.dol") if sys_dir is not None else None
    return dol is not None and dol.is_file()


def _has_wiiu_program(root: Path) -> bool:
    code = _child_ci(root, "code")
    if code is None:
        return False
    try:
        return any(c.is_file() and c.suffix.lower() == ".rpx" for c in code.iterdir())
    except OSError:
        return False


FOLDER_LAYOUTS: dict[str, FolderLayout] = {
    "wii": FolderLayout(
        label="Wii",
        folders=("sys", "files"),
        example="sys/ + files/",
        disc_exts=(".iso", ".wbfs", ".rvz", ".wia", ".gcz", ".ciso"),
        has_program=_has_wii_program,
    ),
    "wiiu": FolderLayout(
        label="Wii U",
        folders=("code", "content", "meta"),
        example="code/ + content/ + meta/",
        disc_exts=(".wud", ".wux", ".wua", ".iso"),
        has_program=_has_wiiu_program,
    ),
}


def resolve_game_input(port: Any, port_config: dict[str, Any] | None = None) -> str:
    """Return the port's input kind (strict priority: port_config > catalog > ``"switch"``)."""
    cfg = port_config or {}
    caps = cfg.get("capabilities") if isinstance(cfg.get("capabilities"), dict) else {}
    for raw in (cfg.get("game_input"), caps.get("game_input"), getattr(port, "game_input", "")):
        kind = str(raw or "").strip().lower()
        if kind == GAME_INPUT_SWITCH or kind in FOLDER_LAYOUTS:
            return kind
    return GAME_INPUT_SWITCH


def find_game_root(path: Path, kind: str, *, max_depth: int = 2) -> Path | None:
    """Return the folder in *path* that holds the *kind* layout, searching *max_depth* levels down."""
    layout = FOLDER_LAYOUTS[kind]
    level = [path] if path.is_dir() else []
    for depth in range(max_depth + 1):
        for folder in level:
            dirs = [_child_ci(folder, name) for name in layout.folders]
            if all(d is not None and d.is_dir() for d in dirs) and layout.has_program(folder):
                return folder
        if depth == max_depth:
            break
        nested: list[Path] = []
        for folder in level:
            try:
                nested.extend(c for c in folder.iterdir() if c.is_dir() and not c.name.startswith("."))
            except OSError:
                continue
        level = sorted(nested, key=lambda p: str(p).lower())
    return None


def game_input_problem(path: Path, kind: str) -> str:
    """Explain why *path* cannot be used as *kind* input."""
    layout = FOLDER_LAYOUTS[kind]
    if path.is_file() and path.suffix.lower() in layout.disc_exts:
        return (
            f"{layout.label} disc images ({path.suffix.lower()}) are not supported. "
            f"Extract your own dump first and select the folder with {layout.example}."
        )
    return f"Select your already-decrypted {layout.label} game folder ({layout.example})."
