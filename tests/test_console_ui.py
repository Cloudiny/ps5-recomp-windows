# ps5-recomp-windows — Offscreen PyQt6 tests for console UI primitives & GameWorkspaceWidget.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Strict TDD test suite for hub.console_ui and hub.game_workspace."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PyQt6.QtCore import QEvent, QObject, QThread, Qt
from PyQt6.QtGui import QColor, QKeyEvent
from PyQt6.QtWidgets import QApplication, QGroupBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hub import catalog  # noqa: E402
from hub.artwork import staged_artwork_dir  # noqa: E402
from hub.ps5_ftp import PS5ConnectionConfig  # noqa: E402


_QT_APP: QApplication | None = None


def _app() -> QApplication:
    global _QT_APP
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        _QT_APP = inst
        return inst
    _QT_APP = QApplication(["ps5-recomp-hub-console-test"])
    return _QT_APP


def _pump_until(predicate, *, timeout_s: float = 3.0) -> None:
    app = _app()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    app.processEvents()
    assert predicate(), "Timed out waiting for Qt condition"


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path


def _catalog_port(port_id: str) -> catalog.PortEntry:
    entries, _ = catalog.load_catalog(prefer_live=False)
    for entry in entries:
        if entry.id == port_id:
            return entry
    raise AssertionError(f"Missing port {port_id!r} in fallback catalog")


def _make_cover_png(path: Path, rgba: tuple[int, int, int, int] = (48, 128, 240, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (600, 900), rgba)
    for y in range(120, 420):
        for x in range(100, 500):
            img.putpixel((x, y), (245, 197, 66, 255))
    img.save(path, format="PNG")
    return path


def test_dualsense_icon_renders_1x_and_2x_dpr_and_colors() -> None:
    _app()
    from hub.console_ui import DUALSENSE_COLORS, DualSenseIcon

    expected_colors = {
        "cross": "#7cb8ff",
        "✕": "#7cb8ff",
        "circle": "#ff7c7c",
        "○": "#ff7c7c",
        "triangle": "#6be3b0",
        "△": "#6be3b0",
        "square": "#e58cff",
        "□": "#e58cff",
    }
    for sym, hex_col in expected_colors.items():
        icon = DualSenseIcon(sym, size=28)
        assert icon.color().name().lower() == hex_col
        pm_1x = icon.to_pixmap(dpr=1.0)
        pm_2x = icon.to_pixmap(dpr=2.0)
        assert not pm_1x.isNull()
        assert not pm_2x.isNull()
        assert pm_1x.width() == 28 and pm_1x.height() == 28
        assert pm_2x.width() == 56 and pm_2x.height() == 56
        assert pm_2x.devicePixelRatio() == pytest.approx(2.0)
        img = pm_1x.toImage()
        target = QColor(hex_col)
        found_target = any(
            abs(img.pixelColor(x, y).red() - target.red()) < 45
            and abs(img.pixelColor(x, y).green() - target.green()) < 45
            and abs(img.pixelColor(x, y).blue() - target.blue()) < 45
            for y in range(img.height())
            for x in range(img.width())
        )
        assert found_target, f"Symbol {sym!r} did not paint expected color {hex_col}"
        icon.close()

    for shoulder in ("l1", "L1", "r1", "R1"):
        badge = DualSenseIcon(shoulder, size=28)
        pm_1x = badge.to_pixmap(dpr=1.0)
        pm_2x = badge.to_pixmap(dpr=2.0)
        assert not pm_1x.isNull() and not pm_2x.isNull()
        assert pm_2x.width() > pm_1x.width()
        assert pm_2x.devicePixelRatio() == pytest.approx(2.0)
        badge.close()

    assert DUALSENSE_COLORS["square"].lower() == "#e58cff"


def test_console_hint_bar_updates_between_home_and_workspace() -> None:
    _app()
    from hub.console_ui import ConsoleHintBar

    bar = ConsoleHintBar()
    try:
        bar.set_mode("home")
        home_hints = bar.hints()
        assert len(home_hints) >= 3
        home_labels = " ".join(label for _, label in home_hints).lower()
        assert "workspace" in home_labels or "open" in home_labels

        bar.set_mode("workspace", tab_key="build")
        ws_hints = bar.hints()
        assert ws_hints != home_hints
        ws_labels = " ".join(label for _, label in ws_hints).lower()
        assert "tab" in ws_labels or "back" in ws_labels or "home" in ws_labels

        custom = [("✕", "Build PS5"), ("○", "Back Home")]
        bar.set_hints(custom)
        assert bar.hints() == custom
    finally:
        bar.close()


def test_console_tab_bar_hides_mods_and_step_tab_skips_hidden() -> None:
    _app()
    from hub.console_ui import ConsoleTabBar

    tabs = ConsoleTabBar()
    try:
        seen: list[str] = []
        tabs.tab_changed.connect(seen.append)

        assert tabs.is_tab_visible("mods") is True
        assert tabs.current_key() == "build"

        tabs.set_tab_visible("mods", False)
        assert tabs.is_tab_visible("mods") is False
        assert "mods" not in tabs.visible_tab_keys()

        assert tabs.step_tab(+1) == "saves"
        assert tabs.current_key() == "saves"
        assert tabs.step_tab(-1) == "build"
        assert tabs.current_key() == "build"

        # Wrap backwards from first visible tab to last visible tab (artwork — no settings tab)
        assert "settings" not in tabs.visible_tab_keys()
        assert tabs.step_tab(-1) == "artwork"
        assert tabs.step_tab(+1) == "build"
        assert "mods" not in seen

        # Hiding active tab falls back cleanly to a visible tab
        tabs.set_tab_visible("mods", True)
        tabs.set_current_tab("mods")
        assert tabs.current_key() == "mods"
        tabs.set_tab_visible("mods", False)
        assert tabs.current_key() != "mods"
        assert tabs.is_tab_visible(tabs.current_key()) is True

        # cycle_tab alias works identically
        assert tabs.cycle_tab(+1) in tabs.visible_tab_keys()
    finally:
        tabs.close()


def test_six_stage_progress_bar_stages_alias_and_zero_idle_cpu() -> None:
    _app()
    from hub.console_ui import SixStageProgressBar, StagedProgressWidget

    assert StagedProgressWidget is SixStageProgressBar
    bar = SixStageProgressBar()
    try:
        labels = [lbl.text() for lbl in bar.findChildren(QLabel)]
        joined = " ".join(labels)
        for stage_name in ("Engine", "Dump", "Build", "Shaders", "Pack", "Deploy"):
            assert stage_name in joined

        assert bar._pulse_timer.isActive() is False
        assert bar.is_animating() is False

        bar.set_stage(2, "Recompiling C++", active=True)
        bar._start_ts = time.monotonic() - 120.0
        bar.set_progress(40, "Compiling modules")
        assert bar.stage_index() == 2
        assert bar.percent() == 40
        assert "Est." in bar._eta_lbl.text() and "left" in bar._eta_lbl.text()
        assert bar._pulse_timer.isActive() is True
        assert bar.is_animating() is True

        bar.set_complete("Build finished")
        assert bar.percent() == 100
        assert "Finished in" in bar._eta_lbl.text()
        assert bar._pulse_timer.isActive() is False
        assert bar.is_animating() is False

        bar.set_stage(1, "Extracting dump", active=True)
        assert bar._pulse_timer.isActive() is True
        bar.set_cancelled("Cancelled")
        assert bar._pulse_timer.isActive() is False

        bar.set_stage(3, "Shaders", active=True)
        assert bar._pulse_timer.isActive() is True
        bar.set_failed("Error")
        assert bar._pulse_timer.isActive() is False

        bar.set_stage(0, "Engine", active=True)
        assert bar._pulse_timer.isActive() is True
        bar.reset()
        assert bar.percent() == 0
        assert bar._pulse_timer.isActive() is False
    finally:
        bar.close()


def test_ps5_connection_dialog_loads_saves_and_probes(isolated_env: Path) -> None:
    _app()
    from hub.console_ui import PS5ConnectionDialog

    catalog.set_ps5_prefs(ip="192.168.1.42", port=2121, storage="/mnt/ext1")
    probed_configs: list[PS5ConnectionConfig] = []

    def fake_probe(cfg: PS5ConnectionConfig) -> list[str]:
        probed_configs.append(cfg)
        return ["/mnt/ext1", "/data"]

    dlg = PS5ConnectionDialog(probe_fn=fake_probe)
    try:
        cfg0 = dlg.connection_config()
        assert cfg0.host == "192.168.1.42"
        assert cfg0.port == 2121
        assert cfg0.storage_root == "/mnt/ext1"

        # Storage combo only exposes Internal SSD (/data) and M.2 SSD (/mnt/ext1) — NO auto, NO USB
        combo_data = [dlg.storage_combo.itemData(i) for i in range(dlg.storage_combo.count())]
        combo_texts = [dlg.storage_combo.itemText(i).lower() for i in range(dlg.storage_combo.count())]
        assert combo_data == ["/data", "/mnt/ext1"]
        assert not any("auto" in t or "usb" in t for t in combo_texts)

        dlg.host_input.setText("10.0.0.88")
        dlg.port_input.setValue(2222)
        dlg.select_storage_root("/data")

        dlg.test_connection()
        _pump_until(lambda: len(probed_configs) == 1 and not dlg.is_probing())
        assert probed_configs[0].host == "10.0.0.88"
        assert probed_configs[0].port == 2222
        assert probed_configs[0].storage_root == "/data"
        assert "/mnt/ext1" in dlg.status_label.text()

        dlg.accept()
        saved = catalog.get_ps5_prefs()
        assert saved == {
            "ps5_ip": "10.0.0.88",
            "ps5_port": 2222,
            "ps5_storage": "/data",
        }
    finally:
        dlg.shutdown()
        dlg.close()


def test_workspace_conditional_mods_and_keyboard_navigation(isolated_env: Path) -> None:
    app = _app()
    from hub.game_workspace import GameWorkspaceWidget

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        ws.resize(1280, 760)
        ws.show()
        app.processEvents()

        fefw = _catalog_port("fefw")
        ws.set_port(fefw)
        assert ws.is_mods_tab_visible() is False
        assert ws.current_tab_key() == "build"

        # E cycles to next visible tab, skipping hidden mods tab
        ws.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_E, Qt.KeyboardModifier.NoModifier))
        assert ws.current_tab_key() == "saves"
        ws.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Q, Qt.KeyboardModifier.NoModifier))
        assert ws.current_tab_key() == "build"

        # totk supports mods -> Mods tab becomes visible
        totk = _catalog_port("totk")
        ws.set_port(totk)
        assert ws.is_mods_tab_visible() is True
        ws.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_E, Qt.KeyboardModifier.NoModifier))
        assert ws.current_tab_key() == "mods"

        # Esc emits back_requested when no QLineEdit has focus
        backs: list[bool] = []
        ws.back_requested.connect(lambda: backs.append(True))
        ws.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        assert backs == [True]

        # Esc does NOT emit back_requested while a QLineEdit has focus
        ws.set_current_tab("build")
        ws._dump_edit.setFocus()
        app.processEvents()
        ws.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
        assert backs == [True]
    finally:
        ws.shutdown_workers()
        ws.close()


