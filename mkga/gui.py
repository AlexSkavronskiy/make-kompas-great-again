"""Окно хаба (запуск `python -m mkga gui`). Само окно: mkga/ui/hub.py или mkga/ui/browser.py.

По умолчанию хаб открывается как браузер с вкладками (`mkga/ui/browser.py`, T10). Прежний хаб
с боковым меню (`mkga/ui/hub.py`) включается флагом `gui --classic` или `MKGA_HUB_CLASSIC=1`.
`gui --tabs` и `MKGA_HUB_TABS=1` оставлены как no-op для совместимости.
"""

from __future__ import annotations

import os
from pathlib import Path

from .ui.hub import run_hub


def launch(registry: str, mods_dir: Path, tabs: bool = False, classic: bool = False) -> None:
    if classic or os.environ.get("MKGA_HUB_CLASSIC") == "1":
        run_hub(registry, mods_dir)
        return
    from .ui.browser import run_browser
    run_browser(registry, mods_dir)