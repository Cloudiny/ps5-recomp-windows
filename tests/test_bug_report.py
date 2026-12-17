# ps5-recomp-windows — TDD tests for sanitized PS5 bug report bundler & GitHub Issue URL builder.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for hub.bug_report and hub.http_ssl_context."""

from __future__ import annotations

import ssl
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_http_ssl_context_loads_bundled_cacert_with_strict_verification() -> None:
    import hub

    ca_path = hub.HUB_ROOT / "hub" / "data" / "cacert.pem"
    assert ca_path.is_file(), "Bundled Mozilla CA bundle hub/data/cacert.pem is missing"
    assert ca_path.stat().st_size > 50_000

    ctx = hub.http_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    stats = ctx.cert_store_stats()
    assert stats["x509_ca"] >= 50


def test_sanitize_text_redacts_lan_ips_and_usernames() -> None:
    from hub.bug_report import sanitize_text

    raw = (
        "Connected to 192.168.1.50:2121 and 10.0.0.195 and 172.16.4.8\n"
        "Linux path: /home/saul/Projects/totk\n"
        "macOS path: /Users/alice/Desktop/log.txt\n"
        r"Windows path: C:\Users\agy\AppData\Local\PS5RecompHub"
        "\nPublic DNS 8.8.8.8 stays intact."
    )
    cleaned = sanitize_text(raw)
    assert "192.168.1.50" not in cleaned
    assert "10.0.0.195" not in cleaned
    assert "172.16.4.8" not in cleaned
    assert "<LAN_IP>" in cleaned
    assert "/home/<USER>/Projects/totk" in cleaned
    assert "/Users/<USER>/Desktop/log.txt" in cleaned
    assert r"C:\Users\<USER>\AppData" in cleaned
    assert "8.8.8.8" in cleaned


def test_build_github_issue_url_and_create_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    import hub.bug_report as br
    from hub.catalog import PortEntry
    from hub.ps5_ftp import PS5ConnectionConfig, RemoteLogFile

    port = PortEntry.from_dict(
        {
            "id": "fefw",
            "title_id": "PPSA99206",
            "name": "Fire Emblem: Fortune's Weave",
            "series": "Tactical RPG",
            "repo": "Cloudiny/fefw-ps5-recomp",
            "status": "playable",
        }
    )

    shot = tmp_path / "crash_screen.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")

    def fake_pull_logs(cfg, title_id, data_slug, port_id, dest_dir, **kwargs):
        dest_dir.mkdir(parents=True, exist_ok=True)
        crash = dest_dir / "ps5_crash.log"
        crash.write_text("FATAL crash at 192.168.1.99 /home/saul/build\n", encoding="utf-8")
        return [
            RemoteLogFile(
                remote_path="/data/fefw-ps5/logs/ps5_crash.log",
                name="ps5_crash.log",
                size=44,
                local_path=crash,
                content=crash.read_text(encoding="utf-8"),
            )
        ]

    monkeypatch.setattr(br, "pull_ps5_logs", fake_pull_logs)

    res = br.create_bug_report_bundle(
        port,
        PS5ConnectionConfig(host="192.168.1.99", port=2121, storage_root="/data"),
        data_slug="fefw-ps5",
        issue_title="Black screen in Chapter 1",
        description="Happens at 1440p loose files.",
        screenshots=[shot],
        out_dir=tmp_path / "reports",
    )

    assert res.zip_path.is_file()
    assert res.ps5_connected is True
    assert res.collected_logs == ["ps5_crash.log"]
    assert res.attached_images == ["crash_screen.png"]
    assert res.issue_url.startswith("https://github.com/Cloudiny/fefw-ps5-recomp/issues/new?")
    assert "Black+screen+in+Chapter+1" in res.issue_url or "Black%20screen%20in%20Chapter%201" in res.issue_url
    assert "192.168.1.99" not in res.issue_body
    assert "/home/saul" not in res.issue_body
    assert "<LAN_IP>" in res.issue_body

    with zipfile.ZipFile(res.zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "report.md" in names
        assert "logs/ps5_crash.log" in names
        assert "screenshots/crash_screen.png" in names
        sanitized_log = zf.read("logs/ps5_crash.log").decode("utf-8")
        assert "192.168.1.99" not in sanitized_log
        assert "<LAN_IP>" in sanitized_log
        assert "<USER>" in sanitized_log


def test_bug_report_includes_sanitized_hub_build_log_and_failure_button_visibility(tmp_path):
    import zipfile
    from PyQt6.QtWidgets import QApplication
    from hub.bug_report import create_bug_report_bundle
    from hub.catalog import PortEntry
    from hub.ps5_ftp import PS5ConnectionConfig
    from hub.game_workspace import GameWorkspaceWidget

    port = PortEntry(
        id="eow", title_id="PPSA99203", name="Echoes of Wisdom",
        series="Zelda", repo="Cloudiny/eow-ps5-recomp", status="playable",
        resolution="1440p", fps="60", accent="#38bdf8", accent2="#f5c542",
    )
    res = create_bug_report_bundle(
        port,
        PS5ConnectionConfig(host="", port=2121, storage_root="/data"),
        data_slug="eow-ps5",
        build_log="[1/7] Host 10.0.0.195\nFileNotFoundError: /home/alice/missing.h\n[ERROR] build failed",
        out_dir=tmp_path,
    )
    assert "hub_build.log" in res.collected_logs
    assert "hub_build.log" in res.issue_body
    assert "10.0.0.195" not in res.issue_body
    assert "alice" not in res.issue_body
    with zipfile.ZipFile(res.zip_path) as zf:
        raw = zf.read("logs/hub_build.log").decode("utf-8")
        assert "10.0.0.195" not in raw
        assert "[ERROR] build failed" in raw

    _app = QApplication.instance() or QApplication([])
    ws = GameWorkspaceWidget()
    ws.set_port(port)
    assert ws._report_fail_btn.isHidden() is True
    ws._on_build_failed("RuntimeError: missing header")
    assert ws._report_fail_btn.isHidden() is False
    assert "PPSA99203" in ws._issue_title_edit.text()
    ws._on_build_ok({"title_dir": str(tmp_path)})
    assert ws._report_fail_btn.isHidden() is True
    ws.close()
