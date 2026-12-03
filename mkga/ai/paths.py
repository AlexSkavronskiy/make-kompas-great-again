r"""Папка данных чата: %APPDATA%\MKGA\data\chat (MKGA_HOME\data\chat, если задан MKGA_HOME)."""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("MKGA_HOME")
    if override:
        return Path(override) / "data" / "chat"
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA" / "data" / "chat"
