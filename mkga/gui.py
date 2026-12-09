"""Окно хаба (запуск `python -m mkga gui`). Само окно: mkga/ui/hub.py или mkga/ui/browser.py.

По умолчанию остаётся прежний хаб. Новый хаб с вкладками включается переменной окружения
`MKGA_HUB_TABS=1` или флагом `gui --tabs` (флаг добавляется в `mkga/__main__.py` отдельно).
"""

from __future__ import annotations

import os
from pathlib import Path

from .ui.hub import run_hub


def launch(registry: str, mods_dir: Path, tabs: bool = False) -> None:
    if tabs or os.environ.get("MKGA_HUB_TABS") == "1":
        from .ui.browser import run_browser
        run_browser(registry, mods_dir)
        return
    run_hub(registry, mods_dir)