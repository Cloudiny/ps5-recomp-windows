# ps5-recomp-windows — Module entry point (`python -m hub`).
# SPDX-License-Identifier: GPL-3.0-or-later
"""Launch Cloudiny PS5RecompHub GUI."""

from __future__ import annotations

import sys

from hub.gui import launch_hub

if __name__ == "__main__":
    raise SystemExit(launch_hub(sys.argv))
