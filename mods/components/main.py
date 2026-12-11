"""Мод «Каталог комплектующих»: каталог стандартных крепёжных деталей, создание детали с нужным именем."""

from pathlib import Path


def run(ctx):
    from mkga.manifest import load_manifest
    from mkga_components.catalog import load_catalog
    from mkga_components.ui import run_app

    mod_dir = Path(ctx.mod_dir)
    builtin = mod_dir / "data"
    user_dir = Path(ctx.data_dir) / "standards"          # свои детали пользователя (остаются локально)
    names_file = Path(ctx.data_dir) / "names.json"       # свои имена стандартов (меняются в окне, остаются локально)
    catalog = load_catalog(builtin, user_dir, names_file)
    run_app(ctx, catalog, version=load_manifest(mod_dir).version, user_dir=user_dir, builtin_dir=builtin,
            names_file=names_file)


class _Tab:
    """Вкладка хаба: окно мода внутри рамки; состояние (стандарт и типоразмер) восстанавливается."""

    def __init__(self, win):
        self.win = win

    @property
    def widget(self):
        return self.win.page

    def state(self):
        if self.win.std is None:
            return {}
        return {"standard": self.win.std.id, "size": self.win.size_var.get()}

    def restore(self, state):
        if not isinstance(state, dict):
            return
        std_id = state.get("standard")
        if std_id in self.win.catalog.standards:
            self.win._select_standard(std_id)
        size = state.get("size")
        if isinstance(size, str) and size:
            self.win.size_var.set(size)
            self.win._on_size_changed()

    def close(self):
        if self.win._busy:
            return False
        self.win.close()
        return True


def build_tab(ctx, parent):
    from mkga.manifest import load_manifest
    from mkga_components.catalog import load_catalog
    from mkga_components.ui import ComponentsWindow

    mod_dir = Path(ctx.mod_dir)
    builtin = mod_dir / "data"
    user_dir = Path(ctx.data_dir) / "standards"
    names_file = Path(ctx.data_dir) / "names.json"
    catalog = load_catalog(builtin, user_dir, names_file)
    win = ComponentsWindow(ctx, catalog, version=load_manifest(mod_dir).version,
                           user_dir=user_dir, builtin_dir=builtin, names_file=names_file, parent=parent)
    return _Tab(win)
