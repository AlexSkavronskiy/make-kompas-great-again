"""Хаб как браузер: окна с вкладками, домашняя страница, служебные страницы и моды во вкладках (T10).

Одно окно `BrowserWindow` соответствует одному окну `TabsModel`; главное окно содержит домашнюю
вкладку, остальные появляются при отрыве вкладки. Содержимое вкладки живёт в отдельной рамке:
видна только активная рамка, остальные сняты с раскладки.

Мод во вкладке строится через `runner.open_in_tab(...)` (контракт `mkga/tab_api.py`). Пока этой
функции нет в runner, импорт выполняется внутри try: вкладки считаются неподдержанными, а мод
запускается отдельным процессом, как в старом хабе. Ошибка построения вкладки не роняет окно:
вкладка показывает «Мод упал», журнал и кнопку перезапуска.
"""

from __future__ import annotations

import copy
import queue
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Callable

import tkinter as tk
from tkinter import messagebox, ttk

from .. import home_model
from ..bundled import BundledMod, bundled_by_id, load_bundled
from ..core.safe_io import BackupStore
from ..core.settings import Settings
from ..hub_log import LogFile, default_log_dir
from ..installer import install_from_registry, install_zip, list_installed, uninstall
from ..launcher import start_mod
from ..manifest import Manifest
from ..registry import RegistryEntry, load_registry
from ..runner import ModContext
from ..tabs_model import (
    HOME, MOD, SERVICE, SERVICES, HubWindow, Tab, TabsModel, display_title, restore_note,
)
from . import mod_icon
from .base import WindowBase
from .home import HomePage
from .hub_pages import HubPagesMixin, THEME_LABEL
from .hub_update import HubUpdateMixin
from .tabs import TabStrip
from .theme import Palette, apply_theme, enable_dpi_awareness, palette_by_name, screen_size

SERVICE_TITLES = {
    "catalog": "Каталог модов",
    "history": "История изменений",
    "log": "Журнал",
    "settings": "Настройки",
}
SERVICE_BY_TITLE = {title: key for key, title in SERVICE_TITLES.items()}


class _MissingTabError(Exception):
    """Локальная замена ModTabError, пока runner её не экспортирует."""


try:  # runner.open_in_tab может ещё не быть: это штатный режим «мод только отдельным окном»
    from ..runner import ModTabError
except ImportError:  # pragma: no cover - зависит от параллельной задачи T10-runner
    ModTabError = _MissingTabError  # type: ignore[assignment,misc]


def open_in_tab(mod_dir: Path, parent, *, tab, data_root=None, fake_kompas: bool = False, log=None):
    """Вызвать `runner.open_in_tab`; отсутствие функции означает «вкладки не поддержаны» (None)."""
    try:
        from ..runner import open_in_tab as runner_open_in_tab
    except ImportError:
        return None
    return runner_open_in_tab(mod_dir, parent, tab=tab, data_root=data_root,
                              fake_kompas=fake_kompas, log=log)


def acquire_or_forward(*args, **kwargs):
    """Обёртка над `single_instance.acquire_or_forward` (её удобно подменять в тестах)."""
    from ..single_instance import acquire_or_forward as impl
    return impl(*args, **kwargs)


def resolve_service(name: str) -> str | None:
    """Имя служебной страницы: ключ SERVICES или подпись ссылки домашней страницы."""
    value = str(name or "")
    if value in SERVICES:
        return value
    if value in SERVICE_BY_TITLE:
        return SERVICE_BY_TITLE[value]
    if value in ("Каталог", "installed", "Установленные"):
        return "catalog"
    return None


def _main_thread_stack(limit: int = 8) -> str:
    """Где сейчас главный поток (последние кадры Python): для сообщения сторожа о зависании.

    Только кадры Python: если главный поток стоит в mainloop, значит, время уходит внутри Tk/Windows
    (раскладка, перерисовка, модальный цикл перетаскивания рамки), а не в коде MKGA.
    """
    import sys
    import threading
    frame = sys._current_frames().get(threading.main_thread().ident)
    if frame is None:
        return ""
    import os
    frames = [f for f in traceback.extract_stack(frame)
              if f.name not in ("_main_thread_stack", "_on_stall")]
    ours = [f for f in frames
            if any(part in f.filename.replace(os.sep, "/") for part in ("/mkga/", "/mods/", "mkga_"))]
    picked = (ours or frames[-3:])[-limit:]
    text = "".join(traceback.format_list(picked))
    return "\nГлавный поток сейчас здесь:\n" + text.rstrip()


class _WidgetTab:
    """Обёртка над голым виджетом, если runner вернул его без TabMod."""

    def __init__(self, widget):
        self.widget = widget

    def state(self) -> dict:
        return {}

    def restore(self, state: dict) -> None:
        return None

    def close(self) -> bool:
        return True


class TabHandle:
    """Реализация `ctx.tab` для одной вкладки (`mkga/tab_api.py`)."""

    def __init__(self, window: "BrowserWindow", tab_id: str):
        self._window = window
        self._tab_id = tab_id

    def _tab(self) -> Tab | None:
        return self._window.model_tab(self._tab_id)

    def set_title(self, title: str) -> None:
        if self._window._closing:
            return
        tab = self._tab()
        if tab is None:
            return
        tab.title = str(title or "") or self._window.app.mod_title(tab.target)
        self._window.sync_tabs()
        self._window.app.schedule_save()

    def set_dirty(self, dirty: bool) -> None:
        if self._window._closing:
            return
        tab = self._tab()
        if tab is None:
            return
        tab.dirty = bool(dirty)
        self._window.sync_tabs()
        self._window.app.schedule_save()

    def on_close(self, callback: Callable[[], bool]) -> None:
        if self._window._closing:
            return
        if callable(callback):
            self._window.tab_close_callbacks.setdefault(self._tab_id, []).append(callback)


