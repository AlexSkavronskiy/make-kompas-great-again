"""Окно хаба: каталог модов, установленные, история изменений файлов с откатом.

Хаб не выполняет код модов у себя: мод запускается отдельным процессом (mkga/launcher.py), поэтому сбой
мода не роняет хаб. Работа с сетью и диском идёт в рабочих потоках, окно не зависает.

Страницы (боковая навигация):
  * «Каталог»: моды из реестра на GitHub; установка и обновление одной кнопкой;
  * «Установленные»: то, что стоит на этом компьютере (в т.ч. мод, поставленный из файла);
  * «История изменений»: каждая запись это одна операция мода над файлами; справа список файлов записи, кнопка
    «Отменить» сначала показывает, что вернётся, и только потом возвращает файлы (mkga/core/safe_io.py);
  * «Журнал»: журнал хаба во весь рост и папка файлов журнала (mkga/hub_log.py).

Установка, обновление и удаление мода сначала показывают план (`installer.plan_*`) и ждут подтверждения.

Содержимое страниц вынесено в `mkga/ui/hub_pages.py`: те же миксины использует новое окно-браузер
(`mkga/ui/browser.py`), поэтому каталог, история, журнал и настройки одинаковы в обоих вариантах хаба.
"""

from __future__ import annotations

import gc
import os
import threading
import tkinter as tk
import urllib.error
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk
from typing import Callable

from .. import __version__
from ..release_stage import label as stage_label
from ..bundled import BUNDLED_REPO, BundledMod, bundled_by_id, load_bundled, merge_entries
from ..core.safe_io import BackupStore
from ..core.settings import Settings
from ..core.versions import OK, REFUSE, check_version
from ..appdata import visible_path
from ..hub_log import LogFile, default_log_dir
from ..hub_model import (
    AVAILABLE, INSTALLED, LOCAL, UPDATE, HistoryRow, ModRow, build_rows, check_history_row, filter_rows, fit_middle,
    history_rows, missing_requirements, plan_text, undo_plan_text,
)
from ..installer import (
    InstallError, PlannedChange, install_from_registry, install_zip, list_installed, plan_install, plan_install_entry,
    plan_uninstall, uninstall,
)
from ..launcher import start_mod
from ..manifest import ManifestError
from ..registry import RegistryEntry, RegistryError, load_registry
from .. import updater
from ..runner import ModContext
from . import mod_icon
from .base import WindowBase
from .theme import palette_by_name
from .hub_pages import HubPagesMixin, describe_catalog_error

THEME_CYCLE = ("system", "light", "dark")
THEME_LABEL = {"system": "как в Windows", "light": "светлая", "dark": "тёмная"}
_STATE_PILL = {AVAILABLE: "Card.PillMuted.TLabel", INSTALLED: "Card.PillOk.TLabel",
               UPDATE: "Card.PillAccent.TLabel", LOCAL: "Card.PillMuted.TLabel"}
_KIND_TEXT = {"app": "приложение с окном", "macro": "макрос (один запуск)", "library": "библиотека для других модов"}
_PAGES = (("catalog", "Каталог", None), ("installed", "Установленные", None), ("history", "История изменений", "undo"),
          ("log", "Журнал", "view"))