def test_workspace_build_tab_paths_classic_signal_and_is_busy(isolated_env: Path, tmp_path: Path) -> None:
    app = _app()
    from hub.console_ui import SixStageProgressBar
    from hub.game_workspace import GameWorkspaceWidget

    fefw = _catalog_port("fefw")
    dump_dir = tmp_path / "dumps" / "fefw"
    out_dir = tmp_path / "out" / "fefw"
    dump_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        ws.set_port(fefw)
        assert ws.findChild(SixStageProgressBar) is not None

        ws._dump_edit.setText(str(dump_dir))
        ws._out_edit.setText(str(out_dir))
        app.processEvents()

        saved_paths = catalog.get_port_paths("fefw")
        assert saved_paths["dump_path"] == str(dump_dir)
        assert saved_paths["out_root"] == str(out_dir)

        # Settings tab removed; Output Folder lives directly next to Decrypted Dump on Build & Deploy
        assert "settings" not in ws._tab_pages
        assert ws._resolved_out_root() == out_dir

        classic_ports: list[object] = []
        ws.classic_builder_requested.connect(classic_ports.append)
        ws._classic_btn.click()
        assert len(classic_ports) == 1 and classic_ports[0].id == "fefw"

        assert ws.is_busy() is False

        class _SleepingThread(QThread):
            def run(self) -> None:
                time.sleep(0.15)

        t = _SleepingThread(ws)
        ws._track_worker(t)
        t.start()
        assert ws.is_busy() is True
        t.wait(2000)
        app.processEvents()
        assert ws.is_busy() is False
    finally:
        ws.shutdown_workers()
        ws.close()

    # Re-open workspace and verify persisted paths reload automatically
    ws2 = GameWorkspaceWidget(offline_preview=True)
    try:
        ws2.set_port(fefw)
        assert ws2._dump_edit.text() == str(dump_dir)
        assert ws2._out_edit.text() == str(out_dir)
        assert ws2._resolved_out_root() == out_dir
    finally:
        ws2.shutdown_workers()
        ws2.close()