class BrowserApp:
    """Общее состояние окон-браузеров: модель вкладок, моды, настройки, сервер, сторож."""

    def __init__(
        self,
        *,
        registry: str,
        mods_dir: str | Path,
        store: BackupStore | None = None,
        theme_name: str | None = None,
        model: TabsModel | None = None,
        tabs_path: str | Path | None = None,
        data_root: str | Path | None = None,
        fake_kompas: bool = False,
        launcher: Callable[..., object] = start_mod,
        loader: Callable[[str], list[RegistryEntry]] = load_registry,
        installer: Callable[..., object] = install_from_registry,
        zip_installer: Callable[..., object] = install_zip,
        remover: Callable[..., bool] = uninstall,
        bundled: list[BundledMod] | None = None,
        log_dir: str | Path | None = None,
        open_in_tab_fn: Callable[..., object] | None = None,
        installed: dict[str, Manifest] | None = None,
        home_state: dict | None = None,
        updates_text: str | None = None,
        start_watchdog: bool = True,
        update_ops=None,
        resume: bool = False,
    ):
        self.registry = registry
        self.mods_dir = Path(mods_dir)
        self.store = store or BackupStore()
        self.settings_path = self.mods_dir.parent / "data" / "hub" / "settings.json"
        self.settings = Settings(self.settings_path)
        self.theme_name = theme_name or str(self.settings.get("theme", "system"))
        self.tabs_path = Path(tabs_path) if tabs_path is not None else TabsModel.default_path()
        self.data_root = Path(data_root) if data_root is not None else None
        self.fake_kompas = bool(fake_kompas)
        self.launcher = launcher
        self.loader = loader
        self.installer = installer
        self.zip_installer = zip_installer
        self.remover = remover
        self.open_in_tab = open_in_tab_fn
        self.log_file = LogFile(log_dir) if log_dir is not None else None
        self.updates_text = updates_text
        self.update_ops = update_ops        # updater.UpdateOps в рабочем хабе; None: обновления выключены (тесты)
        # resume: окно пересоздано в том же процессе (смена темы), вкладки продолжают работу как были
        self.resume = bool(resume)
        self.restart_requested = False
        self._start_watchdog = start_watchdog
        self._bundled_problems: list[str] = []
        if bundled is None:
            bundled, self._bundled_problems = load_bundled()
        self.bundled = bundled_by_id(bundled)
        self._installed_explicit = installed is not None
        if installed is None:
            self.installed = {m.id: m for m in list_installed(self.mods_dir)}
        elif isinstance(installed, dict):
            self.installed = dict(installed)
        else:
            self.installed = {m.id: m for m in installed}
        self.home_state = home_state if isinstance(home_state, dict) else self.settings.get("home", {})
        if not isinstance(self.home_state, dict):
            self.home_state = {}
        self.model = model if model is not None else TabsModel.load(
            self.tabs_path, installed=set(self.installed))
        self.windows: dict[str, BrowserWindow] = {}
        self.main_window: BrowserWindow | None = None
        self.server = None
        self.watchdog = None
        self._save_after = None
        self._syncing = False
        self._pending_sync = False
        self._closing = False
        self._restoring = False
        self._unsubscribe = self.model.subscribe(self._on_model_event)

    # --- запуск и окна ---------------------------------------------------------------------
    def start(self) -> "BrowserApp":
        """Создать окна по модели и вложить содержимое всех восстановленных вкладок."""
        self._restoring = True
        try:
            self._sync_all()
            for model_window in list(self.model.windows):
                window = self.windows.get(model_window.id)
                if window is None:
                    continue
                for tab in list(model_window.tabs):
                    window.ensure_mounted(tab, restore_state=tab.state, restore_even_empty=True)
        finally:
            self._restoring = False
            for window in self.windows.values():
                window.restore_mode = False
        if self._start_watchdog:
            self.start_watchdog()
        return self

    def _ensure_window(self, window_id: str) -> "BrowserWindow":
        window = self.windows.get(window_id)
        if window is not None:
            return window
        model_window = self.model.window(window_id)
        if model_window.main:
            window = BrowserWindow(self, window_id, root=None, main=True)
            self.main_window = window
        else:
            master = self.main_window.root if self.main_window is not None else None
            if master is None:
                # главное окно всегда создаётся первым; на всякий случай создаём его сейчас
                main_model = self.model.main_window
                self._ensure_window(main_model.id)
                master = self.main_window.root
            root = tk.Toplevel(master)
            window = BrowserWindow(self, window_id, root=root, main=False)
        self.windows[window_id] = window
        window.sync_tabs()
        return window

    def _on_model_event(self, _event: str, _payload: object) -> None:
        if self._closing:
            return
        try:
            self._sync_all()
        except Exception:  # noqa: BLE001 - ошибка отрисовки не должна откатывать модель
            self.log(traceback.format_exc(), tag="error")
        self.schedule_save()

    def _sync_all(self) -> None:
        if self._syncing:
            self._pending_sync = True
            return
        self._syncing = True
        try:
            while True:
                self._pending_sync = False
                model_ids = {w.id for w in self.model.windows}
                # главное окно первым: ему нужен корневой Tk для Toplevel
                for model_window in sorted(self.model.windows, key=lambda w: not w.main):
                    self._ensure_window(model_window.id)
                for window_id in list(self.windows):
                    if window_id not in model_ids:
                        window = self.windows.pop(window_id)
                        window.destroy_from_app()
                for window in list(self.windows.values()):
                    window.sync_tabs()
                if not self._pending_sync:
                    break
        finally:
            self._syncing = False

    # --- моды и служебные страницы ---------------------------------------------------------
    def call_open_in_tab(self, *args, **kwargs):
        """Вызвать runner.open_in_tab (или подменённую в приложении/тесте функцию)."""
        fn = self.open_in_tab or open_in_tab
        return fn(*args, **kwargs)

    def mod_title(self, mod_id: str) -> str:
        manifest = self.installed.get(mod_id)
        return manifest.name if manifest is not None else str(mod_id)

    def refresh_installed(self) -> None:
        self.installed = {m.id: m for m in list_installed(self.mods_dir)}
        if self._closing:
            return
        for window in self.windows.values():
            window.refresh_home_pages()

    def open_mod(self, mod_id: str, title: str | None = None,
                 window_id: str | None = None) -> Tab | None:
        window = self._target_window(window_id)
        return window.open_mod(mod_id, title)

    def open_service(self, name: str, title: str | None = None,
                     window_id: str | None = None) -> Tab | None:
        window = self._target_window(window_id)
        return window.open_service(name, title)

    def _target_window(self, window_id: str | None) -> "BrowserWindow":
        if window_id is None:
            if self.main_window is None:
                self._ensure_window(self.model.main_window.id)
            return self.main_window  # type: ignore[return-value]
        return self._ensure_window(window_id)

    def show_home(self) -> None:
        """Ctrl+T / «+»: домашняя страница главного окна; из оторванного окна поднимаем главное."""
        main = self._target_window(None)
        home = main.model_window.tabs[0] if main.model_window.tabs else None
        if home is not None:
            self.model.activate(home.id)
            main.ensure_mounted(home)
        self.raise_window(main)

    # --- команды второго экземпляра --------------------------------------------------------
    def on_server_command(self, cmd: dict) -> None:
        """Вызывается в потоке InstanceServer: переносим команду в главный поток через after."""
        if self._closing:
            return
        window = self.main_window
        if window is None:
            return
        try:
            window.root.after(0, lambda command=dict(cmd): self.handle_command(command))
        except Exception:  # noqa: BLE001 - окно могло закрыться между командой и after
            pass

    def handle_command(self, cmd: dict) -> bool:
        name = cmd.get("cmd")
        if name == "open_mod":
            mod_id = str(cmd.get("mod") or "")
            if not mod_id:
                return False
            window = self._target_window(None)
            window.open_mod(mod_id, cmd.get("title") if isinstance(cmd.get("title"), str) else None)
            self.raise_window(window)
            return True
        if name == "show":
            self.raise_window(self._target_window(None))
            return True
        self.log(f"Неизвестная команда хаба: {name}", tag="muted")
        return False

    @staticmethod
    def raise_window(window: "BrowserWindow", topmost_ms: int = 1200) -> None:
        root = window.root
        try:
            if root.state() in ("iconic", "withdrawn"):
                root.deiconify()
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()

            def lower() -> None:
                try:
                    if root.winfo_exists():
                        root.attributes("-topmost", False)
                except tk.TclError:
                    pass

            root.after(topmost_ms, lower)
        except tk.TclError:
            pass

    # --- сохранение и восстановление -------------------------------------------------------
    def capture_states(self) -> None:
        for model_window in self.model.windows:
            window = self.windows.get(model_window.id)
            if window is None:
                continue
            for tab in model_window.tabs:
                window.capture_tab_state(tab)

    def save_now(self) -> None:
        if self._closing and not self.windows:
            return
        self.capture_states()
        try:
            self.model.save(self.tabs_path)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"Не удалось сохранить вкладки: {e}", tag="error")

    def schedule_save(self) -> None:
        if self._closing:
            return
        window = self.main_window or next(iter(self.windows.values()), None)
        if window is None:
            return
        if self._save_after is not None:
            try:
                window.root.after_cancel(self._save_after)
            except (tk.TclError, ValueError):
                pass
        try:
            self._save_after = window.root.after(500, self.save_now)
        except tk.TclError:
            self._save_after = None

    def save_home(self) -> None:
        try:
            self.settings.set("home", self.home_state)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"Не удалось сохранить домашнюю страницу: {e}", tag="error")

    # --- сторож и журнал -------------------------------------------------------------------
    def start_watchdog(self) -> None:
        if self.watchdog is not None or self.main_window is None:
            return
        from ..com_thread import Watchdog
        self.watchdog = Watchdog(threshold=2.0, on_stall=self._on_stall)
        self._watchdog_tick()

    def _watchdog_tick(self) -> None:
        if self._closing or self.watchdog is None or self.main_window is None:
            return
        self.watchdog.ping()
        try:
            self.main_window.root.after(250, self._watchdog_tick)
        except tk.TclError:
            pass

    def _on_stall(self, owner: str | None) -> None:
        if self._closing:
            return
        where = _main_thread_stack()
        # Строка журнала получает время, когда главный поток ожил (конец паузы); начало паузы пишем сами.
        threshold = getattr(getattr(self, "watchdog", None), "threshold", 2.0)
        where = f" Пауза началась около {time.strftime('%H:%M:%S', time.localtime(time.time() - threshold))}." + where
        if owner:
            tab = None
            for model_window in self.model.windows:
                tab = next((t for t in model_window.tabs if t.id == owner), None)
                if tab is not None:
                    break
            who = f"{display_title(tab)} ({owner})" if tab is not None else owner
            self.log(f"Сторож: интерфейс не отвечает, COM-поток занят вкладкой {who}.{where}", tag="error")
        else:
            self.log(f"Сторож: интерфейс не отвечает, COM-поток свободен.{where}", tag="error")

    def log(self, text: str, tag: str = "") -> None:
        window = self.main_window or next(iter(self.windows.values()), None)
        if window is not None:
            window.log(text, tag)
        elif self.log_file is not None:
            self.log_file.write(text)

    # --- завершение ------------------------------------------------------------------------
    def request_restart(self) -> None:
        """Пересоздать окна хаба в этом же процессе (смена темы): run_browser поднимет хаб заново с тем же сервером.

        Вкладки и их состояние сохраняются в файл вкладок и восстанавливаются как есть (незавершённая работа не
        сбрасывается, в отличие от запуска после закрытия).
        """
        if self._closing or self.main_window is None:
            return
        self.restart_requested = True
        try:
            self.main_window.root.quit()
        except tk.TclError:
            pass

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.save_now()
        except Exception:  # noqa: BLE001 - закрытие окон и сервера важнее сохранения
            self.log(traceback.format_exc(), tag="error")
        if self._save_after is not None and self.main_window is not None:
            try:
                self.main_window.root.after_cancel(self._save_after)
            except (tk.TclError, ValueError):
                pass
            self._save_after = None
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        if self.watchdog is not None:
            self.watchdog.stop()
            self.watchdog = None
        for window in list(self.windows.values()):
            try:
                window.close_mod_resources()
                window.destroy_from_app()
            except Exception:  # noqa: BLE001 - закрываем остальные окна и сервер
                self.log(traceback.format_exc(), tag="error")
        self.windows.clear()
        self.main_window = None
        try:
            self._unsubscribe()
        except Exception:
            pass


