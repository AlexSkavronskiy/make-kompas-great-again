"""Мод «ИИ-агент»: отдельное окно чата с моделью и инструментами MKGA."""


def run(ctx):
    from mkga_agent.ui import run_app

    run_app(ctx)
