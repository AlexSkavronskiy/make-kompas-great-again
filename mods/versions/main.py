"""Мод «GitCAD»: папка с деталями как git-репозиторий (изменения, история, различия, фиксация, возврат)."""

from pathlib import Path


def run(ctx):
    from mkga_versions.ui import run_app

    run_app(ctx)


class _Tab:
    """Вкладка хаба: окно мода внутри рамки. Состояние не сохраняется (проект помнит настройка мода)."""

    def __init__(self, win):
        self.win = win

    @property
    def widget(self):
        return self.win.page

    def state(self):
        return {}

    def restore(self, state):
        pass

    def close(self):
        if self.win._busy:
            return False
        self.win.close()
        return True


def build_tab(ctx, parent):
    from mkga_versions.ui import VersionsWindow

    last = ctx.settings.get("folder")
    folder = Path(last) if last and Path(last).is_dir() else None
    return _Tab(VersionsWindow(ctx, folder, parent=parent))