class BrowserWindow(HubUpdateMixin, HubPagesMixin, WindowBase):
    """Окно хаба-браузера: полоса вкладок, рамки содержимого, домашняя и служебные страницы."""

    def __init__(self, app: BrowserApp, window_id: str, *, root: tk.Misc | None = None,
                 main: bool = False):
        self.app = app
        self.window_id = window_id
        self.main = main
        self.mods_dir = app.mods_dir
        self.registry = app.registry
        self.theme_name = app.theme_name
        self.log_file = app.log_file
        self._loader = app.loader
        self._launcher = app.launcher
        self._installer = app.installer
        self._zip_installer = app.zip_installer
        self._remover = app.remover
        self._bundled = app.bundled
        self._bundled_problems = list(app._bundled_problems)
        self._update_ops = app.update_ops if main else None
        self._update_release = None
        self.update_started = False
        self._mods_offered = False
        self._row_icons: dict[tuple, mod_icon.IconChoice] = {}
        self._history_checks: dict = {}
        self.entries: list[RegistryEntry] = []
        self.catalog_error = ""
        self.catalog_loaded = False
        self.rows = []
        self.history = []
        self.kompas_version = None
        self._page = "catalog"
        self._selected = None
        self._frames: dict[str, ttk.Frame] = {}
        self._mounted: set[str] = set()
        self._tab_mods: dict[str, object] = {}
        self._tab_logs: dict[str, list[str]] = {}
        self._tab_log_widgets: dict[str, tk.Text] = {}
        self._tab_log_visible: set[str] = set()
        self._crash_tabs: set[str] = set()
        self._hub_log: list[tuple[str, str]] = []
        self.tab_close_callbacks: dict[str, list[Callable[[], bool]]] = {}
        self._home_pages: dict[str, HomePage] = {}
        self._log_tab_id: str | None = None
        self._app_destroying = False
        self._pump_after = None
        self.restore_mode = bool(getattr(app, "_restoring", False)) and not getattr(app, "resume", False)

        ctx = ModContext(mod_dir=self.mods_dir, data_dir=self.mods_dir.parent / "data" / "hub",
                         backups=app.store, mod_id="hub")
        # Один Settings на приложение: тема, домашняя страница и настройки страниц не затирают
        # друг друга разными копиями одного JSON-файла.
        ctx._settings = app.settings
        title = "MKGA: хаб модов"
        palette = palette_by_name(app.theme_name)
        if root is None:
            super().__init__(ctx, title, size=(1240, 740), min_size=(960, 600), palette=palette)
        else:
            self._init_toplevel(ctx, title, root, palette)
        for problem in self._bundled_problems:
            self.log(problem, tag="error")
        self.register("catalog", self._on_catalog)
        self.register("update_found", self._on_update_found)
        self.register("update_prepared", self._on_update_prepared)
        self.register("mod_exit", self._on_mod_exit)
        self.register("history_checked", self._on_history_checked)
        self._build_browser()
        self.sync_tabs()
        if self.main:
            self._start_update_logic(None)
            self._start_menu_migration()       # прежние пункты модов в меню КОМПАС -> один пункт хаба

    def _init_toplevel(self, ctx: ModContext, title: str, root: tk.Misc, palette: Palette) -> None:
        """Поднять Toplevel-окно с теми же полями, что WindowBase создаёт для Tk."""
        enable_dpi_awareness()
        # те же поля, что WindowBase.__init__ ставит до построения (окно не встроено во вкладку)
        self.embedded = False
        self.parent = None
        self._owned_images = []
        self._pump_after_id = None
        self.app_id = "MKGA.hub"
        self.ctx = ctx
        self._queue = queue.Queue()
        self.root = root  # type: ignore[assignment]
        # ttk-стили и элементы темы живут в интерпретаторе Tcl: повторно создавать их нельзя.
        # Toplevel берёт уже применённую тему главного окна, но свой список картинок:
        # закрытие оторванного окна не должно освобождать картинки главного.
        shared = getattr(root.master, "_mkga_theme", None)
        self.theme = replace(shared, images=[]) if shared is not None else apply_theme(root, palette)
        self.root._mkga_theme = self.theme  # type: ignore[attr-defined]
        t = self.theme
        self.root.title(title)
        self._icon_photos = {}
        self.window_icon = self._set_window_icon()
        screen_w, screen_h = screen_size(self.root)
        width = min(t.px(1100), int(screen_w * 0.9))
        height = min(t.px(680), int(screen_h * 0.82))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - t.px(24))
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(min(t.px(760), width), min(t.px(480), height))
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.page = ttk.Frame(self.root)
        self.page.grid(row=0, column=0, sticky="nsew")
        self._scroll = None
        self._busy = 0
        self._buttons = []
        self._closing = False
        self._handlers = {}
        self._status_var = None
        self._kompas_var = None
        self._kompas_label = None
        self._progress = None
        ctx.log = self.log
        ctx.confirm = self.ask
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump_after = self.root.after(40, self._pump)

    # --- построение ------------------------------------------------------------------------
    def _build_browser(self) -> None:
        t = self.theme
        self.page.columnconfigure(0, weight=1)
        self.page.rowconfigure(1, weight=1)
        self.strip = TabStrip(
            self.page,
            on_select=self._on_strip_select,
            on_close=self._on_strip_close,
            on_new=lambda: self.app.show_home(),
            on_reorder=self._on_strip_reorder,
            on_tear_off=self._on_strip_tear_off,
            on_context=self._on_strip_context,
            content_bg=t.palette.bg,
        )
        self.strip.grid(row=0, column=0, sticky="ew")
        self.content = ttk.Frame(self.page)
        self.content.grid(row=1, column=0, sticky="nsew")
        self.footer = self.build_footer(self.page)
        self.footer.grid(row=2, column=0, sticky="ew")
        self.strip.bind_shortcuts(self.root)

    def fit_min_size(self) -> None:
        """Минимальный размер окна-браузера, без прокручиваемой страницы.

        У окна мода `WindowBase.fit_min_size` кладёт страницу в Canvas, если содержимое шире 95% экрана. В хабе
        со вкладками так нельзя (поломка 11.12.2026 на Windows при 200%): запрошенный размер самой широкой вкладки
        уводил всё окно в прокрутку, развёрнутое окно становилось шире экрана, а страница, которую Canvas сдвигает
        как встроенное окно, оставляла на экране чёрные прямоугольники и обрывки старой раскладки при развороте,
        колесе мыши и переключении вкладок. Здесь вкладки не раздувают окно (рамки не передают размер наверх),
        минимум не больше 60% экрана, а окно не больше экрана.
        """
        root = self.root
        try:
            root.update_idletasks()
        except tk.TclError:
            return
        if self.scrolling:                     # на случай, если кто-то включил прокрутку раньше
            WindowBase._set_scrolling(self, False)
        screen_w, screen_h = screen_size(root)
        cap_w, cap_h = int(screen_w * 0.6), int(screen_h * 0.6)
        t = self.theme
        min_w, min_h = min(t.px(760), cap_w), min(t.px(480), cap_h)
        root.minsize(min_w, min_h)
        width, height = root.winfo_width(), root.winfo_height()
        if width > 1 and (width > screen_w or height > screen_h):
            root.geometry(f"{min(width, screen_w)}x{min(height, screen_h)}")

    def _set_scrolling(self, on: bool) -> None:
        """Прокручиваемой страницы у окна-браузера нет (см. fit_min_size)."""
        if not on and self.scrolling:
            WindowBase._set_scrolling(self, False)

    def _pump(self) -> None:
        """Очередь сообщений окна; следующий after запоминается, чтобы закрыть только своё окно.

        `after info` в Tcl общий для всего интерпретатора: отмена всех таймеров при закрытии
        оторванного окна остановила бы и главное окно (WindowBase так делает для одного окна).
        """
        self._pump_after = None
        if self._closing:
            return
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(item)
            except Exception:
                try:
                    self._handle(("log", traceback.format_exc(), "error"))
                except Exception:
                    pass
        if not self._closing:
            try:
                self._pump_after = self.root.after(40, self._pump)
            except tk.TclError:
                pass

    def _handle(self, item: tuple) -> None:
        """Журнал окна работает и без открытой страницы «Журнал»."""
        if item[0] == "log" and "log" not in self._handlers:
            _, text, tag = item
            self._hub_log.append((text, tag))
            if len(self._hub_log) > 2000:
                del self._hub_log[:1000]
            self._write_log(text, tag)
            return
        super()._handle(item)

    def _write_log(self, text: str, tag: str) -> None:
        widget = getattr(self, "log_text", None)
        if widget is None:
            return
        try:
            if not widget.winfo_exists():
                return
            widget.configure(state="normal")
            widget.insert("end", text.rstrip("\n") + "\n", tag or ())
            widget.see("end")
            widget.configure(state="disabled")
        except tk.TclError:
            pass

    def _on_close(self) -> None:
        if self._busy and not messagebox.askokcancel(
                "Закрыть окно", "Операция ещё выполняется. Закрыть окно всё равно?", parent=self.root):
            return
        self.request_close()

    def bring_to_front(self, topmost_ms: int = 1200) -> None:
        self.app.raise_window(self, topmost_ms)

    def request_close(self) -> None:
        """Закрыть окно: главное завершает приложение, оторванное закрывает свои вкладки."""
        if self.main:
            self.app.close()
            return
        try:
            model_window = self.model_window
        except KeyError:
            self.destroy_from_app()
            return
        for tab in list(model_window.tabs):
            if not self.close_tab(tab.id):
                return
        if self.model_window_exists():
            self.destroy_from_app()

    def model_window_exists(self) -> bool:
        try:
            self.app.model.window(self.window_id)
            return True
        except KeyError:
            return False

    def close(self) -> None:
        if self._app_destroying:
            WindowBase.close(self)
        else:
            self.request_close()

    def destroy_from_app(self) -> None:
        """Уничтожить окно, не отменяя таймеры других окон (у Toplevel общий Tcl)."""
        self._app_destroying = True
        if self.main:
            WindowBase.close(self)
            return
        self._closing = True
        if self._pump_after is not None:
            try:
                self.root.after_cancel(self._pump_after)
            except (tk.TclError, ValueError):
                pass
            self._pump_after = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._release_tk_objects()

    def close_mod_resources(self) -> None:
        for tab_id, mod in list(self._tab_mods.items()):
            close = getattr(mod, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as e:  # noqa: BLE001 - закрытие окна не должно падать
                    self.log(f"Вкладка {tab_id}: {e}", tag="error")
        self._tab_mods.clear()

    # --- модель и полоса -------------------------------------------------------------------
    @property
    def model(self) -> TabsModel:
        return self.app.model

    @property
    def frames(self) -> dict[str, ttk.Frame]:
        return self._frames

    @property
    def model_window(self) -> HubWindow:
        return self.app.model.window(self.window_id)

    def model_tab(self, tab_id: str) -> Tab | None:
        try:
            window = self.model_window
        except KeyError:
            return None
        return next((tab for tab in window.tabs if tab.id == tab_id), None)

    def sync_tabs(self) -> None:
        """Привести полосу и рамки к модели: одна рамка на вкладку, видна только активная."""
        try:
            model_window = self.model_window
        except KeyError:
            return
        tabs = list(model_window.tabs)
        expected = [tab.id for tab in tabs]
        if self.strip.keys() != expected:
            for key in list(self.strip.keys()):
                self.strip.remove(key)
            for index, tab in enumerate(tabs):
                self.strip.add(tab.id, self._strip_title(tab), icon=self._tab_icon(tab),
                               closable=tab.kind != HOME, index=index)
                self.strip.set_dirty(tab.id, tab.dirty)
        else:
            for tab in tabs:
                self.strip.set_title(tab.id, self._strip_title(tab))
                self.strip.set_dirty(tab.id, tab.dirty)
        for tab_id in list(self._frames):
            if tab_id not in expected:
                self._drop_tab(tab_id)
        for tab in tabs:
            self._ensure_frame(tab)
        if model_window.active in expected:
            self.strip.select(model_window.active)
            self._show_tab(model_window.active)

    def _strip_title(self, tab: Tab) -> str:
        if tab.kind == HOME:
            return ""
        if tab.kind == MOD:
            return display_title(tab)
        return tab.title

    def _tab_icon(self, tab: Tab):
        if tab.kind != MOD:
            return None
        try:
            choice = mod_icon.choose_icon(self.mods_dir / tab.target, tab.target)
            return self.icon_photo(choice, self.theme.px(16))
        except (OSError, ValueError, tk.TclError):
            return None

    def _ensure_frame(self, tab: Tab) -> ttk.Frame:
        frame = self._frames.get(tab.id)
        if frame is None:
            frame = ttk.Frame(self.content)
            # Размер вкладки задаёт окно, а не содержимое: иначе самая широкая вкладка раздувала бы окно
            # шире экрана (см. fit_min_size). Мод сам раскладывается в отведённую ему рамку.
            frame.pack_propagate(False)
            frame.grid_propagate(False)
            self._frames[tab.id] = frame
        return frame

    def _drop_tab(self, tab_id: str) -> None:
        frame = self._frames.pop(tab_id, None)
        if frame is not None:
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self._mounted.discard(tab_id)
        self._tab_mods.pop(tab_id, None)
        self._crash_tabs.discard(tab_id)
        self._tab_logs.pop(tab_id, None)
        self._tab_log_widgets.pop(tab_id, None)
        self._tab_log_visible.discard(tab_id)
        self.tab_close_callbacks.pop(tab_id, None)
        self._home_pages.pop(tab_id, None)
        if self._log_tab_id == tab_id:
            self.log_text = None  # type: ignore[assignment]
            self._log_tab_id = None

    def _show_tab(self, tab_id: str) -> None:
        for key, frame in self._frames.items():
            if key == tab_id:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        self._shown_tab = tab_id
        self._update_footer()

    def _update_footer(self) -> None:
        """У мода во вкладке своя строка состояния: нижняя строка хаба там была бы второй «Готово»."""
        footer = getattr(self, "footer", None)
        if footer is None:
            return
        if getattr(self, "_shown_tab", None) in self._mounted_mods():
            footer.grid_remove()
        else:
            footer.grid()

    def _mounted_mods(self) -> set:
        """Вкладки, в которых построен мод (а не страница ошибки)."""
        return set(getattr(self, "_tab_mods", {}) or {})
    def _on_strip_select(self, key) -> None:
        tab = self.model_tab(str(key))
        if tab is None:
            return
        self.ensure_mounted(tab, restore_state=tab.state, restore_even_empty=True)
        self.app.model.activate(tab.id)

    def _on_strip_close(self, key) -> None:
        self.close_tab(str(key))

    def _on_strip_reorder(self, keys: list) -> None:
        self.app.model.reorder(self.window_id, [str(key) for key in keys])

    def _on_strip_tear_off(self, key, x_root: int, y_root: int) -> None:
        self.tear_off(str(key), x_root=x_root, y_root=y_root)

    def _on_strip_context(self, key, event) -> None:
        self.show_context_menu(str(key), event)

    # --- открытие вкладок ------------------------------------------------------------------
    def open_mod(self, mod_id: str, title: str | None = None) -> Tab | None:
        mod_id = str(mod_id)
        if mod_id not in self.app.installed and not self.app._installed_explicit:
            self.app.refresh_installed()
        tab = self.app.model.open_mod(mod_id, title or self.app.mod_title(mod_id), self.window_id)
        self.app._sync_all()
        if self.model_tab(tab.id) is None:      # runner вернул None: вкладка уже закрыта, мод запущен процессом
            return None
        self.ensure_mounted(tab)
        if self.model_tab(tab.id) is None:      # runner вернул None: вкладка закрыта, мод пошёл процессом
            return None
        self.app.schedule_save()
        return tab

    def show_page(self, key: str) -> Tab | None:
        """Псевдоним для единообразия со старым HubWindow: страница открывается вкладкой."""
        return self.open_service(key)

    def open_service(self, name: str, title: str | None = None) -> Tab | None:
        requested = str(name)
        key = resolve_service(requested)
        if key is None:
            self.log(f"Неизвестная служебная страница: {name}", tag="error")
            return None
        tab = self.app.model.open_service(key, title or SERVICE_TITLES[key], self.window_id)
        self.app._sync_all()
        if self.model_tab(tab.id) is None:
            return None
        self.ensure_mounted(tab)
        self._show_tab(tab.id)
        if key == "catalog":
            self._catalog_mode("installed" if requested in ("installed", "Установленные") else "catalog")
        self.app.schedule_save()
        return tab

    def ensure_mounted(self, tab: Tab, restore_state: dict | None = None,
                      restore_even_empty: bool = False) -> None:
        if tab.id in self._mounted:
            return
        self._mounted.add(tab.id)
        try:
            if tab.kind == HOME:
                self._mount_home(tab)
            elif tab.kind == SERVICE:
                self._mount_service(tab)
            else:
                self._mount_mod(tab, restore_state=restore_state,
                                restore_even_empty=restore_even_empty)
        except BaseException as e:  # noqa: BLE001 - одна вкладка не должна ронять окно
            self.log(traceback.format_exc(), tag="error")
            if tab.kind == MOD:
                self._show_crash(tab, e)

    # --- домашняя страница -----------------------------------------------------------------
    def _mount_home(self, tab: Tab) -> None:
        frame = self._ensure_frame(tab)
        page = HomePage(
            frame,
            self.theme,
            on_open_mod=self._home_open_mod,
            on_open_service=self._home_open_service,
            on_update=self._home_update,
            on_pin=self._home_pin,
            on_search=self._home_search,
            mods_dir=self.mods_dir,
        )
        page.pack(fill="both", expand=True)
        # КОМПАС проверяется только здесь, на главной (во вкладках модов плашки нет)
        pill, check = self.build_kompas_pill(page.head)
        pill.grid(row=0, column=3, sticky="e", padx=(self.theme.pad, self.theme.pad_small))
        if check is not None:
            check.grid(row=0, column=4, sticky="e")
        self._home_pages[tab.id] = page
        self._refresh_home(page)

    def _refresh_home(self, page: HomePage) -> None:
        tiles = home_model.build_tiles(
            list(self.app.installed.values()),
            self.app.home_state.get("pinned", []),
            self.app.home_state.get("recent", {}),
            page.search_var.get(),
        )
        page.refresh(tiles, self.app.updates_text)

    def refresh_home_pages(self) -> None:
        for page in self._home_pages.values():
            self._refresh_home(page)

    def _home_open_mod(self, mod_id: str) -> None:
        home_model.touch_recent(self.app.home_state, mod_id)
        self.app.save_home()
        self.app._target_window(None).open_mod(mod_id)
        self.app.raise_window(self.app.main_window)  # type: ignore[arg-type]

    def _home_open_service(self, name: str) -> None:
        key = resolve_service(name)
        if key is not None:
            self.app._target_window(None).open_service(key)
            self.app.raise_window(self.app.main_window)  # type: ignore[arg-type]

    def _home_update(self) -> None:
        """Строка «Доступна версия» на главной: обновить хаб, если есть новая версия, иначе каталог модов."""
        if self._update_release is not None:
            self._update_clicked()
        else:
            self.open_service("catalog")

    # --- обновление хаба (HubUpdateMixin) --------------------------------------------------
    def _show_update(self, release) -> None:
        from ..release_stage import label as stage_label
        self._update_release = release
        self.app.updates_text = f"Доступна версия хаба {stage_label(release.version)}: обновить"
        self._refresh_update_widgets()

    def _hide_update(self) -> None:
        self._update_release = None
        self.app.updates_text = None
        self._refresh_update_widgets()

    def _refresh_update_widgets(self) -> None:
        try:
            self.app_refresh_home()
        except tk.TclError:
            pass
        refresh = getattr(self, "_refresh_update_box", None)
        if callable(refresh):
            refresh()

    def app_refresh_home(self) -> None:
        for window in list(self.app.windows.values()) or [self]:
            window.refresh_home_pages()

    def _close_for_update(self) -> None:
        """Скрипт замены ждёт, пока процесс хаба закроется, и открывает новую версию."""
        self.update_started = True
        self.app.close()

    def _set_theme_from_page(self, name: str) -> None:
        """Сохранить тему и сразу применить: хаб пересоздаёт окна в этом же процессе, вкладки остаются."""
        self.ctx.settings.set("theme", name)
        self.theme_name = name
        self.app.theme_name = name
        self.log(f"Тема: {THEME_LABEL.get(name, name)}. Применяю…", tag="muted")
        self.app.request_restart()

    def _home_pin(self, mod_id: str, pinned: bool) -> None:
        if pinned:
            home_model.pin(self.app.home_state, mod_id)
        else:
            home_model.unpin(self.app.home_state, mod_id)
        self.app.save_home()
        self.refresh_home_pages()

    def _home_search(self, _query: str) -> None:
        # HomePage сам фильтрует уже переданные плитки; пересборка нужна только для свежего порядка.
        self.refresh_home_pages()

    # --- служебные страницы ----------------------------------------------------------------
    def _mount_service(self, tab: Tab) -> None:
        frame = self._ensure_frame(tab)
        name = tab.target
        if name == "catalog":
            self._page = "catalog"
            self._selected = None
            # В браузере страница могла закрыться и открыться снова: старые кнопки уже уничтожены.
            alive = []
            for button in self._buttons:
                try:
                    if button.winfo_exists():
                        alive.append(button)
                except tk.TclError:
                    pass
            self._buttons = alive
            switch = ttk.Frame(frame)
            switch.pack(fill="x")
            ttk.Button(switch, text="Каталог", style="Ghost.TButton",
                       command=lambda: self._catalog_mode("catalog")).pack(side="left")
            ttk.Button(switch, text="Установленные", style="Ghost.TButton",
                       command=lambda: self._catalog_mode("installed")).pack(side="left", padx=(self.theme.pad_small, 0))
            self._mods_page = self._build_mods_page(frame)
            self._mods_page.pack(fill="both", expand=True)
            self._catalog_mode("catalog")
            if not self.catalog_loaded:
                self.refresh_catalog()
        elif name == "history":
            self._history_page = self._build_history_page(frame)
            self._history_page.pack(fill="both", expand=True)
            self.refresh_history()
        elif name == "log":
            self._log_tab_id = tab.id
            frame.rowconfigure(1, weight=1)
            frame.columnconfigure(0, weight=1)
            header = self._build_log_page(frame)
            header.grid(row=0, column=0, sticky="ew")
            card = self.build_log_card(frame, height=10)
            card.grid(row=1, column=0, sticky="nsew")
            self._replay_log()
        elif name == "settings":
            self._settings_page = self._build_settings_page(frame)
            self._settings_page.pack(fill="both", expand=True)
        else:
            self.log(f"Служебная страница {name} не поддержана", tag="error")

    def _catalog_mode(self, mode: str) -> None:
        """Переключатель «Каталог / Установленные» внутри служебной вкладки."""
        self._page = "installed" if mode == "installed" else "catalog"
        if hasattr(self, "_title"):
            self._title.configure(text="Установленные" if self._page == "installed" else "Каталог")
        for button in (getattr(self, "_file_btn", None), getattr(self, "_folder_btn", None)):
            if button is not None:
                button.grid() if self._page == "catalog" else button.grid_remove()
        if self._live_widget("tree"):
            self.refresh_rows()

    def _replay_log(self) -> None:
        if not hasattr(self, "log_text"):
            return
        for text, tag in getattr(self, "_hub_log", []):
            self._write_log(text, tag)
        self._hub_log = []

    # --- моды во вкладках ------------------------------------------------------------------
    def _mount_mod(self, tab: Tab, restore_state: dict | None = None, *,
                   force: bool = False, restore_even_empty: bool = False) -> bool:
        if tab.kind != MOD:
            return True
        if (tab.id in self._tab_mods or tab.id in self._crash_tabs) and not force:
            return True
        self._crash_tabs.discard(tab.id)
        if force:
            self.tab_close_callbacks.pop(tab.id, None)
        frame = self._ensure_frame(tab)
        for child in list(frame.winfo_children()):
            child.destroy()
        self._tab_mods.pop(tab.id, None)
        self._tab_log_widgets.pop(tab.id, None)
        self._mounted.add(tab.id)
        handle = TabHandle(self, tab.id)
        log = self._tab_logger(tab)
        mod_dir = self.mods_dir / tab.target
        try:
            result = self.app.call_open_in_tab(
                mod_dir,
                frame,
                tab=handle,
                data_root=self.app.data_root,
                fake_kompas=self.app.fake_kompas,
                log=log,
            )
        except BaseException as e:  # noqa: BLE001 - ошибка мода показывается в его вкладке
            details = traceback.format_exc()
            self.log(details, tag="error")
            self._append_tab_log(tab, details)
            self._show_crash(tab, e)
            return True
        if result is None:
            self._launch_separate(tab)
            return False
        mod = self._normalize_tab_mod(result)
        self._tab_mods[tab.id] = mod
        self._update_footer()
        widget = getattr(mod, "widget", None)
        self._place_widget(frame, widget)
        state = restore_state if restore_state is not None else tab.state
        if self.restore_mode and tab.dirty:
            # После перезапуска незавершённая работа не возобновляется: вкладка открывается пустой.
            # При отрыве/дублировании restore_mode выключен, и состояние переносится как есть.
            self._append_tab_log(tab, restore_note(tab), show=True)
        else:
            restore = getattr(mod, "restore", None)
            if callable(restore) and isinstance(state, dict) and (restore_even_empty or state):
                try:
                    restore(state)
                except BaseException as e:  # noqa: BLE001 - ошибка восстановления не роняет остальные вкладки
                    details = traceback.format_exc()
                    self.log(details, tag="error")
                    self._append_tab_log(tab, details)
                    self._show_crash(tab, e)
                    return True
        return True

    @staticmethod
    def _normalize_tab_mod(result):
        if result is None:
            return None
        if hasattr(result, "widget"):
            return result
        if hasattr(result, "winfo_manager"):
            return _WidgetTab(result)
        return result

    @staticmethod
    def _place_widget(frame: ttk.Frame, widget) -> None:
        if widget is None or widget is frame:
            return
        try:
            if not widget.winfo_manager():
                widget.pack(in_=frame, fill="both", expand=True)
        except (tk.TclError, AttributeError):
            pass

    def _launch_separate(self, tab: Tab) -> None:
        mod_id = tab.target
        self.log(f"Мод «{self.app.mod_title(mod_id)}» не поддерживает вкладки: запускаю отдельным процессом…",
                 tag="muted")
        try:
            self._launcher(self.mods_dir, mod_id,
                           on_line=lambda line: self.log(f"[{mod_id}] {line}"),
                           on_exit=lambda code: self.post("mod_exit", mod_id, code))
        except OSError as e:
            self.log(f"Не удалось запустить мод: {e}", tag="error")
        self.app.model.close(tab.id)
        self.app._sync_all()

    def _launch_row_mod(self, row) -> None:
        """Кнопка «Запустить» в каталоге браузера: открыть вкладку (или отдельный процесс)."""
        self.open_mod(row.id, row.name)

    def on_busy_changed(self, busy: bool) -> None:
        super().on_busy_changed(busy)
        if not busy:
            self.app.refresh_installed()

    # --- журнал вкладки и падение мода ------------------------------------------------------
    def _tab_logger(self, tab: Tab) -> Callable[[str], None]:
        def write(text: str) -> None:
            self._append_tab_log(tab, str(text), show=tab.id in self._tab_log_visible)
            self.log(f"[{tab.target}] {text}")
        return write

    def _append_tab_log(self, tab: Tab, text: str, *, show: bool = False) -> None:
        lines = self._tab_logs.setdefault(tab.id, [])
        lines.append(str(text).rstrip("\n"))
        if show:
            self._tab_log_visible.add(tab.id)
        widget = self._tab_log_widgets.get(tab.id)
        if widget is None and show:
            widget = self._make_tab_log(tab)
        if widget is not None:
            try:
                widget.configure(state="normal")
                widget.insert("end", str(text).rstrip("\n") + "\n")
                widget.see("end")
                widget.configure(state="disabled")
            except tk.TclError:
                pass

    def _make_tab_log(self, tab: Tab) -> tk.Text | None:
        frame = self._frames.get(tab.id)
        if frame is None:
            return None
        t, p = self.theme, self.theme.palette
        text = tk.Text(frame, height=5, wrap="word", state="disabled", font=t.font_mono, relief="flat",
                       borderwidth=0, background=p.log_bg, foreground=p.log_text,
                       insertbackground=p.log_text, selectbackground=p.accent, highlightthickness=0,
                       padx=t.px(10), pady=t.px(6))
        # place, а не pack: мод мог разложить содержимое через grid, а Tk не разрешает
        # смешивать pack и grid в одном родителе. Журнал ложится поверх нижнего края.
        text.place(x=0, rely=1.0, anchor="sw", relwidth=1.0, height=t.px(90))
        self._tab_log_widgets[tab.id] = text
        for line in self._tab_logs.get(tab.id, []):
            text.configure(state="normal")
            text.insert("end", line + "\n")
            text.configure(state="disabled")
        return text

    def _show_crash(self, tab: Tab, error: BaseException) -> None:
        """Вкладка мода упала: сообщение, журнал и «Перезапустить вкладку», остальные вкладки живут."""
        frame = self._ensure_frame(tab)
        for child in list(frame.winfo_children()):
            child.destroy()
        self._tab_mods.pop(tab.id, None)
        self._tab_log_widgets.pop(tab.id, None)
        self._mounted.add(tab.id)
        self._crash_tabs.add(tab.id)
        message = str(error) or str(getattr(error, "message", "") or "") or type(error).__name__
        t = self.theme
        box = ttk.Frame(frame, padding=t.pad)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=f"Мод упал: {message}", style="Title.TLabel",
                  wraplength=t.px(760), justify="left").pack(anchor="w")
        log = tk.Text(box, height=10, wrap="word", state="normal", font=t.font_mono, relief="flat",
                      borderwidth=0, background=self.theme.palette.log_bg,
                      foreground=self.theme.palette.log_text, insertbackground=self.theme.palette.log_text,
                      highlightthickness=0, padx=t.px(10), pady=t.px(6))
        log.pack(fill="both", expand=True, pady=(t.pad_small, t.pad_small))
        lines = list(self._tab_logs.get(tab.id, []))
        if not lines:
            lines = ["Журнал мода пуст."]
        log.insert("end", "\n".join(lines) + "\n")
        log.configure(state="disabled")
        self._tab_log_widgets[tab.id] = log
        ttk.Button(box, text="Перезапустить вкладку", style="Primary.TButton",
                   command=lambda: self.restart_tab(tab.id)).pack(anchor="w")
        self.log(f"[{tab.target}] Мод упал: {message}", tag="error")

    def restart_tab(self, tab_id: str) -> None:
        tab = self.model_tab(tab_id)
        if tab is None or tab.kind != MOD:
            return
        self._mounted.discard(tab_id)
        self._tab_mods.pop(tab_id, None)
        self._crash_tabs.discard(tab_id)
        self._tab_log_widgets.pop(tab_id, None)
        self._tab_logs[tab_id] = []
        self._mount_mod(tab, restore_state=tab.state, force=True, restore_even_empty=True)
        self._show_tab(tab_id)
        self.app.schedule_save()

    # --- закрытие, дублирование, отрыв ------------------------------------------------------
    def close_tab(self, tab_id: str) -> bool:
        tab = self.model_tab(tab_id)
        if tab is None or tab.kind == HOME:
            return False
        if not self._can_close(tab):
            return False
        if not self.app.model.close(tab_id):
            return False
        self.app._sync_all()
        self.app.schedule_save()
        return True

    def _can_close(self, tab: Tab) -> bool:
        for callback in list(self.tab_close_callbacks.get(tab.id, [])):
            try:
                if callback() is False:
                    return False
            except Exception as e:  # noqa: BLE001 - ошибка обработчика не должна блокировать закрытие
                self.log(f"[{tab.target}] проверка закрытия: {e}", tag="error")
        mod = self._tab_mods.get(tab.id)
        close = getattr(mod, "close", None)
        if callable(close):
            try:
                if close() is False:
                    return False
            except Exception as e:  # noqa: BLE001 - показываем, но не запираем вкладку
                self.log(f"[{tab.target}] закрытие: {e}", tag="error")
        return True

    def close_others(self, tab_id: str) -> None:
        try:
            model_window = self.model_window
        except KeyError:
            return
        closing = [tab for tab in model_window.tabs if tab.id != tab_id and tab.kind != HOME]
        refused = {tab.id for tab in closing if not self._can_close(tab)}
        if not refused:
            self.app.model.close_others(tab_id)
        else:
            # Хотя бы одна вкладка просит остаться: закрываем только согласные, без повторных вопросов.
            for tab in closing:
                if tab.id not in refused:
                    self.app.model.close(tab.id)
        self.app._sync_all()
        self.app.schedule_save()

    def duplicate_tab(self, tab_id: str) -> Tab | None:
        tab = self.model_tab(tab_id)
        if tab is None or tab.kind != MOD:
            return None
        self.capture_tab_state(tab)
        duplicate = self.app.model.duplicate(tab_id)
        self.app._sync_all()
        self.ensure_mounted(duplicate, restore_state=duplicate.state, restore_even_empty=True)
        self.app.model.activate(duplicate.id)
        self.app.schedule_save()
        return duplicate

    def capture_tab_state(self, tab: Tab) -> None:
        mod = self._tab_mods.get(tab.id)
        if mod is None:
            return
        state = getattr(mod, "state", None)
        if not callable(state):
            return
        try:
            value = state()
        except Exception as e:  # noqa: BLE001 - сохранение остальных вкладок продолжается
            self.log(f"[{tab.target}] состояние вкладки: {e}", tag="error")
            return
        if value is None:
            tab.state = {}
        elif isinstance(value, dict):
            try:
                tab.state = copy.deepcopy(value)
            except Exception:
                tab.state = dict(value)
        else:
            self.log(f"[{tab.target}] state() вернул не словарь", tag="error")

    def tear_off(self, tab_id: str, *, target_window_id: str | None = None,
                 x_root: int | None = None, y_root: int | None = None,
                 index: int | None = None) -> HubWindow | None:
        """Оторвать вкладку: в новое окно (target_window_id=None) или на полосу другого окна."""
        tab = self.model_tab(tab_id)
        if tab is None or tab.kind == HOME:
            return None
        self.capture_tab_state(tab)
        if target_window_id is None and x_root is not None and y_root is not None:
            for window_id, window in self.app.windows.items():
                if window is self:
                    continue
                if window.strip.drop_target_at(x_root, y_root):
                    target_window_id = window_id
                    index = window.strip.insert_index_at(x_root)
                    break
        if target_window_id is None:
            target = self.app.model.move(tab_id, None)
        elif target_window_id == self.window_id:
            target = self.app.model.move(tab_id, self.window_id, index=index)
        else:
            target = self.app.model.move(tab_id, target_window_id, index=index)
        self.app._sync_all()
        target_window = self.app.windows.get(target.id)
        if target_window is not None:
            target_window.ensure_mounted(tab, restore_state=tab.state, restore_even_empty=True)
            target_window._show_tab(tab.id)
            if target_window is not self:
                self.app.raise_window(target_window)
        self.app.schedule_save()
        return target

    # --- контекстное меню ------------------------------------------------------------------
    def show_context_menu(self, tab_id: str, event) -> None:
        tab = self.model_tab(tab_id)
        if tab is None:
            return
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="Открыть в новом окне",
                         command=lambda: self.tear_off(tab_id),
                         state="normal" if tab.kind != HOME else "disabled")
        menu.add_command(label="Дублировать",
                         command=lambda: self.duplicate_tab(tab_id),
                         state="normal" if tab.kind == MOD else "disabled")
        menu.add_command(label="Закрыть другие", command=lambda: self.close_others(tab_id))
        menu.add_command(label="Закрыть", command=lambda: self.close_tab(tab_id),
                         state="disabled" if tab.kind == HOME else "normal")
        self._context_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()


