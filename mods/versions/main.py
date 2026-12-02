"""Мод «Версии проекта»: папка с деталями как git-репозиторий (изменения, история, различия, фиксация, возврат)."""


def run(ctx):
    from mkga_versions.ui import run_app

    run_app(ctx)