def test_workspace_artwork_tab_single_image_only_previews_and_deploy(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    import hub.game_workspace as gw
    from hub.game_workspace import GameWorkspaceWidget

    fefw = _catalog_port("fefw")
    cover_png = _make_cover_png(tmp_path / "my_cover.png")

    deployed_calls: list[tuple[str, Path]] = []

    def fake_deploy_appmeta(cfg, title_id, art_dir, **kwargs):
        deployed_calls.append((title_id, Path(art_dir)))
        return [f"/user/appmeta/{title_id}/icon0.png"]

    monkeypatch.setattr(gw, "deploy_appmeta", fake_deploy_appmeta)

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        ws.set_port(fefw)
        ws.set_current_tab("artwork")

        art_page = ws._tab_pages["artwork"]
        # Strictly ZERO transparent logo widgets/labels/buttons anywhere in Artwork tab!
        all_texts = []
        for w in art_page.findChildren(QObject):
            if hasattr(w, "text") and callable(w.text):
                all_texts.append(str(w.text()).lower())
            if hasattr(w, "placeholderText") and callable(w.placeholderText):
                all_texts.append(str(w.placeholderText()).lower())
            all_texts.append(str(w.objectName()).lower())
        assert not any("logo" in txt for txt in all_texts), f"Unexpected logo control in Artwork tab: {all_texts}"

        updated: list[str] = []
        ws.cover_updated.connect(updated.append)

        ws.set_artwork_cover_path(cover_png)
        app.processEvents()

        assert not ws._preview_card_lbl.pixmap().isNull()
        assert not ws._preview_icon_lbl.pixmap().isNull()
        assert not ws._preview_hero_lbl.pixmap().isNull()

        ws._apply_artwork_btn.click()
        app.processEvents()

        assert updated == ["fefw"]
        assert catalog.get_custom_cover("fefw") == staged_artwork_dir("fefw") / "hub_card.png"
        assert (staged_artwork_dir("fefw") / "icon0.png").is_file()
        assert (staged_artwork_dir("fefw") / "pic0.png").is_file()
        assert not ws._artwork_banner.isHidden()
        assert "applied" in ws._artwork_banner.text().lower()

        ws.set_ps5_config(PS5ConnectionConfig(host="192.168.1.99", port=2121))
        ws._deploy_artwork_btn.click()
        _pump_until(lambda: len(deployed_calls) == 1 and not ws.is_busy())
        assert deployed_calls[0][0] == fefw.title_id
        assert deployed_calls[0][1] == staged_artwork_dir("fefw")

        ws._reset_artwork_btn.click()
        app.processEvents()
        assert updated == ["fefw", "fefw"]
        assert catalog.get_custom_cover("fefw") is None
    finally:
        ws.shutdown_workers()
        ws.close()


def test_workspace_saves_logs_settings_and_offscreen_screenshots(
    isolated_env: Path, tmp_path: Path
) -> None:
    app = _app()
    from hub.game_workspace import GameWorkspaceWidget

    totk = _catalog_port("totk")
    cover_png = _make_cover_png(tmp_path / "totk_cover.png", (16, 185, 129, 255))

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        ws.resize(1280, 760)
        ws.set_port(totk)
        ws.set_artwork_cover_path(cover_png)
        ws.show()
        app.processEvents()

        # Verify Saves & Logs controls + Report Issue & Extract PS5 Logs (GitHub)
        saves_page = ws._tab_pages["saves"]
        btn_texts = {b.text().lower().replace("&&", "&") for b in saves_page.findChildren(QPushButton)}
        assert any("export save" in t for t in btn_texts)
        assert any("import save" in t for t in btn_texts)
        assert any("pull ps5 logs" in t for t in btn_texts)
        assert any("extract logs (.zip)" in t for t in btn_texts)
        assert any("open github issue" in t for t in btn_texts)
        assert any("attach screenshots" in t for t in btn_texts)
        assert len(saves_page.findChildren(QPlainTextEdit)) >= 2

        # Verify Settings tab is removed and remaining 4 tabs render > 15 KB crisp PNGs
        assert "settings" not in ws._tab_pages
        assert ws._tab_bar.visible_tab_keys() == ["build", "mods", "saves", "artwork"]

        for tab_key in ("build", "mods", "saves", "artwork"):
            assert ws.set_current_tab(tab_key) is True
            app.processEvents()
            snap = ws.grab()
            assert not snap.isNull()
            out_png = tmp_path / f"ws_{tab_key}.png"
            assert snap.save(str(out_png), "PNG") is True
            assert out_png.stat().st_size > 15_000, f"Screenshot for {tab_key} looks empty"
    finally:
        ws.shutdown_workers()
        ws.close()


def test_qt_ampersands_escaped_across_buttons_and_groupboxes(isolated_env: Path) -> None:
    import re
    _app()
    from hub.console_ui import ConsoleTabBar, PS5ConnectionDialog
    from hub.game_workspace import GameWorkspaceWidget

    single_amp = re.compile(r"(?<!&)&(?!&)")

    tabs = ConsoleTabBar()
    try:
        assert tabs.tab_label("build") == "Build & Deploy"
        assert tabs.tab_label("saves") == "Saves & Logs"
        for btn in tabs.findChildren(QPushButton):
            assert not single_amp.search(btn.text()), f"Unescaped '&' in ConsoleTabBar button: {btn.text()!r}"
    finally:
        tabs.close()

    dlg = PS5ConnectionDialog()
    try:
        for btn in dlg.findChildren(QPushButton):
            assert not single_amp.search(btn.text()), f"Unescaped '&' in PS5ConnectionDialog button: {btn.text()!r}"
    finally:
        dlg.shutdown()
        dlg.close()

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        for btn in ws.findChildren(QPushButton):
            assert not single_amp.search(btn.text()), f"Unescaped '&' in workspace button: {btn.text()!r}"
        for box in ws.findChildren(QGroupBox):
            assert not single_amp.search(box.title()), f"Unescaped '&' in workspace groupbox: {box.title()!r}"
    finally:
        ws.shutdown_workers()
        ws.close()


def test_workspace_no_sync_probe_on_init_out_root_session_id_and_artwork_polish(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    import hub.game_workspace as gw
    from hub.game_workspace import GameWorkspaceWidget
    from hub.wsl_runtime import RuntimeStatus

    # 1. Init with offline_preview=False must NOT call probe_runtime_status() synchronously
    monkeypatch.setattr(
        gw,
        "probe_runtime_status",
        lambda: (_ for _ in ()).throw(AssertionError("probe_runtime_status must not run synchronously on init")),
    )
    ws = GameWorkspaceWidget(offline_preview=False)
    try:
        st = RuntimeStatus(
            is_windows=True,
            wsl_installed=True,
            distro_ready=True,
            sdk_ready=True,
            rootfs_bundled=True,
            sdk_bundled=True,
            detail="PS5RecompHub-v2 + ps5-kit-v1 ready (async)",
        )
        ws.set_runtime_status(st)

        # 2. _start_build passes out_root, selected PS5 storage_root, and ALWAYS include_shaders=True
        fefw = _catalog_port("fefw")
        totk = _catalog_port("totk")
        ws.set_port(fefw)
        ws.set_ps5_config(PS5ConnectionConfig(host="192.168.1.99", port=2121, storage_root="/mnt/ext1"))
        parent_out = tmp_path / "custom_out"
        ws._out_edit.setText(str(parent_out))
        captured_reqs: list[Any] = []

        class _FakeBuildWorker(QThread):
            stage_changed = gw.EngineBuildWorker.stage_changed
            progress = gw.EngineBuildWorker.progress
            log_line = gw.EngineBuildWorker.log_line
            finished_ok = gw.EngineBuildWorker.finished_ok
            failed = gw.EngineBuildWorker.failed
            cancelled = gw.EngineBuildWorker.cancelled

            def __init__(self, req: Any, parent: Any = None) -> None:
                super().__init__(parent)
                captured_reqs.append(req)

            def start(self, *_a: Any, **_kw: Any) -> None:
                return

        monkeypatch.setattr(gw, "EngineBuildWorker", _FakeBuildWorker)
        ws._start_build("build")
        assert len(captured_reqs) == 1
        assert captured_reqs[0].out_root == parent_out
        assert captured_reqs[0].eboot_only is False
        assert captured_reqs[0].include_shaders is True
        assert captured_reqs[0].storage_root == "/mnt/ext1"
        assert not hasattr(ws, "_shaders_check")

        # 3. Monotonic _port_session_id discards stale _run_task callbacks after set_port()
        ws._build_worker = None
        seen_results: list[str] = []
        seen_errors: list[str] = []
        seen_msgs: list[str] = []

        def slow_task(cb):
            cb("from old port")
            time.sleep(0.12)
            return "stale-ok"

        ws._run_task(
            slow_task,
            on_ok=seen_results.append,
            on_err=seen_errors.append,
            on_msg=seen_msgs.append,
        )
        ws.set_port(totk)
        assert ws._port_session_id >= 2
        _pump_until(lambda: not ws.is_busy())
        app.processEvents()
        assert seen_results == []
        assert seen_errors == []

        # 4. Artwork apply error handling + _deploy_artwork_to_ps5 regenerates with slider tweaks
        cover_png = _make_cover_png(tmp_path / "cov.png")
        ws.set_artwork_cover_path(cover_png)
        ws.set_ps5_config(PS5ConnectionConfig(host="192.168.1.99", port=2121))

        # Test error handling in _apply_artwork_cover
        monkeypatch.setattr(gw.QMessageBox, "warning", lambda *a, **kw: None)
        orig_apply = gw.apply_port_cover
        monkeypatch.setattr(gw, "apply_port_cover", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("bad img")))
        ws._apply_artwork_cover()
        assert "bad img" in ws._artwork_status_lbl.text()

        # Restore and verify _deploy_artwork_to_ps5 regenerates with current slider options
        apply_calls: list[Any] = []
        def tracking_apply(port_id, cover_path, *, options=None, **kwargs):
            apply_calls.append(options)
            return orig_apply(port_id, cover_path, options=options, **kwargs)

        monkeypatch.setattr(gw, "apply_port_cover", tracking_apply)
        monkeypatch.setattr(gw, "deploy_appmeta", lambda *a, **kw: ["/user/appmeta/PPSA99199/icon0.png"])

        ws._apply_artwork_cover()
        assert len(apply_calls) == 1
        ws._zoom_slider.setValue(175)
        ws._deploy_artwork_to_ps5()
        _pump_until(lambda: not ws.is_busy())
        assert len(apply_calls) == 2
        assert apply_calls[1].zoom == pytest.approx(1.75)

        # 5. Strictly decrypted dump folders or .nup only: zero prod.keys inputs, encrypted files rejected
        assert not hasattr(ws, "_keys_edit")
        assert hasattr(ws, "_dump_nup_btn") and ".nup" in ws._dump_nup_btn.text()
        all_texts = " ".join(
            w.text() for w in ws.findChildren(QLabel)
        ) + " " + " ".join(
            e.placeholderText() for e in ws.findChildren(QLineEdit)
        )
        assert "prod.keys" not in all_texts.lower()
        assert ".nsp" not in all_texts.lower()
        assert ".xci" not in all_texts.lower()

        from hub.engine_runner import BuildRequest, normalize_port_options
        nup_opts = normalize_port_options(BuildRequest(port=totk, game_path=tmp_path / "game.nup"))
        assert nup_opts["game_dir"] == str(tmp_path / "game.nup")
        for bad_ext in ("game.nsp", "game.xci", "game.nsz", "game.xcz"):
            with pytest.raises(ValueError, match="already-decrypted"):
                normalize_port_options(BuildRequest(port=totk, game_path=tmp_path / bad_ext))
    finally:
        ws.shutdown_workers()
        ws.close()


def test_workspace_no_duplicate_controls_smart_deploy_and_appimage_output_root(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    import hub
    import hub.game_workspace as gw
    from hub.engine_runner import _default_build_out_root
    from hub.game_workspace import GameWorkspaceWidget

    # 1. AppImage / read-only /tmp/.mount_* must NEVER become the default output folder
    monkeypatch.setenv("APPIMAGE", "/home/saul/PS5RecompHub-v0.3.0-linux-x64.AppImage")
    monkeypatch.setenv("PS5_RECOMP_HUB_ROOT", "/tmp/.mount_PS5RecLoAebH/usr/share/ps5-recomp-hub")
    fake_home = tmp_path / "home"
    fake_home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    assert hub.is_ephemeral_mount_path("/tmp/.mount_PS5RecLoAebH/usr/share/ps5-recomp-hub/out") is True
    assert hub.default_output_root() == fake_home / "PS5RecompBuilds"
    assert "/tmp/.mount_" not in str(_default_build_out_root("fefw"))

    # Even a stale saved /tmp/.mount_* out_root must be sanitized away
    catalog.set_port_paths("fefw", out_root="/tmp/.mount_PS5RecOld/usr/share/ps5-recomp-hub/out")

    fefw = _catalog_port("fefw")
    title_calls: list[bool] = []
    ffpkg_calls: list[Path] = []

    class _FakeDeploySummary:
        def __init__(self, mode: str) -> None:
            self.uploaded = ["eboot.bin"]
            self.storage_root = "/data"
            self.mode = mode

    def fake_deploy_title(cfg, title_id, slug, title_dir, *, fast_update=False, **kwargs):
        title_calls.append(bool(fast_update))
        return _FakeDeploySummary("fast" if fast_update else "full")

    def fake_deploy_ffpkg(cfg, title_id, ffpkg_path, **kwargs):
        ffpkg_calls.append(Path(ffpkg_path))
        return _FakeDeploySummary("ffpkg")

    monkeypatch.setattr(gw, "deploy_title", fake_deploy_title)
    monkeypatch.setattr(gw, "deploy_ffpkg", fake_deploy_ffpkg)

    ws = GameWorkspaceWidget(offline_preview=True)
    try:
        ws.set_port(fefw)
        assert ws._out_edit.text() == ""
        assert "/tmp/.mount_" not in ws._out_edit.placeholderText()
        assert ws._resolved_out_root() == fake_home / "PS5RecompBuilds" / "fefw"

        # 2. No duplicate eboot.bin Only checkbox, no Pre-compiled Shaders checkbox, no separate Deploy .ffpkg button
        assert not hasattr(ws, "_eboot_only_check")
        assert not hasattr(ws, "_shaders_check")
        assert not hasattr(ws, "_deploy_ffpkg_btn")
        build_btn_texts = [b.text().lower() for b in ws._tab_pages["build"].findChildren(QPushButton)]
        assert not any("deploy .ffpkg" in t for t in build_btn_texts)
        assert any("eboot.bin" in t for t in build_btn_texts)

        # 3. Smart Deploy to PS5 (FTP) vs Send eboot.bin (Fast Update)
        ws.set_ps5_config(PS5ConnectionConfig(host="192.168.1.50", port=2121, storage_root="/data"))
        custom_out = tmp_path / "builds"
        tdir = custom_out / f"{fefw.title_id}-vulkan"
        tdir.mkdir(parents=True)
        (tdir / "eboot.bin").write_bytes(b"ELF")
        ws._out_edit.setText(str(custom_out))
        app.processEvents()

        # Default (Pack .ffpkg unchecked) -> full folder deploy_title(fast_update=False)
        ws._deploy_btn.click()
        _pump_until(lambda: len(title_calls) == 1 and not ws.is_busy())
        assert title_calls == [False]
        assert ffpkg_calls == []

        # Fast Update button -> deploy_title(fast_update=True)
        ws._fast_update_btn.click()
        _pump_until(lambda: len(title_calls) == 2 and not ws.is_busy())
        assert title_calls == [False, True]

        # Single-file .ffpkg build option is removed (loose files only; next major version runs natively on PS5)
        assert ws._ffpkg_check.isVisible() is False
        assert ws._ffpkg_check.isEnabled() is False
        assert ws._ffpkg_check.isChecked() is False
        # Even if a stale .ffpkg exists locally, smart deploy always uploads loose files
        ffpkg_file = custom_out / "fefw" / f"{fefw.title_id}.ffpkg"
        ffpkg_file.parent.mkdir(parents=True, exist_ok=True)
        ffpkg_file.write_bytes(b"FFPKG")
        ws._deploy_btn.click()
        _pump_until(lambda: len(title_calls) == 3 and not ws.is_busy())
        assert title_calls == [False, True, False]
        assert ffpkg_calls == []
    finally:
        ws.shutdown_workers()
        ws.close()


def test_workspace_mods_tab_autoloads_gamebanana_and_artwork_fetches_url(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app()
    import hub.game_workspace as gw
    import hub.mods_browser as mb
    from hub.game_workspace import GameWorkspaceWidget
    from hub.mods import GameBananaMod
    from hub.ps5_ftp import InstalledTitleStatus

    totk = _catalog_port("totk")
    gb_queries: list[tuple[int, str, str, bool]] = []

    def fake_browse_mods(game_id: int, *, query: str = "", sort: str = "default", ps5_romfs_only: bool = True, **kwargs):
        gb_queries.append((game_id, query, sort, ps5_romfs_only))
        return [
            GameBananaMod(
                mod_id=101,
                name="Ronza's Armor",
                author="Orbiterrr",
                category="Playable Characters",
                likes=7,
                views=457,
                summary="Armor from Age of Imprisonment.",
            ),
            GameBananaMod(
                mod_id=102,
                name="Steam Controller Icons",
                author="LolcatPlays",
                category="UI",
                likes=12,
                summary="Clean controller icons.",
            ),
        ]

    fetched_urls: list[str] = []
    downloaded_png = _make_cover_png(tmp_path / "fetched.png", (200, 50, 90, 255))

    def fake_fetch_cover_from_url(url: str, port_id: str, **kwargs) -> Path:
        fetched_urls.append(url)
        return downloaded_png

    monkeypatch.setattr(mb, "browse_gamebanana_mods", fake_browse_mods)
    monkeypatch.setattr(mb, "fetch_mod_image_bytes", lambda url, **kw: None)
    monkeypatch.setattr(gw, "fetch_cover_from_url", fake_fetch_cover_from_url)
    monkeypatch.setattr(gw, "probe_runtime_status", lambda: None)

    ws = GameWorkspaceWidget(offline_preview=False)
    try:
        ws.set_port(totk)

        # Loose-files-only notice & Output Folder show clear visible tips (no .ffpkg + native PS5 notice + SSD/NVMe)
        ffpkg_note = ws._ffpkg_hint_lbl.text().lower()
        assert "loose files" in ffpkg_note and "ps5" in ffpkg_note and ".ffpkg" in ffpkg_note
        assert ws._ffpkg_check.isVisible() is False and ws._ffpkg_check.isEnabled() is False
        assert "ssd" in ws._out_disk_hint_lbl.text().lower() and "hdd" in ws._out_disk_hint_lbl.text().lower()

        # mode="none" with existing saves MUST NOT display "Installed (none)"
        ws._on_ps5_title_detected(
            InstalledTitleStatus(
                title_id="PPSA99199",
                data_slug="totk-ps5",
                storage_root="/data",
                title_root="/data/homebrew/PPSA99199",
                data_root="/data/totk-ps5",
                mode="none",
                has_saves=True,
            )
        )
        assert "installed (none)" not in ws._ps5_status_badge.text().lower()
        assert "not installed" in ws._ps5_status_badge.text().lower()

        # Opening Mods tab MUST auto-fetch GameBanana mods into rich 2-column Mod Cards
        assert ws.set_current_tab("mods") is True
        _pump_until(lambda: len(gb_queries) == 1 and len(ws._mods_browser.visible_cards()) == 2 and not ws.is_busy())
        assert gb_queries == [(7617, "", "default", True)]
        assert ws._mods_browser.visible_cards()[0].mod.name == "Ronza's Armor"

        # Category filter pill narrows cards cleanly
        ws._mods_browser.select_category("ui")
        app.processEvents()
        assert [c.mod.name for c in ws._mods_browser.visible_cards()] == ["Steam Controller Icons"]
        ws._mods_browser.select_category("all")
        app.processEvents()
        assert len(ws._mods_browser.visible_cards()) == 2

        # Your Mods sub-tab renders sleek stacked Installed on PS5 + Local Queue cards with Delete buttons
        ws._mods_browser.set_remote_mods([
            {"name": "maliketh_s_black_blade", "remote_path": "/data/totk-ps5/mods/maliketh_s_black_blade", "is_dir": True, "size": None},
            {"name": "serfrost_s_defogger_native", "remote_path": "/data/totk-ps5/mods/serfrost_s_defogger_native", "is_dir": True, "size": None},
        ])
        assert "Your Mods (2/0)" in ws._mods_browser._yours_tab_btn.text()
        assert len(ws._mods_browser.remote_mod_rows()) == 2

        # ModDetailDialog builds cleanly with file picker, gallery, description, and Install to PS5
        detail_mod = GameBananaMod(
            mod_id=101,
            name="Ronza's Armor",
            author="Orbiterrr",
            category="Riju Add-ons",
            likes=7,
            views=457,
            summary="Full armor description.",
            profile_url="https://gamebanana.com/mods/101",
            files=[
                {
                    "_idRow": 1,
                    "_sFile": "ronzaarmormod.zip",
                    "_nFilesize": 7_200_000,
                    "_sDownloadUrl": "https://files.gamebanana.com/mods/ronzaarmormod.zip",
                }
            ],
        )
        dlg = mb.ModDetailDialog(
            detail_mod,
            has_ps5=True,
            fetch_detail_fn=lambda m: detail_mod,
            fetch_img_fn=lambda u: None,
        )
        try:
            assert "Ronza's Armor" in dlg.windowTitle()
            assert dlg.file_combo.count() == 1
            assert "ronzaarmormod.zip" in dlg.file_combo.itemText(0)
            assert "Install to PS5" in dlg.install_btn.text()
        finally:
            dlg.shutdown()
            dlg.close()

        # Artwork tab MUST allow fetching an internet cover image URL
        assert ws.set_current_tab("artwork") is True
        assert hasattr(ws, "_fetch_cover_btn")
        ws._cover_path_edit.setText("https://assets.nintendo.com/image/upload/example_cover.png")
        ws._fetch_cover_btn.click()
        _pump_until(lambda: ws._cover_path_edit.text() == str(downloaded_png) and not ws.is_busy())
        assert fetched_urls == ["https://assets.nintendo.com/image/upload/example_cover.png"]
        assert ws._cover_path_edit.text() == str(downloaded_png)
        assert not ws._preview_card_lbl.pixmap().isNull()
        assert not ws._preview_icon_lbl.pixmap().isNull()
        assert not ws._preview_hero_lbl.pixmap().isNull()
    finally:
        ws.shutdown_workers()
        ws.close()


def test_conditional_framegen_and_hud_position_visibility_and_options(isolated_env: Path) -> None:
    """Option A: graphics/HUD selectors stay hidden and auto-populate from each port's contract defaults."""
    _app()
    from hub.engine_runner import BuildRequest, normalize_port_options
    from hub.game_workspace import GameWorkspaceWidget

    ws = GameWorkspaceWidget(offline_preview=True)
    ws.resize(1280, 820)
    ws.show()
    try:
        # No PlayStation button hint bar or L1/R1 shoulder pills in workspace
        assert not hasattr(ws, "_hint_bar")
        assert not hasattr(ws._tab_bar, "_l1_btn")
        assert not hasattr(ws._tab_bar, "_r1_btn")

        # All graphics/HUD selectors stay hidden while internal defaults follow each port contract
        expected = {
            "fefw": ("2560x1440", "60", "off", True, "top_right"),
            "xc3n2": ("2560x1440", "60", "off", True, "bottom_left"),
            "eow": ("2560x1440", "60", "off", True, "bottom_left"),
            "hwai": ("3840x2160", "60", "off", True, "top_left"),
            "orbitals": ("2560x1440", "30", "fsr3", False, "top_left"),
            "dkb": ("2560x1440", "60", "off", True, "top_center"),
            "totk": ("2560x1440", "60", "off", True, "top_right"),
            "bayo2": ("2560x1440", "60", "off", True, "top_right"),
            "bayo3": ("2560x1440", "60", "off", True, "top_right"),
        }
        for pid, (res, hz, fg, hud_on, hud_pos) in expected.items():
            ws.set_port(_catalog_port(pid))
            assert ws._res_combo.isHidden() is True, pid
            assert ws._fps_combo.isHidden() is True, pid
            assert ws._fg_combo.isHidden() is True, pid
            assert ws._fg_lbl.isHidden() is True, pid
            assert ws._hud_group.isHidden() is True, pid
            assert ws._contract_defaults_lbl.isHidden() is False, pid
            assert ws._res_combo.currentText() == res, pid
            assert ws._fps_combo.currentText() == hz, pid
            assert ws._fg_combo.currentText() == fg, pid
            assert ws._hud_check.isChecked() is hud_on, pid
            assert ws._hud_pos_combo.currentData() == hud_pos, pid
            assert res in ws._contract_defaults_lbl.text(), pid

        # Future port overrides via port_config.json take priority over catalog defaults
        eow = _catalog_port("eow")
        ws.set_port(
            eow,
            port_config={
                "default_res": "3840x2160",
                "default_fps_cap": 120,
                "supports_framegen": True,
                "default_framegen": "fsr3",
                "supports_fps_hud": True,
                "default_fps_hud": True,
                "supports_hud_position": True,
                "default_hud_pos": "top_left",
            },
        )
        assert ws._res_combo.isHidden() is True
        assert ws._fg_combo.isHidden() is True
        assert ws._hud_group.isHidden() is True
        assert ws._res_combo.currentText() == "3840x2160"
        assert ws._fps_combo.currentText() == "120"
        assert ws._fg_combo.currentText() == "fsr3"
        assert ws._hud_pos_combo.currentData() == "top_left"

        # 4K Native vs 4K FSR 3.1 (1440p -> 3840x2160) contract summary + Family A options propagation
        dkb = _catalog_port("dkb")
        ws.set_port(
            dkb,
            port_config={
                "default_res": "3840x2160",
                "default_render_res": "2560x1440",
                "default_upscaler": "fsr3",
                "default_fps_cap": 60,
                "supports_framegen": False,
                "default_framegen": "off",
            },
        )
        assert "4K FSR 3.1 (1440p → 3840x2160)" in ws._contract_defaults_lbl.text()
        dkb_opts = normalize_port_options(
            BuildRequest(port=dkb, use_contract_defaults=True),
            {
                "default_res": "3840x2160",
                "default_render_res": "2560x1440",
                "default_upscaler": "fsr3",
                "default_fps_cap": 60,
                "supports_framegen": False,
            },
        )
        assert dkb_opts["res"] == "3840x2160"
        assert dkb_opts["upscaler"] == "fsr3"
        assert dkb_opts["render_res"] == "2560x1440"
        assert dkb_opts["frame_gen"] == "off"

        bayo3 = _catalog_port("bayo3")
        ws.set_port(
            bayo3,
            port_config={
                "default_res": "3840x2160",
                "default_upscaler": "native",
                "default_fps_cap": 60,
                "supports_framegen": False,
            },
        )
        assert "4K Native (3840x2160)" in ws._contract_defaults_lbl.text()
        bayo3_opts = normalize_port_options(
            BuildRequest(port=bayo3, use_contract_defaults=True),
            {"default_res": "3840x2160", "default_upscaler": "native", "default_fps_cap": 60},
        )
        assert bayo3_opts["res"] == "3840x2160"
        assert bayo3_opts["upscaler"] == "native"
        assert "render_res" not in bayo3_opts

        # Arbitrary FSR Quality WxH internal render resolution (e.g. DKB 1707x960 -> 2560x1440)
        ws.set_port(
            dkb,
            port_config={
                "default_res": "2560x1440",
                "default_render_res": "1707x960",
                "default_upscaler": "fsr3",
                "default_fps_cap": 60,
                "supports_framegen": False,
                "default_framegen": "off",
            },
        )
        assert "1440p FSR 3.1 (1707x960 → 2560x1440)" in ws._contract_defaults_lbl.text()
        dkb_q_opts = normalize_port_options(
            BuildRequest(port=dkb, use_contract_defaults=True),
            {"default_res": "2560x1440", "default_render_res": "1707x960", "default_upscaler": "fsr3", "supports_framegen": False},
        )
        assert dkb_q_opts["render_res"] == "1707x960"
        assert dkb_q_opts["upscaler"] == "fsr3"

        # 1440p Native scenario (e.g. Orbitals / ports keeping validated 1440p default)
        orb = _catalog_port("orbitals")
        ws.set_port(
            orb,
            port_config={
                "default_res": "2560x1440",
                "default_upscaler": "native",
                "default_fps_cap": 30,
                "supports_framegen": True,
                "default_framegen": "fsr3",
            },
        )
        assert "1440p Native (2560x1440)" in ws._contract_defaults_lbl.text()
        assert "FrameGen: FSR3" in ws._contract_defaults_lbl.text()
        assert hasattr(ws, "_hw_workers_note_lbl")
        assert "workers" in ws._hw_workers_note_lbl.text().lower()
        assert "ram" in ws._hw_workers_note_lbl.text().lower()

        # normalize_port_options() safety:
        fefw = _catalog_port("fefw")
        # 1) fefw receives snake_case fps_hud_pos and forced frame_gen="off"
        fefw_opts = normalize_port_options(
            BuildRequest(port=fefw, res="2560x1440", hz=60, frame_gen="fsr3", fps_hud=True, fps_hud_pos="bottom-right")
        )
        assert fefw_opts["frame_gen"] == "off"
        assert fefw_opts["fps_hud"] is True
        assert fefw_opts["fps_hud_pos"] == "bottom_right"

        # 2) port_config can disable fps_hud/fps_hud_pos and normalize_port_options respects it
        eow_opts = normalize_port_options(
            BuildRequest(port=eow, frame_gen="fsr3", fps_hud=True, fps_hud_pos="top_left"),
            port_config={"supports_fps_hud": False, "supports_hud_position": False},
        )
        assert eow_opts["frame_gen"] == "off"
        assert "fps_hud" not in eow_opts
        assert "fps_hud_pos" not in eow_opts

        # 3) orbitals (Family B) with use_contract_defaults=True gets 1440p + 30Hz + FSR3 automatically
        orb = _catalog_port("orbitals")
        orb_opts = normalize_port_options(BuildRequest(port=orb, use_contract_defaults=True, include_shaders=True))
        assert orb_opts["resolution"] == "1440"
        assert orb_opts["ue_fps"] == 30
        assert orb_opts["framegen"] is True
        assert orb_opts["build_shaders"] is True
        assert "fps_hud" not in orb_opts
        assert "fps_hud_pos" not in orb_opts
        assert "frame_gen" not in orb_opts

        # 4) hwai with use_contract_defaults=True gets 4K FSR (3840x2160) + 60Hz + FG off + top_left HUD
        hwai = _catalog_port("hwai")
        hwai_opts = normalize_port_options(BuildRequest(port=hwai, use_contract_defaults=True))
        assert hwai_opts["res"] == "3840x2160"
        assert hwai_opts["hz"] == 60
        assert hwai_opts["frame_gen"] == "off"
        assert hwai_opts["fps_hud"] is True
        assert hwai_opts["fps_hud_pos"] == "top_left"
    finally:
        ws.shutdown_workers()
        ws.close()


def test_button_by_button_ui_regression_all_home_and_workspace_controls(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validate every interactive button in Home and GameWorkspaceWidget does not crash or misbehave."""
    app = _app()
    import hub.gui as gui
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    # Suppress modal popups / file pickers / external browsers during automated clicks
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: "")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: ("", ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.No)

    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        win.resize(1360, 840)
        win.show()
        app.processEvents()

        # Home: view toggle Carousel <-> Grid
        assert win._view_mode == "carousel"
        win._view_btn.click()
        app.processEvents()
        assert win._view_mode == "grid"
        win._view_btn.click()
        app.processEvents()
        assert win._view_mode == "carousel"

        # Home: search filter & reset
        win._search.setText("PPSA99199")
        app.processEvents()
        assert len(win._filtered_ports) == 1 and win._filtered_ports[0].id == "totk"
        win._search.clear()
        app.processEvents()
        assert len(win._filtered_ports) >= 5

        # Enter TOTK workspace (has Mods + FrameGen)
        totk = next(p for p in win._filtered_ports if p.id == "totk")
        win.open_port_workspace(totk)
        app.processEvents()
        ws = win._workspace
        assert win._root_stack.currentIndex() == 1

        # Build & Deploy tab buttons: poka-yoke + safe clicks when empty
        assert ws._deploy_btn.isEnabled() is False
        assert ws._fast_update_btn.isEnabled() is False
        assert ws._report_fail_btn.isVisible() is False

        # Toggle build log visibility button
        initial_log_vis = ws._build_log.isVisible()
        ws._log_toggle_btn.click()
        app.processEvents()
        assert ws._build_log.isVisible() is (not initial_log_vis)
        ws._log_toggle_btn.click()
        app.processEvents()
        assert ws._build_log.isVisible() is initial_log_vis

        # Browse buttons (cancelled picker leaves paths unchanged, no crash)
        for btn_name in ("_browse_dump_btn", "_browse_nup_btn", "_browse_out_btn"):
            btn = getattr(ws, btn_name, None)
            if btn is not None and btn.isEnabled():
                btn.click()
                app.processEvents()

        # Pack .ffpkg checkbox is removed/hidden & disabled (loose files only)
        assert ws._ffpkg_check.isVisible() is False
        assert ws._ffpkg_check.isEnabled() is False
        assert ws._ffpkg_check.isChecked() is False

        # Cycle every visible tab in workspace without error
        for tab_key in list(ws._tab_bar.visible_tab_keys()):
            ws._tab_bar.set_current_tab(tab_key)
            app.processEvents()
            assert ws.current_tab_key() == tab_key

        # Artwork tab: reset & sliders do not crash
        ws.set_current_tab("artwork")
        app.processEvents()
        ws._zoom_slider.setValue(120)
        ws._offset_x_slider.setValue(10)
        ws._offset_y_slider.setValue(-10)
        app.processEvents()
        ws._reset_artwork_btn.click()
        app.processEvents()

        # Back Home button returns cleanly
        ws._back_btn.click()
        app.processEvents()
        assert win._root_stack.currentIndex() == 0
    finally:
        win._workspace.shutdown_workers()
        win.close()


def test_mods_browser_background_fetch_never_blocks_build_or_return_home(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for issue #14: read-only Mods thumbnail/search threads must NEVER block Build PS5 or ← Home."""
    app = _app()
    import hub.game_workspace as gw
    import hub.gui as gui
    from PyQt6.QtCore import QObject, pyqtSignal

    win = gui.PS5RecompHubWindow(offline_preview=True)
    try:
        win.resize(1360, 840)
        win.show()
        app.processEvents()

        totk = next(p for p in win._filtered_ports if p.id == "totk")
        win.open_port_workspace(totk)
        app.processEvents()
        ws = win._workspace

        # Simulate a slow GameBanana search / thumbnail download still running in ModsBrowserWidget
        monkeypatch.setattr(ws._mods_browser, "is_busy", lambda: True)
        assert ws.is_busy() is True
        assert ws.is_write_busy() is False

        # Clicking Build PS5 must start the build (NOT silently return!)
        started_reqs = []

        class _FakeBuildWorker(QObject):
            stage_changed = pyqtSignal(int, str)
            progress = pyqtSignal(int, str)
            log_line = pyqtSignal(str)
            finished_ok = pyqtSignal(dict)
            failed = pyqtSignal(str)
            cancelled = pyqtSignal(str)
            finished = pyqtSignal()

            def __init__(self, req, parent=None):
                super().__init__(parent)
                started_reqs.append(req)

            def start(self):
                pass

            def isRunning(self):
                return False

        dump_dir = tmp_path / "totk_dump"
        dump_dir.mkdir()
        ws._dump_edit.setText(str(dump_dir))
        ws._out_edit.setText(str(tmp_path / "out"))
        monkeypatch.setattr(gw, "EngineBuildWorker", _FakeBuildWorker)

        ws._build_btn.click()
        app.processEvents()
        assert len(started_reqs) == 1

        # Clicking ← Home must return immediately with NO yellow busy banner
        ws._back_btn.click()
        app.processEvents()
        assert win._root_stack.currentIndex() == 0
        assert ws._busy_banner.isVisible() is False
    finally:
        win._workspace.shutdown_workers()
        win.close()


def test_offline_build_and_unconfigured_ps5_ftp_actions_never_hang_or_lock_workspace(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offline Build PS5 works without PS5 IP; PS5 FTP buttons with empty host never spawn hanging workers."""
    app = _app()
    import hub.game_workspace as gw
    from PyQt6.QtCore import QObject, pyqtSignal

    ws = gw.GameWorkspaceWidget(offline_preview=True)
    ws.resize(1280, 820)
    ws.show()
    try:
        totk = _catalog_port("totk")
        ws.set_ps5_config(PS5ConnectionConfig(host="", port=2121, storage_root="/data"))
        ws.set_port(totk)
        app.processEvents()

        # Unconfigured PS5 FTP actions must fail fast without spawning any worker
        ws._pull_ps5_logs()
        ws._refresh_save_profiles()
        ws._export_saves(as_zip=True)
        ws._import_saves()
        ws._delete_remote_mod_by_name("SomeMod")
        app.processEvents()
        assert ws.is_write_busy() is False
        assert "PS5 Setup" in ws._logs_status_lbl.text()

        # Offline Build PS5 works with empty PS5 host
        started_reqs = []

        class _FakeOfflineBuild(QObject):
            stage_changed = pyqtSignal(int, str)
            progress = pyqtSignal(int, str)
            log_line = pyqtSignal(str)
            finished_ok = pyqtSignal(dict)
            failed = pyqtSignal(str)
            cancelled = pyqtSignal(str)
            finished = pyqtSignal()

            def __init__(self, req, parent=None):
                super().__init__(parent)
                started_reqs.append(req)

            def start(self):
                pass

            def isRunning(self):
                return False

        dump_dir = tmp_path / "totk_dump"
        dump_dir.mkdir()
        ws._dump_edit.setText(str(dump_dir))
        ws._out_edit.setText(str(tmp_path / "out"))
        monkeypatch.setattr(gw, "EngineBuildWorker", _FakeOfflineBuild)

        ws._build_btn.click()
        app.processEvents()
        assert len(started_reqs) == 1
        assert started_reqs[0].ps5_config.host == ""

        # If a real write worker IS active, the yellow banner names it and Cancel unblocks immediately
        class _FakeStuckWrite(QThread):
            def isRunning(self) -> bool:
                return True

            def requestInterruption(self) -> None:
                pass

        stuck = _FakeStuckWrite(ws)
        ws._track_worker(stuck, write=True, label="Import PS5 Saves")
        assert ws.is_write_busy() is True
        ws._build_btn.click()
        app.processEvents()
        assert ws._busy_banner_box.isVisible() is True
        assert "Import PS5 Saves" in ws._busy_banner.text()

        ws._busy_cancel_btn.click()
        app.processEvents()
        assert ws.is_write_busy() is False
        assert ws._busy_banner_box.isVisible() is False
        ws._workers.clear()
    finally:
        ws.shutdown_workers()
        ws.close()