def run_browser(registry: str, mods_dir: str | Path, store: BackupStore | None = None,
                initial: dict | None = None) -> BrowserApp | None:
    """Запустить хаб-браузер: один экземпляр, сервер команд, восстановление вкладок.

    `initial` может содержать команду `{"cmd": "open_mod", "mod": id}` для передачи уже
    запущенному хабу, либо снимок `TabsModel.to_dict()` в ключе `windows` (для проверок/запуска).
    """
    mods_dir = Path(mods_dir)
    command: dict = {"cmd": "show"}
    if isinstance(initial, dict) and initial.get("cmd"):
        command = {"cmd": initial["cmd"]}
        for key in ("mod", "title"):
            if key in initial:
                command[key] = initial[key]
    server = acquire_or_forward(command, None)
    if server is None:
        return None                       # команда ушла уже запущенному хабу
    model = None
    if isinstance(initial, dict) and isinstance(initial.get("windows"), list):
        installed = {m.id for m in list_installed(mods_dir)}
        model = TabsModel.from_dict(initial, installed=installed)
    from .. import updater
    app: BrowserApp | None = None
    first = True
    try:
        while True:
            # Смена темы: окна пересоздаются в этом же процессе с тем же сервером команд, вкладки читаются
            # из файла вкладок, который только что сохранило закрытие (resume: работа во вкладках не сбрасывается).
            app = BrowserApp(registry=registry, mods_dir=mods_dir, store=store, model=model if first else None,
                             log_dir=default_log_dir(), update_ops=updater.UpdateOps(), resume=not first)
            app.server = server
            app.start()
            # До этого момента on_command=None: сервер копил команды, пока строилось окно.
            # Назначаем обработчик после start, иначе команда потерялась бы без main_window.
            server.on_command = app.on_server_command
            if first and isinstance(initial, dict):
                # initial["cmd"] проверялся acquire_or_forward только для передачи УЖЕ запущенному
                # хабу; новый процесс выполняет команду сам.
                mod_id = initial.get("mod") if initial.get("cmd") == "open_mod" else initial.get("open_mod")
                if mod_id is None and not initial.get("cmd"):
                    mod_id = initial.get("mod")
                if isinstance(mod_id, str) and mod_id:
                    title = initial.get("title")
                    if isinstance(title, str) and title:
                        app.open_mod(mod_id, title)
                    else:
                        app.open_mod(mod_id)
            if not first:
                # после смены темы новое окно должно сразу принимать клавиатуру (Windows не отдаёт ему фокус сам)
                window = app.main_window

                def focus(window=window) -> None:
                    BrowserApp.raise_window(window)
                    try:
                        window.root.focus_force()
                    except tk.TclError:
                        pass

                window.root.after_idle(focus)  # type: ignore[union-attr]
            app.main_window.mainloop()  # type: ignore[union-attr]
            if not app.restart_requested:
                break
            server.on_command = None
            app.server = None                 # сервер переходит к следующему окну, закрытие его не трогает
            app.close()
            first = False
            import gc
            gc.collect()                      # в главном потоке: объекты Tk старых окон удаляются безопасно
    finally:
        if app is not None:
            app.close()
        try:
            server.close()                    # повторное закрытие безопасно
        except OSError:
            pass
    return app


__all__ = [
    "BrowserApp",
    "BrowserWindow",
    "ModTabError",
    "acquire_or_forward",
    "SERVICE_TITLES",
    "TabHandle",
    "open_in_tab",
    "resolve_service",
    "run_browser",
]