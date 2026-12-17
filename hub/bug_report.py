# ps5-recomp-windows — Sanitized PS5 diagnostic log bundler & pre-filled GitHub Issue builder.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pull PS5 runtime logs read-only, redact private LAN IPs/usernames, bundle .zip, and build GitHub Issue URL."""

from __future__ import annotations

import os
import platform
import re
import tempfile
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from hub import GITHUB_REPO, __version__, data_home
from hub.catalog import PortEntry
from hub.ps5_ftp import PS5ConnectionConfig, RemoteLogFile, pull_ps5_logs

MAX_GITHUB_BODY_CHARS = 5500

_LAN_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b"
)
_UNIX_HOME_RE = re.compile(r"(/(?:home|Users)/)[^/\s\"']+")
_WIN_HOME_RE = re.compile(r"([A-Za-z]:\\Users\\|/mnt/[a-zA-Z]/Users/)[^\\/\s\"']+")


@dataclass
class BugReportResult:
    """Output of a diagnostic log extraction & GitHub Issue generation run."""

    zip_path: Path
    issue_url: str
    issue_title: str
    issue_body: str
    collected_logs: list[str] = field(default_factory=list)
    attached_images: list[str] = field(default_factory=list)
    ps5_connected: bool = False


def sanitize_text(text: str) -> str:
    """Redact private LAN IPv4 addresses and OS usernames from diagnostic text."""
    out = _LAN_IP_RE.sub("<LAN_IP>", str(text or ""))
    out = _UNIX_HOME_RE.sub(r"\1<USER>", out)
    out = _WIN_HOME_RE.sub(r"\1<USER>", out)
    return out


def _extract_log_excerpt(logs: list[RemoteLogFile]) -> str:
    sections: list[str] = []

    for lf in logs:
        if lf.name.lower().endswith("crash.log") and not lf.skipped_oversized:
            txt = sanitize_text((lf.content or lf.preview).strip())
            if txt:
                sections.append(f"### Crash Log (`{lf.name}`)\n```text\n{txt[:1400]}\n```")
                break

    for lf in logs:
        if lf.skipped_oversized:
            continue
        low = lf.name.lower()
        if low.endswith("crash.log"):
            continue
        raw_txt = (lf.content or lf.preview).strip()
        if not raw_txt:
            continue
        lines = sanitize_text(raw_txt).splitlines()
        err_lines = [
            ln
            for ln in lines
            if any(tok in ln for tok in ("FATAL", "ERROR", " W ", " E ", "crash", "SIG", "missing", "failed"))
        ][-12:]
        tail_lines = lines[-16:]
        merged: list[str] = []
        seen: set[str] = set()
        for ln in err_lines + tail_lines:
            if ln not in seen:
                seen.add(ln)
                merged.append(ln)
        snippet = "\n".join(merged[-24:])
        if snippet:
            sections.append(f"### Log Excerpt (`{lf.name}`)\n```text\n{snippet[:1800]}\n```")
            break

    return "\n\n".join(sections)


def build_github_issue_url(
    repo: str | None,
    title: str,
    body: str,
    *,
    labels: tuple[str, ...] = ("bug",),
) -> str:
    """Build a pre-filled GitHub New Issue URL (no token/login required in-app)."""
    target_repo = (repo or "").strip() or GITHUB_REPO
    clipped = body
    if len(clipped) > MAX_GITHUB_BODY_CHARS:
        clipped = clipped[: MAX_GITHUB_BODY_CHARS - 80] + "\n\n_(truncated — see attached diagnostic .zip)_"
    params: list[tuple[str, str]] = [
        ("title", title.strip() or "PS5 Bug Report"),
        ("body", clipped),
    ]
    if labels:
        params.append(("labels", ",".join(labels)))
    return f"https://github.com/{target_repo}/issues/new?{urllib.parse.urlencode(params)}"


