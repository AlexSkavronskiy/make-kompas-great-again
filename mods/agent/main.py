"""Мод «ИИ-агент»: отдельное окно чата с моделью и инструментами MKGA."""


def run(ctx):
    from mkga_agent.ui import run_app

    run_app(ctx)


def build_tab(ctx, parent):
    from mkga.ui.theme import palette_by_name
    from mkga_agent.ui import AgentWindow

    settings = getattr(ctx, "settings", None) or {}
    palette = palette_by_name(settings.get("theme", "system"))
    return AgentWindow(ctx, palette=palette, parent=parent)
