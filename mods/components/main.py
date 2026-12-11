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
        st = {"folder": self.win.folder_var.get(), "sets_open": bool(getattr(self.win, "_sets_open", False))}
        if getattr(self.win, "_selected_set", None) is not None:
            st["set"] = self.win._selected_set.name
        if self.win.std is not None:
            st.update(standard=self.win.std.id, size=self.win.size_var.get())
        return st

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
        folder = state.get("folder")
        if isinstance(folder, str) and folder:
            self.win.folder_var.set(folder)
        name = state.get("set")
        if isinstance(name, str) and name in [x.name for x in self.win._fastener_sets]:
            self.win.set_name_var.set(name)
            self.win._refresh_sets()
        if state.get("sets_open") and not self.win._sets_open:
            self.win._toggle_sets()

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