def create_bug_report_bundle(
    port: PortEntry,
    ps5_cfg: PS5ConnectionConfig,
    *,
    data_slug: str,
    issue_title: str = "",
    description: str = "",
    build_log: str = "",
    screenshots: list[Path] | None = None,
    out_dir: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
    ftp_factory: Any = None,
) -> BugReportResult:
    """Pull sanitized PS5 logs (100% read-only, saves excluded), bundle diagnostic .zip, and build GitHub Issue URL."""
    dest_root = Path(out_dir) if out_dir is not None else (data_home() / "bug_reports" / port.id)
    dest_root.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    zip_path = dest_root / f"{port.id}-ps5-bug-report-{ts}.zip"

    pulled_logs: list[RemoteLogFile] = []
    ps5_connected = False
    ps5_note = "PS5 FTP not configured (offline report)."
    with tempfile.TemporaryDirectory(prefix="hub_bugrep_") as tmp_dir:
        tmp_logs = Path(tmp_dir) / "logs"
        if ps5_cfg.host:
            if progress_cb:
                progress_cb(f"Pulling PS5 logs from {ps5_cfg.host} (read-only)...")
            try:
                pulled_logs = pull_ps5_logs(
                    ps5_cfg,
                    port.title_id,
                    data_slug,
                    port.id,
                    tmp_logs,
                    progress_cb=progress_cb,
                    ftp_factory=ftp_factory,
                )
                ps5_connected = True
                ps5_note = f"Pulled {len(pulled_logs)} log file(s) from PS5 ({ps5_cfg.storage_root})."
            except Exception as exc:
                ps5_note = f"PS5 FTP log pull skipped ({sanitize_text(str(exc))})."

        clean_title = sanitize_text(issue_title.strip()) or f"[{port.title_id}] Issue in {port.name}"
        clean_desc = sanitize_text(description.strip()) or "_No description provided._"
        clean_build_log = sanitize_text(build_log.strip()) if build_log and build_log.strip() else ""
        excerpt = _extract_log_excerpt(pulled_logs)

        body_parts = [
            f"## {port.name} (`{port.title_id}`)",
            "",
            f"- **Hub Version:** `PS5RecompHub v{__version__}`",
            f"- **Host OS:** `{platform.system()} {platform.release()}`",
            f"- **PS5 Storage Target:** `{ps5_cfg.storage_root}`",
            f"- **Diagnostic Archive:** `{zip_path.name}` *(drag & drop this `.zip` into the GitHub Issue box)*",
            f"- **Log Collection:** {ps5_note}"
            + (" + Hub build/FTP log." if clean_build_log else ""),
            "",
            "### Description / Steps to Reproduce",
            clean_desc,
        ]
        if clean_build_log:
            tail_lines = clean_build_log.splitlines()[-35:]
            tail_txt = "\n".join(tail_lines)[-2200:]
            body_parts.extend(
                [
                    "",
                    "### Hub Build / FTP Log Excerpt (`hub_build.log`)",
                    "```text",
                    tail_txt,
                    "```",
                ]
            )
        if excerpt:
            body_parts.extend(["", excerpt])

        issue_body = "\n".join(body_parts).strip() + "\n"
        issue_url = build_github_issue_url(port.repo, clean_title, issue_body)

        collected_names: list[str] = []
        attached_names: list[str] = []
        tmp_zip = zip_path.with_suffix(".zip.tmp")
        try:
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("report.md", issue_body.encode("utf-8"))
                used_log_names: set[str] = set()
                if clean_build_log:
                    zf.writestr("logs/hub_build.log", (clean_build_log + "\n").encode("utf-8"))
                    used_log_names.add("hub_build.log")
                    collected_names.append("hub_build.log")
                for lf in pulled_logs:
                    base_name = lf.name or "ps5.log"
                    name = base_name
                    counter = 2
                    while name in used_log_names:
                        stem = Path(base_name).stem
                        suf = Path(base_name).suffix
                        name = f"{stem}_{counter}{suf}"
                        counter += 1
                    used_log_names.add(name)
                    if lf.skipped_oversized:
                        zf.writestr(f"logs/{name}.note.txt", sanitize_text(lf.warning).encode("utf-8"))
                    else:
                        text_content = sanitize_text(lf.content or lf.preview)
                        zf.writestr(f"logs/{name}", text_content.encode("utf-8"))
                    collected_names.append(name)

                for idx, shot in enumerate(screenshots or []):
                    sp = Path(shot)
                    if not sp.is_file():
                        continue
                    arc_name = sp.name
                    if arc_name in attached_names:
                        arc_name = f"{sp.stem}_{idx + 1}{sp.suffix}"
                    zf.write(sp, f"screenshots/{arc_name}")
                    attached_names.append(arc_name)
            os.replace(tmp_zip, zip_path)
        finally:
            tmp_zip.unlink(missing_ok=True)

    return BugReportResult(
        zip_path=zip_path,
        issue_url=issue_url,
        issue_title=clean_title,
        issue_body=issue_body,
        collected_logs=collected_names,
        attached_images=attached_names,
        ps5_connected=ps5_connected,
    )