class HubWindow(HubPagesMixin, WindowBase):
    def __init__(
        self,
        *,
        mods_dir: str | Path,
        registry: str,
        store: BackupStore | None = None,
        theme_name: str = "system",
        loader: Callable[[str], list[RegistryEntry]] = load_registry,
        launcher: Callable[..., object] = start_mod,
        installer: Callable[..., object] = install_from_registry,
        zip_installer: Callable[..., object] = install_zip,
        remover: Callable[..., bool] = uninstall,
        state: dict | None = None,
        bundled: list[BundledMod] | None = None,
        update_ops: updater.UpdateOps | None = None,
        log_dir: str | Path | None = None,
    ):
        self.mods_dir = Path(mods_dir)
        # Журнал хаба в файле (вывод модов и действия хаба); None: только в окне (тесты, снимки окон).
        self.log_file = LogFile(log_dir) if log_dir is not None else None
        self._history_checks: dict[str, HistoryRow] = {}   # проверенные записи истории (размеры «после», правки)
        self.registry = registry
        self._update_ops = update_ops          # None: обновления отключены (тесты, снимки)
        self._update_release: updater.Release | None = None
        self.update_started = False
        self._mods_offered = False
        self.theme_name = theme_name
        self._loader, self._launcher = loader, launcher
        self._installer, self._zip_installer, self._remover = installer, zip_installer, remover
        self._bundled_problems: list[str] = []
        if bundled is None:
            bundled, self._bundled_problems = load_bundled()
        self._bundled = bundled_by_id(bundled)           # моды из поставки: ставятся без сети
        self._row_icons: dict[tuple, mod_icon.IconChoice] = {}
        ctx = ModContext(mod_dir=self.mods_dir, data_dir=self.mods_dir.parent / "data" / "hub",
                         backups=store or BackupStore(), mod_id="hub")
        super().__init__(ctx, "MKGA: хаб модов", size=(1240, 740), min_size=(1000, 600),
                         palette=palette_by_name(theme_name))
        state = state or {}
        self.restart_requested = False
        self.entries: list[RegistryEntry] = state.get("entries", [])
        self.catalog_error: str = state.get("catalog_error", "")
        self.catalog_loaded: bool = state.get("catalog_loaded", False)
        self.rows: list[ModRow] = []
        self.history: list[HistoryRow] = []
        self.kompas_version: tuple | None = None
        self._page = state.get("page", "catalog")
        self._selected: str | None = state.get("selected")

        for problem in self._bundled_problems:
            self.log(f"Поставка: {problem}", tag="error")
        self.register("catalog", self._on_catalog)
        self.register("update_found", self._on_update_found)
        self.register("update_prepared", self._on_update_prepared)
        self.register("mod_exit", self._on_mod_exit)
        self.register("history_checked", self._on_history_checked)
        self._build()
        self.search_var.set(state.get("query", ""))
        self.show_page(self._page)
        if not self.catalog_loaded:
            self.refresh_catalog()
        self._start_update_logic(state)

    # =========================== построение ===========================================================
    def _build(self) -> None:
        t, root = self.theme, self.page      # root здесь: страница окна (см. WindowBase.page)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)
        self._build_sidebar()

        content = ttk.Frame(root)
        content.grid(row=0, column=1, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        self._content = content
        pages = ttk.Frame(content, padding=(0, t.pad, t.pad, 0))
        pages.grid(row=0, column=0, sticky="nsew")
        pages.columnconfigure(0, weight=1)
        pages.rowconfigure(0, weight=1)
        self._pages = pages
        self._mods_page = self._build_mods_page(pages)
        self._history_page = self._build_history_page(pages)
        for page in (self._mods_page, self._history_page):
            page.grid(row=0, column=0, sticky="nsew")
        # «Журнал»: вместо страниц только шапка, а карточка журнала ниже растягивается на всю высоту
        self._log_page = self._build_log_page(content)

        self.build_log_card(content, height=3).grid(row=1, column=0, sticky="nsew", padx=(0, t.pad), pady=(t.pad, 0))
        self.build_footer(content).grid(row=2, column=0, sticky="ew")

    def _build_sidebar(self) -> None:
        t = self.theme
        side = ttk.Frame(self.page, padding=t.pad)
        side.grid(row=0, column=0, sticky="ns")
        side.columnconfigure(0, minsize=t.px(250))
        side.rowconfigure(10, weight=1)
        ttk.Label(side, text="MKGA", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(side, text="Make KOMPAS Great Again", style="Small.Muted.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Label(side, text=f"Версия {stage_label(__version__)}", style="Small.Muted.TLabel").grid(
            row=2, column=0, sticky="w", pady=(0, t.pad))
        self._build_update_widgets(side)
        self._nav: dict[str, ttk.Button] = {}
        for i, (key, text, icon) in enumerate(_PAGES):
            button = ttk.Button(side, text=self.label(text, icon), style="Nav.TButton",
                                command=lambda k=key: self.show_page(k))
            button.grid(row=3 + i, column=0, sticky="ew", pady=2)
            self._nav[key] = button
        pill, check = self.build_kompas_pill(side)
        pill.configure(anchor="center", wraplength=t.px(220))
        pill.grid(row=11, column=0, sticky="ew", pady=(0, t.pad_small))
        check.grid(row=12, column=0, sticky="ew")
        ttk.Button(side, text="Пункты в меню КОМПАС…", style="Ghost.TButton", command=self._kompas_menu).grid(
            row=13, column=0, sticky="ew", pady=(t.pad_small, 0))
        self._theme_btn = ttk.Button(side, text=f"Тема: {THEME_LABEL[self.theme_name]}", style="Ghost.TButton",
                                     command=self._cycle_theme)
        self._theme_btn.grid(row=14, column=0, sticky="ew", pady=(t.pad_small, 0))
        if self._update_ops is not None:
            ttk.Button(side, text="Проверить обновления", style="Ghost.TButton",
                       command=lambda: self._check_updates(force=True)).grid(row=15, column=0, sticky="ew",
                                                                              pady=(t.pad_small, 0))
            self._auto_var = tk.BooleanVar(value=bool(self.ctx.settings.get("auto_update_check", True)))
            ttk.Checkbutton(side, text="Автопоиск обновлений", variable=self._auto_var, style="TCheckbutton",
                            command=lambda: self.ctx.settings.set("auto_update_check", bool(self._auto_var.get()))
                            ).grid(row=16, column=0, sticky="w", pady=(t.pad_small, 0))

    def show_page(self, key: str) -> None:
        self._page = key
        for k, button in self._nav.items():
            button.configure(style="NavActive.TButton" if k == key else "Nav.TButton")
        self._show_log_page(key == "log")
        if key == "log":
            return
        if key == "history":
            self._set_visible_page(self._history_page)
            self.refresh_history()
            return
        self._title.configure(text="Каталог" if key == "catalog" else "Установленные")
        for b in (self._file_btn, self._folder_btn):
            b.grid() if key == "catalog" else b.grid_remove()
        self._set_visible_page(self._mods_page)
        self.refresh_rows()

    def bring_to_front(self, topmost_ms: int = 1500) -> None:
        """Развернуть окно, поднять поверх остальных и дать фокус (после перезапуска обновлением).

        Windows иногда показывает окно процесса, запущенного из скрытого скрипта, свёрнутым или позади других (живая
        проба 06.12.2026: 1 раз из 4 хаб после обновления был только кнопкой в панели задач). «Поверх всех» только на
        `topmost_ms`, чтобы окно не мешало дальше.
        """
        root = self.root
        try:
            if root.state() in ("iconic", "withdrawn"):
                root.deiconify()
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
            root.after(topmost_ms, lambda: root.winfo_exists() and root.attributes("-topmost", False))
        except tk.TclError:
            pass

    def _set_visible_page(self, page: ttk.Frame) -> None:
        """Показать одну страницу, другую убрать из раскладки (`grid_remove`), а не просто закрыть сверху.

        Закрытая `tkraise` страница всё равно раскладывается при каждом изменении размера окна: с карточкой файлов
        истории это заметно удлиняло шаг перерисовки хаба (замер владельца 06.12.2026, 200%: p95 372 мс).
        """
        for other in (self._mods_page, self._history_page):
            if other is page:
                other.grid()
            else:
                other.grid_remove()

    def fit_min_size(self) -> None:
        """Минимальный размер окна считается по ОБЕИМ страницам (каталог и история), чтобы при переключении окно
        не оказалось меньше нужного; потом скрытая страница снова убирается из раскладки."""
        hidden = [p for p in (self._mods_page, self._history_page) if not p.winfo_manager()]
        for p in hidden:
            p.grid()
        try:
            super().fit_min_size()
        finally:
            for p in hidden:
                p.grid_remove()

    def _show_log_page(self, on: bool) -> None:
        """Страница «Журнал»: шапка вместо страниц, карточка журнала растягивается на всю высоту."""
        if on:
            self._pages.grid_remove()
            self._log_page.grid(row=0, column=0, sticky="ew")
            self._content.rowconfigure(0, weight=0)
            self._content.rowconfigure(1, weight=1)
            self.log_text.see("end")
        else:
            self._log_page.grid_remove()
            self._pages.grid()
            self._content.rowconfigure(0, weight=1)
            self._content.rowconfigure(1, weight=0)

    def _build_update_widgets(self, side: ttk.Frame) -> None:
        """Сообщение «Доступна версия X» и кнопки (скрыты, пока обновления нет)."""
        t = self.theme
        self._upd_label = ttk.Label(side, text="", style="PillAccent.TLabel", anchor="center", wraplength=t.px(220))
        self._upd_row = ttk.Frame(side)          # обе кнопки в одной строке: боковой панели не хватает высоты
        self._upd_row.columnconfigure((0, 1), weight=1, uniform="upd")
        self._upd_btn = ttk.Button(self._upd_row, text="Обновить…", style="Primary.TButton", command=self._update_clicked)
        self._upd_skip = ttk.Button(self._upd_row, text="Пропустить", style="Ghost.TButton", command=self._skip_update)
        self._upd_btn.grid(row=0, column=0, sticky="ew", padx=(0, t.px(2)))
        self._upd_skip.grid(row=0, column=1, sticky="ew", padx=(t.px(2), 0))
        self._upd_label.grid(row=8, column=0, sticky="ew", pady=(t.pad_small, 0))
        self._upd_row.grid(row=9, column=0, sticky="ew", pady=(t.pad_small, 0))
        for w in (self._upd_label, self._upd_row):
            w.grid_remove()
        self._buttons.append(self._upd_btn)

    def _start_update_logic(self, state: dict | None) -> None:
        """При запуске: показать найденное раньше и, если пора и не отключено, проверить заново (раз в сутки, в фоне)."""
        if self._update_ops is None:
            return
        cached = (state or {}).get("update") or updater.release_from_dict(self.ctx.settings.get("update_release") or {})
        if cached is not None and updater.is_newer(cached.version, __version__):
            self._show_update(cached)
        if os.environ.get("MKGA_NO_UPDATE_CHECK"):         # замеры и снимки окон: без обращения к сети
            return
        if self.ctx.settings.get("auto_update_check", True) and updater.due(self.ctx.settings.get("last_update_check")):
            self._check_updates(force=False)

    def _check_updates(self, force: bool) -> None:
        if self._update_ops is None:
            return
        if force:
            self.set_status("Проверяю обновления…")
        ops = self._update_ops

        def work() -> None:
            try:
                self.post("update_found", ops.check(), "", force)
            except updater.UpdateError as e:
                self.post("update_found", None, str(e), force)
            except Exception as e:  # noqa: BLE001  проверка обновлений не должна ронять хаб
                self.post("update_found", None, f"Не удалось проверить обновления: {type(e).__name__}: {e}", force)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_found(self, release: "updater.Release | None", error: str, force: bool) -> None:
        if error:
            self.log(error, tag="error" if force else "muted")
            if force:
                self.set_status("Обновления: не удалось проверить")
            return
        import time
        self.ctx.settings.set("last_update_check", time.time())
        if release is None:
            self.ctx.settings.set("update_release", {})
            self._hide_update()
            if force:
                self.log(f"Установлена последняя версия: {stage_label(__version__)}.", tag="ok")
                self.set_status("Обновлений нет")
            return
        self.ctx.settings.set("update_release", updater.release_to_dict(release))
        if force or self.ctx.settings.get("skipped_update") != release.version:
            self._show_update(release)
            self.log(f"Доступна новая версия: {stage_label(release.version)} (у вас {stage_label(__version__)}).", tag="ok")

    def _show_update(self, release: "updater.Release") -> None:
        self._update_release = release
        self._upd_label.configure(text=f"Доступна версия {stage_label(release.version)}")
        for w in (self._upd_label, self._upd_row):
            w.grid()

    def _hide_update(self) -> None:
        self._update_release = None
        for w in (self._upd_label, self._upd_row):
            w.grid_remove()

    def _skip_update(self) -> None:
        if self._update_release is not None:
            self.ctx.settings.set("skipped_update", self._update_release.version)
            self.log(f"Версия {stage_label(self._update_release.version)} пропущена: напоминать не будем (кнопка «Проверить "
                     "обновления» покажет её снова).", tag="muted")
        self._hide_update()

    def _update_clicked(self) -> None:
        release, ops = self._update_release, self._update_ops
        if release is None or ops is None or self._busy:
            return
        target = ops.app_dir()
        if target is None:
            messagebox.showinfo("Обновление", "Вы запускаете хаб из исходников, обновить его на месте нельзя.\n\n"
                                f"Обновите репозиторий (git pull) или скачайте релиз: {release.page_url or 'GitHub'}",
                                parent=self.root)
            return
        problem = ops.can_replace(target)
        if problem:
            messagebox.showwarning("Обновление", problem, parent=self.root)
            return
        if self._warn_blocking(target):
            return
        size = f"{release.zip_size / 1048576:.0f} МБ" if release.zip_size else "около 20 МБ"
        notes = updater.short_notes(release.notes)
        text = (f"Установить MKGA {stage_label(release.version)} (сейчас {stage_label(__version__)})?\n\n"
                + (f"{notes}\n\n" if notes else "")
                + f"Будет скачано {size} с GitHub, проверена контрольная сумма, затем хаб закроется и откроется уже в новой "
                  "версии. Ваши моды, настройки и свои детали не затрагиваются (они лежат в %APPDATA%\\MKGA). Прежняя версия "
                  f"останется в папке «{target.name}.old».\n\nЕсли к КОМПАС подключён ИИ-агент (Claude, Codex и др.), его связь "
                  "с MKGA перезапустится: клиент подключится к новой версии сам или после своего перезапуска.")
        if not messagebox.askyesno("Обновление MKGA", text, parent=self.root):
            return
        self._set_busy(True)
        self.set_status("Скачиваю обновление…")
        self.log(f"Обновление до {stage_label(release.version)}: скачиваю и проверяю…", tag="muted")
        last = [0.0]

        def progress(done: int, total: int) -> None:
            import time
            if time.monotonic() - last[0] > 0.3:       # не засыпаем очередь сообщений
                last[0] = time.monotonic()
                self.set_status(f"Скачиваю обновление: {done * 100 // total}%" if total else "Скачиваю обновление…")

        def work() -> None:
            try:
                self.post("update_prepared", ops.prepare(release, target, progress), "")
            except updater.UpdateError as e:
                self.post("update_prepared", None, str(e))
            except Exception as e:  # noqa: BLE001
                self.post("update_prepared", None, f"Обновление не удалось: {type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_update_prepared(self, prepared: "updater.Prepared | None", error: str) -> None:
        self._set_busy(False)
        if prepared is None:
            self.log(error, tag="error")
            self.log("Установленная версия не изменена.", tag="muted")
            self.set_status("Обновление не удалось")
            return
        target = self._update_ops.app_dir()
        if target is not None and self._warn_blocking(target):      # окно мода могли открыть, пока шло скачивание
            self.log("Обновление скачано, но не установлено: закройте окна модов и нажмите «Обновить» снова.", tag="muted")
            self.set_status("Обновление ждёт закрытия окон модов")
            return
        try:
            log_path = self._update_ops.apply(prepared)
        except updater.UpdateError as e:
            self.log(str(e), tag="error")
            self.log("Установленная версия не изменена.", tag="muted")
            self.set_status("Обновление не удалось")
            return
        self.log(f"Обновление скачано и проверено. Хаб закрывается и откроется заново (журнал замены: {log_path}).", tag="ok")
        self.update_started = True
        self.close()

    def _warn_blocking(self, target) -> bool:
        """Открыты окна модов из папки программы: сказать об этом сейчас, пока хаб виден. Иначе хаб закрылся бы, а замена
        ждала бы эти окна минутами, и человек не понимал бы, почему программа не открывается (06.12.2026)."""
        blocking = getattr(self._update_ops, "blocking", None)
        try:
            found = blocking(target) if blocking else []
        except Exception:  # noqa: BLE001 (проверка вспомогательная: при сбое замена сама дождётся окон)
            found = []
        if not found:
            return False
        messagebox.showwarning("Обновление", f"Открыты окна модов MKGA ({len(found)}). Закройте их и нажмите «Обновить» "
                               "снова: пока они открыты, программу нельзя заменить.", parent=self.root)
        return True

    # =========================== тема =================================================================
    def _cycle_theme(self) -> None:
        nxt = THEME_CYCLE[(THEME_CYCLE.index(self.theme_name) + 1) % len(THEME_CYCLE)]
        self.ctx.settings.set("theme", nxt)
        self.theme_name = nxt
        self.restart_requested = True
        self.close()

    def export_state(self) -> dict:
        """Что сохранить при пересоздании окна (смена темы): страница, поиск, выбор, загруженный каталог."""
        return {"page": self._page, "query": self.search_var.get() if self.search_var else "",
                "selected": self._selected, "entries": self.entries, "catalog_error": self.catalog_error,
                "catalog_loaded": self.catalog_loaded, "update": self._update_release}


def run_hub(registry: str, mods_dir: str | Path, store: BackupStore | None = None) -> None:
    """Открыть окно хаба. При смене темы окно пересоздаётся (страница и поиск сохраняются)."""
    mods_dir = Path(mods_dir)
    settings_path = mods_dir.parent / "data" / "hub" / "settings.json"
    state: dict | None = None
    after_update = os.environ.pop("MKGA_AFTER_UPDATE", "") == "1"   # запущен скриптом замены после обновления
    while True:
        theme_name = Settings(settings_path).get("theme", "system")
        win = HubWindow(mods_dir=mods_dir, registry=registry, store=store, theme_name=theme_name, state=state,
                        update_ops=updater.UpdateOps(), log_dir=default_log_dir())
        if after_update:
            win.root.after_idle(win.bring_to_front)
            after_update = False
        win.mainloop()
        if not win.restart_requested:
            break
        state = win.export_state()
        del win
        gc.collect()  # здесь, в главном потоке: объекты Tk старого окна удаляются безопасно
