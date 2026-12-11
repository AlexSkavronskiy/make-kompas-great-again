"""Мод «Ведомость и раскрой»: покупные, стандартные изделия, профиль и раскрой хлыстов."""


def run(ctx):
    from mkga_bom.ui import run_app

    run_app(ctx)


def build_tab(ctx, parent):
    """Тот же мод вкладкой хаба: окно строится внутри рамки вкладки, mainloop не нужен."""
    from mkga_bom.ui import BomWindow

    return BomWindow(ctx, parent=parent)
