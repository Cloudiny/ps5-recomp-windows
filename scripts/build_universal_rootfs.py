#!/usr/bin/env python3
# ps5-recomp-windows — Retarget verified Ubuntu 24.04 WSL2 base rootfs into PS5RecompHub-v2.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert a verified Cloudiny PS5 WSL2 rootfs tar into the universal PS5RecompHub-v2 rootfs."""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import tarfile
from pathlib import Path

from hub import MARKER, MARKER_PATH, WSL_USER

WSL_CONF = (
    "[boot]\n"
    "systemd=false\n"
    "[automount]\n"
    "enabled=true\n"
    'options="metadata"\n'
    "[user]\n"
    f"default={WSL_USER}\n"
)


def _rewrite_user_db(raw: bytes, old_user: str, new_user: str) -> bytes:
    lines = []
    for line in raw.decode("utf-8", errors="surrogateescape").splitlines():
        if line.startswith(f"{old_user}:"):
            line = new_user + line[len(old_user) :]
            line = line.replace(f":/home/{old_user}:", f":/home/{new_user}:")
        else:
            # Also update group membership tail if present
            parts = line.split(":")
            if len(parts) == 4 and old_user in parts[3].split(","):
                parts[3] = ",".join(new_user if u == old_user else u for u in parts[3].split(","))
                line = ":".join(parts)
        lines.append(line)
    return ("\n".join(lines) + "\n").encode("utf-8", errors="surrogateescape")


def _detect_old_user(tf: tarfile.TarFile) -> str:
    for cand in ("etc/wsl.conf", "./etc/wsl.conf"):
        try:
            m = tf.getmember(cand)
            txt = tf.extractfile(m).read().decode("utf-8", errors="replace")
            match = re.search(r"^\s*default\s*=\s*([a-zA-Z0-9_-]+)", txt, re.MULTILINE)
            if match:
                return match.group(1)
        except KeyError:
            continue
    return "dkb"


def retarget_rootfs(src_tar: Path, dst_tar: Path) -> tuple[Path, Path, str]:
    dst_tar.parent.mkdir(parents=True, exist_ok=True)
    tmp_tar = dst_tar.with_suffix(".tar.tmp")
    marker_rel = MARKER_PATH.lstrip("/")
    wrote_marker = False
    wrote_wsl_conf = False

    with tarfile.open(src_tar, "r") as src:
        old_user = _detect_old_user(src)
        with tarfile.open(tmp_tar, "w") as dst:
            for member in src.getmembers():
                norm = member.name.lstrip("./")
                # Drop any previous port-specific builder-image marker
                if re.fullmatch(r"etc/[a-z0-9_-]+-builder-image", norm) or norm == marker_rel:
                    continue

                if norm == "etc/wsl.conf":
                    data = WSL_CONF.encode("utf-8")
                    info = tarfile.TarInfo(name="etc/wsl.conf")
                    info.size = len(data)
                    info.mode = 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = "root"
                    info.gname = "root"
                    dst.addfile(info, io.BytesIO(data))
                    wrote_wsl_conf = True
                    continue

                if norm in ("etc/passwd", "etc/shadow", "etc/group", "etc/gshadow") and member.isfile():
                    orig = src.extractfile(member).read()
                    rewritten = _rewrite_user_db(orig, old_user, WSL_USER)
                    info = tarfile.TarInfo(name=member.name)
                    info.size = len(rewritten)
                    info.mode = member.mode
                    info.uid = member.uid
                    info.gid = member.gid
                    info.uname = member.uname
                    info.gname = member.gname
                    info.mtime = member.mtime
                    dst.addfile(info, io.BytesIO(rewritten))
                    continue

                # Rename /home/<old_user> -> /home/ps5builder
                prefix = f"home/{old_user}"
                if norm == prefix or norm.startswith(prefix + "/"):
                    suffix = norm[len(prefix) :]
                    member.name = f"home/{WSL_USER}{suffix}"
                    if member.uname == old_user:
                        member.uname = WSL_USER
                    if member.gname == old_user:
                        member.gname = WSL_USER
                else:
                    if member.uname == old_user:
                        member.uname = WSL_USER
                    if member.gname == old_user:
                        member.gname = WSL_USER

                if member.isfile():
                    dst.addfile(member, src.extractfile(member))
                else:
                    dst.addfile(member)

            if not wrote_wsl_conf:
                data = WSL_CONF.encode("utf-8")
                info = tarfile.TarInfo(name="etc/wsl.conf")
                info.size = len(data)
                info.mode = 0o644
                dst.addfile(info, io.BytesIO(data))

            # Write universal PS5RecompHub-v2 marker
            mdata = (MARKER + "\n").encode("ascii")
            minfo = tarfile.TarInfo(name=marker_rel)
            minfo.size = len(mdata)
            minfo.mode = 0o644
            minfo.uid = 0
            minfo.gid = 0
            minfo.uname = "root"
            minfo.gname = "root"
            dst.addfile(minfo, io.BytesIO(mdata))
            wrote_marker = True

    assert wrote_marker
    tmp_tar.replace(dst_tar)
    with dst_tar.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    sha_path = dst_tar.with_suffix(".tar.sha256")
    sha_path.write_text(f"{digest}  {dst_tar.name}\n", encoding="ascii")
    return dst_tar, sha_path, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True, help="Source verified Ubuntu 24.04 WSL2 rootfs .tar")
    parser.add_argument("--out", type=Path, required=True, help="Destination universal wsl-rootfs.tar")
    args = parser.parse_args()
    out_tar, sha_path, digest = retarget_rootfs(args.src, args.out)
    print(f"[ok] Universal rootfs: {out_tar} ({out_tar.stat().st_size / (1024**2):.1f} MiB)")
    print(f"[ok] SHA-256: {digest} ({sha_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
