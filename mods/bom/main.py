"""Мод «Ведомость и раскрой»: покупные, стандартные изделия, профиль и раскрой хлыстов."""


def run(ctx):
    from mkga_bom.ui import run_app

    run_app(ctx)


def build_tab(ctx, parent):
    """Вкладка хаба: окно мода внутри рамки (контракт mkga/tab_api.py)."""
    from mkga_bom.ui import build_tab as _build_tab

    return _build_tab(ctx, parent)
