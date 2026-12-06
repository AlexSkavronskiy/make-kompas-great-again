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

THEME_CYCLE = ("system", "light", "dark")
THEME_LABEL = {"system": "как в Windows", "light": "светлая", "dark": "тёмная"}
_STATE_PILL = {AVAILABLE: "Card.PillMuted.TLabel", INSTALLED: "Card.PillOk.TLabel",
               UPDATE: "Card.PillAccent.TLabel", LOCAL: "Card.PillMuted.TLabel"}
_KIND_TEXT = {"app": "приложение с окном", "macro": "макрос (один запуск)", "library": "библиотека для других модов"}
_PAGES = (("catalog", "Каталог", None), ("installed", "Установленные", None), ("history", "История изменений", "undo"),
          ("log", "Журнал", "view"))


def describe_catalog_error(e: BaseException) -> str:
    """Понятное объяснение, почему не загрузился каталог."""
    if isinstance(e, urllib.error.HTTPError):
        return f"Сервер каталога ответил ошибкой {e.code}."
    if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return "Нет доступа к каталогу. Проверьте подключение к интернету."
    if isinstance(e, RegistryError):
        return f"Каталог повреждён: {e}"
    return f"{type(e).__name__}: {e}"


class HubWindow(WindowBase):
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

    def _build_mods_page(self, parent: tk.Misc) -> ttk.Frame:
        t, p = self.theme, self.theme.palette
        page = ttk.Frame(parent)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)

        head = ttk.Frame(page)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, t.pad))
        head.columnconfigure(1, weight=1)
        self._title = ttk.Label(head, text="Каталог", style="Title.TLabel")
        self._title.grid(row=0, column=0, sticky="w")
        self.search_var = tk.StringVar()
        ttk.Label(head, text=self.label("Поиск", "search"), style="Muted.TLabel").grid(
            row=0, column=2, sticky="e", padx=(0, t.pad_small))
        self.search_entry = ttk.Entry(head, textvariable=self.search_var, width=22)
        self.search_entry.grid(row=0, column=3, sticky="e", padx=(0, t.pad_small))
        self.search_entry.bind("<KeyRelease>", lambda _e: self._render_list())
        self._file_btn = ttk.Button(head, text=self.label("Из файла…", "add"), command=self._install_from_file)
        self._file_btn.grid(row=0, column=4, padx=(0, t.pad_small))
        self._folder_btn = ttk.Button(head, text="Папка модов", style="Ghost.TButton", command=self._open_mods_dir)
        self._folder_btn.grid(row=0, column=5)
        self._buttons += [self._file_btn, self._folder_btn]

        # список
        list_card = t.card(page)
        list_card.grid(row=1, column=0, sticky="nsew", padx=(0, t.pad))
        list_card.columnconfigure(0, weight=1)
        list_card.rowconfigure(0, weight=1)
        # колонка #0 только под значок мода (T09); у строк нет вложенности, поэтому без места под треугольник
        ttk.Style(self.root).layout("Mods.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
            ("Treeitem.image", {"side": "left", "sticky": ""}), ("Treeitem.text", {"sticky": "nswe"})]})])
        self.tree = ttk.Treeview(list_card, columns=("name", "version", "state"), show="tree headings",
                                 selectmode="browse", style="Mods.Treeview")
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=t.px(32), minwidth=t.px(32), stretch=False, anchor="center")
        for col, title, width, stretch in (("name", "МОД", 200, True), ("version", "ВЕРСИЯ", 110, False),
                                           ("state", "СОСТОЯНИЕ", 160, False)):
            self.tree.heading(col, text=title, anchor="w")
            self.tree.column(col, width=t.px(width), stretch=stretch)
        self.tree.tag_configure(UPDATE, foreground=p.accent)
        self.tree.tag_configure(LOCAL, foreground=p.muted)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(list_card, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())

        # состояние «пусто»: показывается вместо списка
        self.empty = ttk.Frame(list_card, style="CardInner.TFrame")
        self.empty.columnconfigure(0, weight=1)
        self.empty_title = ttk.Label(self.empty, style="Card.Heading.TLabel", anchor="center", justify="center")
        self.empty_title.grid(row=0, column=0, pady=(t.px(70), t.pad_small))
        self.empty_text = ttk.Label(self.empty, style="Card.Muted.TLabel", anchor="center", justify="center",
                                    wraplength=t.px(420))
        self.empty_text.grid(row=1, column=0)
        self.empty_btn = ttk.Button(self.empty, text=self.label("Повторить", "refresh"), style="Card.TButton",
                                    command=self.refresh_catalog)
        self.empty_btn.grid(row=2, column=0, pady=(t.pad, 0))
        self.empty.grid(row=0, column=0, columnspan=2, sticky="nsew")

        # карточка выбранного мода
        details_card = t.card(page)
        details_card.grid(row=1, column=1, sticky="ns")
        self._build_details(details_card)
        return page

    def _build_details(self, card: ttk.Frame) -> None:
        t = self.theme
        width = t.px(310)
        self.d_placeholder = ttk.Label(card, text="Выберите мод слева, чтобы увидеть подробности",
                                       style="Card.Muted.TLabel", wraplength=width, justify="left")
        self.d_placeholder.grid(row=0, column=0, sticky="nw")
        box = ttk.Frame(card, style="CardInner.TFrame", width=width)
        self.d_box = box
        box.grid(row=0, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        self.d_name = ttk.Label(box, style="Card.Heading.TLabel", wraplength=width, justify="left")
        self.d_name.grid(row=0, column=0, sticky="w")
        self.d_state = ttk.Label(box, style="Card.PillMuted.TLabel")
        self.d_state.grid(row=1, column=0, sticky="w", pady=(t.pad_small, t.pad_small))
        actions = ttk.Frame(box, style="CardInner.TFrame")
        actions.grid(row=2, column=0, sticky="ew", pady=(0, t.pad_small))
        self.d_desc = ttk.Label(box, style="Card.TLabel", wraplength=width, justify="left")
        self.d_desc.grid(row=3, column=0, sticky="w", pady=(0, t.pad_small))
        meta = ttk.Frame(box, style="CardInner.TFrame")
        meta.grid(row=4, column=0, sticky="ew")
        meta.columnconfigure(1, weight=1)
        self.d_meta: dict[str, ttk.Label] = {}
        for i, (key, title) in enumerate((("version", "Версия"), ("author", "Автор"), ("license", "Лицензия"),
                                          ("kind", "Тип"), ("kompas", "Проверен на"), ("tags", "Теги"))):
            ttk.Label(meta, text=title, style="Card.Muted.TLabel").grid(row=i, column=0, sticky="nw", pady=1)
            value = ttk.Label(meta, style="Card.TLabel", wraplength=t.px(200), justify="left")
            value.grid(row=i, column=1, sticky="w", padx=(t.pad, 0), pady=1)
            self.d_meta[key] = value
        self.d_compat = ttk.Label(box, style="Card.Muted.TLabel", wraplength=width, justify="left")
        self.d_compat.grid(row=5, column=0, sticky="w", pady=(t.pad_small, 0))
        self.install_btn = ttk.Button(actions, text="Установить", style="Card.Primary.TButton",
                                      command=self._install_selected)
        self.run_btn = ttk.Button(actions, text=self.label("Запустить", "play"), style="Card.TButton",
                                  command=self._run_selected)
        self.remove_btn = ttk.Button(actions, text="Удалить", style="Card.Ghost.TButton", command=self._uninstall_selected)
        self.install_btn.pack(side="left")
        self.run_btn.pack(side="left", padx=(t.pad_small, 0))
        self.remove_btn.pack(side="left", padx=(t.pad_small, 0))
        ttk.Label(box, style="Card.Small.Muted.TLabel", wraplength=width, justify="left",
                  text="Моды выполняют код на вашем компьютере: ставьте только проверенные.").grid(
            row=6, column=0, sticky="w", pady=(t.pad_small, 0))

    def _build_history_page(self, parent: tk.Misc) -> ttk.Frame:
        t = self.theme
        page = ttk.Frame(parent)
        page.columnconfigure(0, weight=1)
        page.columnconfigure(1, weight=1)          # карточка файлов тоже растёт с окном: пути и размеры длинные
        page.rowconfigure(1, weight=1)
        head = ttk.Frame(page)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, t.pad))
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text="История изменений", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(head, text="Каждая запись это одна операция мода над вашими файлами. «Отменить» сначала "
                             "покажет, что вернётся.", style="Small.Muted.TLabel", wraplength=t.px(780),
                  justify="left").grid(
            row=1, column=0, sticky="w")
        card = t.card(page)
        card.grid(row=1, column=0, sticky="nsew", padx=(0, t.pad))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        # ширины столбцов как у списка модов (470 px вместе): страница не шире страницы каталога (маленькие экраны)
        self.history_tree = ttk.Treeview(card, columns=("when", "mod", "title", "status", "files"), show="headings",
                                         selectmode="browse")
        for col, title, width, stretch in (("when", "КОГДА", 130, False), ("mod", "МОД", 75, True),
                                           ("title", "ОПЕРАЦИЯ", 110, True), ("status", "СОСТОЯНИЕ", 80, True),
                                           ("files", "ФАЙЛОВ", 75, False)):
            self.history_tree.heading(col, text=title, anchor="w")
            self.history_tree.column(col, width=t.px(width), stretch=stretch)
        self.history_tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.history_tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.history_tree.configure(yscrollcommand=sb.set)
        self.history_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_history_select())
        self.history_empty = ttk.Label(card, text="Моды пока ничего не меняли в ваших файлах.", style="Card.Muted.TLabel")
        self.history_empty.grid(row=0, column=0, columnspan=2)
        details = t.card(page)
        details.grid(row=1, column=1, sticky="nsew")
        self._build_history_details(details)
        bar = ttk.Frame(page, padding=(0, t.pad, 0, 0))
        bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.undo_btn = ttk.Button(bar, text=self.label("Отменить выбранное", "undo"), style="Primary.TButton",
                                   command=self._undo_selected)
        self.undo_btn.pack(side="left")
        refresh = ttk.Button(bar, text=self.label("Обновить", "refresh"), style="Ghost.TButton",
                             command=self.refresh_history)
        refresh.pack(side="left", padx=(t.pad_small, 0))
        return page

    def _build_history_details(self, card: ttk.Frame) -> None:
        """Карточка выбранной записи истории: операция, мод, время и таблица «Файл / Действие / Размер»."""
        t, p = self.theme, self.theme.palette
        width = t.px(330)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.h_placeholder = ttk.Label(card, text="Выберите запись слева, чтобы увидеть, какие файлы она изменила",
                                       style="Card.Muted.TLabel", wraplength=width, justify="left")
        self.h_placeholder.grid(row=0, column=0, sticky="nw")
        box = ttk.Frame(card, style="CardInner.TFrame", width=width)
        self.h_box = box
        box.grid(row=0, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(4, weight=1)
        self.h_title = ttk.Label(box, style="Card.Heading.TLabel", wraplength=width, justify="left")
        self.h_title.grid(row=0, column=0, sticky="w")
        self.h_meta = ttk.Label(box, style="Card.Muted.TLabel", wraplength=width, justify="left")
        self.h_meta.grid(row=1, column=0, sticky="w", pady=(t.pad_small // 2, 0))
        self.h_state = ttk.Label(box, style="Card.PillMuted.TLabel")
        self.h_state.grid(row=2, column=0, sticky="w", pady=(t.pad_small, t.pad_small))
        self.h_warn = ttk.Label(box, style="Card.PillError.TLabel", wraplength=width - t.px(24), justify="left")
        self.h_warn.grid(row=3, column=0, sticky="ew", pady=(0, t.pad_small))
        self.h_warn.grid_remove()
        files = ttk.Frame(box, style="CardInner.TFrame")
        files.grid(row=4, column=0, sticky="nsew")
        files.columnconfigure(0, weight=1)
        files.rowconfigure(0, weight=1)
        self.h_files = ttk.Treeview(files, columns=("file", "action", "size"), show="headings", selectmode="browse",
                                    height=5)
        for col, title, w, stretch in (("file", "ФАЙЛ", 130, True), ("action", "ДЕЙСТВИЕ", 80, False),
                                       ("size", "РАЗМЕР", 120, False)):
            self.h_files.heading(col, text=title, anchor="w")
            self.h_files.column(col, width=t.px(w), stretch=stretch)
        self.h_files.tag_configure("changed", foreground=p.error)
        self.h_files.grid(row=0, column=0, sticky="nsew")
        fsb = ttk.Scrollbar(files, orient="vertical", command=self.h_files.yview)
        fsb.grid(row=0, column=1, sticky="ns")
        self.h_files.configure(yscrollcommand=fsb.set)
        self.h_files.bind("<<TreeviewSelect>>", lambda _e: self._show_history_file())
        self.h_files.bind("<Configure>", lambda _e: self._fit_history_names(), add="+")
        self.h_path = ttk.Label(box, style="Card.Small.Muted.TLabel", wraplength=width, justify="left")
        self.h_path.grid(row=5, column=0, sticky="w", pady=(t.pad_small, 0))
        self.h_box.grid_remove()
        self._history_files: tuple = ()

    def _build_log_page(self, parent: tk.Misc) -> ttk.Frame:
        """Шапка страницы «Журнал»: где лежат файлы журнала и кнопка открыть их папку (журнал сам ниже)."""
        t = self.theme
        page = ttk.Frame(parent, padding=(0, t.pad, t.pad, 0))
        page.columnconfigure(0, weight=1)
        ttk.Label(page, text="Журнал", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        if self.log_file is not None:
            where = (f"Действия хаба и вывод запущенных модов. Копия пишется в файлы {visible_path(self.log_file.directory)} "
                     "(hub-<дата>.log, не больше 5 файлов по 1 МБ, старые удаляются сами).")
        else:
            where = "Действия хаба и вывод запущенных модов. Запись журнала в файл в этом окне отключена."
        self.log_hint = ttk.Label(page, text=where, style="Small.Muted.TLabel", wraplength=t.px(640), justify="left")
        self.log_hint.grid(row=1, column=0, sticky="w")
        self.log_dir_btn = ttk.Button(page, text="Открыть папку журналов", style="Ghost.TButton",
                                      command=self._open_log_dir)
        self.log_dir_btn.grid(row=0, column=1, rowspan=2, sticky="e")
        if self.log_file is None:
            self.log_dir_btn.state(["disabled"])
        return page

    # =========================== страницы и данные ====================================================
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

    def log(self, text: str, tag: str = "") -> None:
        """Строка в журнал окна и (если включено) в файл журнала хаба. Можно вызывать из любого потока."""
        super().log(text, tag)
        if self.log_file is not None:
            self.log_file.write(text)

    def _open_log_dir(self) -> None:
        if self.log_file is None:
            return
        folder = self.log_file.directory
        try:
            folder.mkdir(parents=True, exist_ok=True)      # папка журналов самой программы
        except OSError as e:
            self.log(f"Папка журналов недоступна: {e}", tag="error")
            return
        shown = visible_path(folder)                       # Python из Store: настоящая папка в Packages\...\LocalCache
        if hasattr(os, "startfile"):
            os.startfile(shown)  # noqa: S606  (папка журналов самого MKGA)
        else:
            self.log(f"Папка журналов: {shown}", tag="muted")

    def refresh_rows(self) -> None:
        self.rows = build_rows(merge_entries(self.entries, list(self._bundled.values())), list_installed(self.mods_dir))
        self._render_list()

    def _visible_rows(self) -> list[ModRow]:
        return filter_rows(self.rows, self.search_var.get(), only_installed=self._page == "installed")

    def _render_list(self) -> None:
        rows = self._visible_rows()
        self.tree.delete(*self.tree.get_children())
        for r in rows:
            icon = self.icon_photo(self._row_icon(r), self.theme.px(20))
            self.tree.insert("", "end", iid=r.id, tags=(r.state,), image=icon or "",
                             values=(r.name, stage_label(r.version_text) if r.version_text else "", r.state_label))
        if self._selected in {r.id for r in rows}:
            self.tree.selection_set(self._selected)
        else:
            self._selected = None
        title, text, retry = self._empty_state(rows)
        if rows:
            self.empty.grid_remove()
        else:
            self.empty_title.configure(text=title)
            self.empty_text.configure(text=text)
            self.empty_btn.grid() if retry else self.empty_btn.grid_remove()
            self.empty.grid()
            self.empty.tkraise()
        self._show_details()

    def _empty_state(self, rows: list[ModRow]) -> tuple[str, str, bool]:
        if rows:
            return "", "", False
        if self.search_var.get().strip():
            return "Ничего не найдено", "Попробуйте изменить запрос.", False
        if self._page == "installed":
            return ("Установленных модов пока нет",
                    "Откройте «Каталог» или установите мод из файла.", False)
        if self.catalog_error:
            return "Не удалось загрузить каталог", self.catalog_error, True
        if not self.catalog_loaded:
            return "Загрузка каталога…", "Подождите несколько секунд.", False
        return ("В каталоге пока нет модов",
                "Каталог читается из репозитория проекта на GitHub. Свой мод можно установить из файла "
                "(кнопка «Из файла…» выше).", False)

    def _current_row(self) -> ModRow | None:
        return next((r for r in self.rows if r.id == self._selected), None)

    def _on_select(self) -> None:
        sel = self.tree.selection()
        self._selected = sel[0] if sel else None
        self._show_details()

    def _show_details(self) -> None:
        row = self._current_row()
        if row is None:
            self.d_box.grid_remove()
            self.d_placeholder.grid()
            return
        self.d_placeholder.grid_remove()
        self.d_box.grid()
        m = row.manifest
        icon = self.icon_photo(self._row_icon(row), self.theme.px(40))
        self.d_name.configure(text=row.name, image=icon or "", compound="left")
        self.d_state.configure(text=row.state_label if row.state != UPDATE
                               else f"Есть обновление: {row.latest_tag}", style=_STATE_PILL[row.state])
        self.d_desc.configure(text=row.description)
        self.d_meta["version"].configure(text=stage_label(row.installed_version or (row.latest_tag or "—").lstrip("vV")))
        self.d_meta["author"].configure(text=m.author if m else "—")
        self.d_meta["license"].configure(text=m.license if m else "—")
        self.d_meta["kind"].configure(text=_KIND_TEXT.get(m.kind, m.kind) if m else "—")
        self.d_meta["kompas"].configure(
            text=", ".join(f"v{v}" for v in m.kompas_versions) if m and m.kompas_versions else "не указано")
        self.d_meta["tags"].configure(text=", ".join(row.tags) or "—")
        self.d_compat.configure(text=self._compat_text(row))
        busy = self._busy > 0
        self.install_btn.configure(text="Обновить" if row.state == UPDATE else "Установить")
        self._set_enabled(self.install_btn, row.can_install and not busy)
        self._set_enabled(self.run_btn, row.is_installed and not busy)
        self._set_enabled(self.remove_btn, row.is_installed and not busy)
        if row.can_install:
            self.install_btn.pack(side="left", before=self.run_btn)
        else:
            self.install_btn.pack_forget()

    def _row_icon(self, row: ModRow) -> mod_icon.IconChoice:
        """Значок мода в списке и карточке: из папки установленного мода, из архива поставки или цветная метка."""
        key = (row.id, row.version_text, row.is_installed)
        choice = self._row_icons.get(key)
        if choice is None:
            bundle = self._bundled.get(row.id)
            if row.is_installed:
                choice = mod_icon.choose_icon(self.mods_dir / row.id, row.id)
            elif bundle is not None:
                choice = mod_icon.choose_from_zip(bundle.path, row.id)
            else:
                choice = mod_icon.IconChoice(mod_icon.BADGE, row.id)
            self._row_icons[key] = choice
        return choice

    @staticmethod
    def _set_enabled(button: ttk.Button, enabled: bool) -> None:
        button.state(["!disabled"] if enabled else ["disabled"])

    def _compat_text(self, row: ModRow) -> str:
        if row.manifest is None:
            return "Совместимость с вашим КОМПАСом станет известна после установки."
        if self.kompas_version is None:
            return "Нажмите «Проверить» слева, чтобы узнать, подходит ли мод вашему КОМПАСу." + self._requires_note(row)
        verdict = check_version(self.kompas_version, row.manifest.kompas_versions)
        prefix = {OK: "✓ ", REFUSE: "✗ "}.get(verdict.level, "! ")
        return prefix + verdict.message + self._requires_note(row)

    @staticmethod
    def _requires_note(row: ModRow) -> str:
        missing = missing_requirements(row.manifest) if row.manifest else []
        if not missing:
            return ""
        return ("\n✗ Мод требует пакеты, которых нет в собранной версии: " + ", ".join(missing)
                + ". Запуск из исходников возможен, если поставить их самому.")

    def on_kompas(self, version: tuple | None) -> None:
        self.kompas_version = version
        self._show_details()

    def on_busy_changed(self, busy: bool) -> None:
        self._show_details()
        self._update_history_buttons()
        if not busy:  # после любого действия (установка, откат) обновляем списки
            self.refresh_rows()
            if self._page == "history":
                self.refresh_history()

    # =========================== каталог ==============================================================
    def refresh_catalog(self) -> None:
        """Загрузить каталог в фоне (без блокировки окна и без «занятости»)."""
        self.set_status("Загрузка каталога…")
        if self.catalog_error or not self.catalog_loaded:
            self.catalog_error = ""
            self._render_list()

        def work() -> None:
            try:
                self.post("catalog", self._loader(self.registry), "")
            except Exception as e:  # noqa: BLE001  любая сетевая/файловая ошибка показывается в окне
                self.post("catalog", None, describe_catalog_error(e))

        threading.Thread(target=work, daemon=True).start()

    def _on_catalog(self, entries: list[RegistryEntry] | None, error: str) -> None:
        self.catalog_loaded = True
        if entries is not None:
            self.entries, self.catalog_error = entries, ""
            self.set_status(f"Каталог загружен: модов {len(entries)}")
        else:
            self.catalog_error = error
            self.log(error, tag="error")
            self.set_status("Каталог недоступен")
        self.refresh_rows()
        self._offer_mod_updates()

    # =========================== действия над модами ==================================================
    def _friendly(self, fn: Callable[[ModContext], None]) -> Callable[[ModContext], None]:
        def run(ctx: ModContext) -> None:
            try:
                fn(ctx)
            except (InstallError, ManifestError, RegistryError, OSError) as e:
                ctx.log(f"Ошибка: {describe_catalog_error(e) if isinstance(e, urllib.error.URLError) else e}", tag="error")
        return run

    def _install_selected(self) -> None:
        row = self._current_row()
        if row is None or not row.can_install or self._busy:
            return
        entry, verb = row.entry, "Обновить" if row.state == UPDATE else "Установить"

        def work(ctx: ModContext) -> None:
            # план без побочных эффектов, затем вопрос; ничего не скачивается и не пишется до «Да»
            plan = self._plan_entry(entry)
            if not self.ask(f"{verb} «{entry.name}» {stage_label(entry.tag)}?\n\n{plan_text(plan)}",
                            question=f"{verb}?"):
                ctx.log(f"Установка «{entry.name}» отменена: ничего не изменено.", tag="muted")
                return
            self._install_entry(ctx, entry)

        self.run_in_background(self._friendly(work), "Установка")

    def _plan_entry(self, entry: RegistryEntry) -> list[PlannedChange]:
        """Что будет сделано при установке записи каталога (без побочных эффектов; мод из поставки читается из zip)."""
        bundle = self._bundled.get(entry.id) if entry.repo == BUNDLED_REPO else None
        if bundle is not None:
            return plan_install(bundle.path, self.mods_dir, expected_id=entry.id)
        return plan_install_entry(entry, self.mods_dir)

    def _install_entry(self, ctx: ModContext, entry: RegistryEntry) -> None:
        """Установить или обновить мод из каталога или из поставки (рабочий поток). Данные мода (`data/<id>`) не затрагиваются."""
        bundle = self._bundled.get(entry.id) if entry.repo == BUNDLED_REPO else None
        if bundle is not None:
            ctx.log(f"Ставлю «{entry.name}» {entry.tag} из поставки (без сети) и проверяю хеш…", tag="muted")
            manifest = self._zip_installer(bundle.path, self.mods_dir, expected_id=entry.id, expected_sha256=entry.sha256)
        else:
            ctx.log(f"Скачиваю «{entry.name}» {entry.tag} и проверяю хеш…", tag="muted")
            manifest = self._installer(entry, self.mods_dir)
        ctx.log(f"Установлено: {manifest.name} {manifest.version}", tag="ok")

    def _offer_mod_updates(self) -> None:
        """После загрузки каталога: если у установленных модов есть новые версии, предложить обновить их все сразу.

        Не чаще раза за запуск; отказ запоминается для этого набора версий (напоминать будет только карточка мода).
        Работает только в рабочем хабе (`update_ops` задан): тесты и снимки окон тихие.
        """
        if self._update_ops is None or self._mods_offered or self._busy:
            return
        due = [r for r in self.rows if r.state == UPDATE and r.is_installed and r.entry is not None]
        if not due:
            return
        self._mods_offered = True
        signature = ";".join(f"{r.id}={r.latest_tag}" for r in due)
        listing = "\n".join(f"  • {r.name}: {r.installed_version} → {(r.latest_tag or '').lstrip('vV')}" for r in due)
        if self.ctx.settings.get("mods_update_declined") == signature:
            self.log("Есть новые версии модов (обновить: кнопка «Обновить» в карточке мода):\n" + listing, tag="muted")
            return
        try:   # план: какие папки заменятся (без побочных эффектов, архивы поставки только читаются)
            plan = plan_text([c for r in due for c in self._plan_entry(r.entry)])
        except (InstallError, OSError) as e:
            plan = f"План составить не удалось: {e}"
        if not messagebox.askyesno("Обновление модов", f"Есть новые версии установленных модов:\n\n{listing}\n\n{plan}\n\n"
                                   "Обновить сейчас? Ваши данные мода (настройки, свои детали, имена) не затрагиваются; "
                                   "закройте окна этих модов.", parent=self.root):
            self.ctx.settings.set("mods_update_declined", signature)
            return
        entries = [r.entry for r in due]

        def work(ctx: ModContext) -> None:
            for entry in entries:
                self._install_entry(ctx, entry)

        self.run_in_background(self._friendly(work), "Обновление модов")

    def _install_from_file(self) -> None:
        if self._busy:
            return
        path = filedialog.askopenfilename(parent=self.root, title="Выберите архив мода",
                                          filetypes=[("Архив мода (*.zip)", "*.zip")])
        if not path:
            return

        def work(ctx: ModContext) -> None:
            # архив сначала только читается (проверки и план), установка лишь после «Да»
            plan = plan_install(path, self.mods_dir)
            if not self.ask("Мод выполняет код на вашем компьютере, а этот архив не проверялся каталогом.\n"
                            f"Устанавливайте только то, чему доверяете.\n\n{plan_text(plan)}", question="Установить?"):
                ctx.log("Установка из файла отменена: ничего не изменено.", tag="muted")
                return
            manifest = self._zip_installer(path, self.mods_dir)
            ctx.log(f"Установлено из файла: {manifest.name} {manifest.version}", tag="ok")

        self.run_in_background(self._friendly(work), "Установка из файла")

    def _uninstall_selected(self) -> None:
        row = self._current_row()
        if row is None or not row.is_installed or self._busy:
            return

        def work(ctx: ModContext) -> None:
            plan = plan_uninstall(row.id, self.mods_dir)
            if not self.ask(f"Удалить мод «{row.name}»?\n\n{plan_text(plan)}\n\nНастройки мода сохранятся, "
                            "его можно будет установить снова.", question="Удалить?"):
                ctx.log(f"Удаление «{row.name}» отменено: ничего не изменено.", tag="muted")
                return
            removed = self._remover(row.id, self.mods_dir)
            ctx.log(f"Удалено: {row.name}" if removed else f"Мод {row.name} не найден", tag="ok" if removed else "muted")

        self.run_in_background(self._friendly(work), "Удаление")

    def _run_selected(self) -> None:
        row = self._current_row()
        if row is None or not row.is_installed or self._busy:
            return
        mod_id = row.id
        missing = missing_requirements(row.manifest)
        if missing:
            self.log(f"Мод «{row.name}» не запущен: ему нужны пакеты, которых нет в собранной версии "
                     f"({', '.join(missing)}).", tag="error")
            return
        self.log(f"Запускаю «{row.name}» отдельным процессом…", tag="muted")
        try:
            self._launcher(self.mods_dir, mod_id,
                           on_line=lambda line: self.log(f"[{mod_id}] {line}"),
                           on_exit=lambda code: self.post("mod_exit", mod_id, code))
        except OSError as e:
            self.log(f"Не удалось запустить мод: {e}", tag="error")

    def _on_mod_exit(self, mod_id: str, code: int) -> None:
        if code == 0:
            self.log(f"[{mod_id}] завершён", tag="muted")
        else:
            self.log(f"[{mod_id}] завершился с ошибкой (код {code}). Хаб и другие моды не затронуты.", tag="error")

    def _open_mods_dir(self) -> None:
        self.mods_dir.mkdir(parents=True, exist_ok=True)
        shown = visible_path(self.mods_dir)
        if hasattr(os, "startfile"):
            os.startfile(shown)  # noqa: S606  (папка модов самого MKGA)
        else:
            self.log(f"Папка модов: {shown}", tag="muted")

    # =========================== история и откат ======================================================
    def refresh_history(self) -> None:
        selected = self.history_tree.selection()
        self.history = history_rows(self.ctx.backups)
        self._history_checks.clear()                      # после отката или новой записи проверить заново
        self.history_tree.delete(*self.history_tree.get_children())
        for h in self.history:
            self.history_tree.insert("", "end", iid=h.id, values=(h.when, h.mod_id, h.title, h.status_label, h.files))
        if self.history:
            self.history_empty.grid_remove()
        else:
            self.history_empty.grid()
        if selected and self.history_tree.exists(selected[0]):
            self.history_tree.selection_set(selected[0])
        self._on_history_select()

    def _selected_history(self) -> HistoryRow | None:
        sel = self.history_tree.selection()
        return next((h for h in self.history if sel and h.id == sel[0]), None)

    def _update_history_buttons(self) -> None:
        row = self._selected_history()
        self._set_enabled(self.undo_btn, bool(row and row.can_undo) and not self._busy)

    def _on_history_select(self) -> None:
        """Показать файлы выбранной записи; размеры «после» и правки после операции проверяются в фоне."""
        self._update_history_buttons()
        row = self._selected_history()
        self._show_history_details(self._history_checks.get(row.id, row) if row else None)
        if row is None or not row.can_undo or row.id in self._history_checks:
            return
        store = self.ctx.backups

        def work() -> None:      # хеши файлов: не в главном потоке; виджеты не трогаем, только post
            try:
                self.post("history_checked", check_history_row(store, row))
            except Exception as e:  # noqa: BLE001  проверка необязательна, хаб не должен падать
                self.log(f"Не удалось проверить файлы записи: {type(e).__name__}: {e}", tag="muted")

        threading.Thread(target=work, daemon=True).start()

    def _on_history_checked(self, row: HistoryRow) -> None:
        self._history_checks[row.id] = row
        current = self._selected_history()
        if current is not None and current.id == row.id:
            self._show_history_details(row)

    def _show_history_details(self, row: HistoryRow | None) -> None:
        if row is None:
            self.h_box.grid_remove()
            self.h_placeholder.grid()
            return
        self.h_placeholder.grid_remove()
        self.h_box.grid()
        self.h_title.configure(text=row.title)
        self.h_meta.configure(text=f"Мод: {row.mod_id}\nКогда: {row.when}\nФайлов: {row.files}")
        self.h_state.configure(text=row.status_label, style="Card.PillOk.TLabel" if row.can_undo else "Card.PillMuted.TLabel")
        conflicts = row.conflicts
        if conflicts:
            self.h_warn.configure(text="Изменены после операции: " + ", ".join(c.name for c in conflicts[:5])
                                  + (f" и ещё {len(conflicts) - 5}" if len(conflicts) > 5 else "")
                                  + ". Откат спросит отдельно, затирать ли эти правки.")
            self.h_warn.grid()
        else:
            self.h_warn.grid_remove()
        self.h_files.delete(*self.h_files.get_children())
        for i, c in enumerate(row.changes):
            self.h_files.insert("", "end", iid=str(i), values=(c.name, c.action_label, c.size_text),
                                tags=("changed",) if c.changed_after else ())
        self._history_files = row.changes
        self._fit_history_names()
        self._show_history_file()

    def _fit_history_names(self) -> None:
        """Имена файлов в столбце «Файл» сокращаются серединой, расширение видно всегда (`fit_middle`).

        Иначе таблица обрезает конец имени, и «Деталь.m3d» не отличить от «Деталь.mkga.json». Полное имя и путь
        показываются под таблицей при выборе строки.
        """
        changes = self._history_files
        if not changes:
            return
        fnt = font.nametofont("TkDefaultFont")
        pad = self.theme.px(14)
        # «Размер» по самому длинному тексту («335,2 КБ → 335,2 КБ»), иначе правый край обрезался (06.12.2026)
        size_w = max([fnt.measure(c.size_text) for c in changes] + [fnt.measure("РАЗМЕР")]) + pad
        if int(self.h_files.column("size", "width")) != size_w:
            self.h_files.column("size", width=size_w, minwidth=size_w)
        tree_w = self.h_files.winfo_width()
        file_w = (tree_w - size_w - int(self.h_files.column("action", "width")) if tree_w > 1
                  else int(self.h_files.column("file", "width")))   # столбец «Файл» тянется: ширина ещё не пересчитана
        room = max(file_w - pad, self.theme.px(110))     # узкое окно (до раскладки, тесты CI): не короче ~12 знаков
        fits = lambda text: fnt.measure(text) <= room  # noqa: E731
        for i, c in enumerate(changes):
            iid = str(i)
            if self.h_files.exists(iid):
                self.h_files.set(iid, "file", fit_middle(c.name, fits))

    def _show_history_file(self) -> None:
        """Под таблицей: полный путь выбранного файла (или подсказка). Содержимое файлов не показывается."""
        changes = self._history_files
        sel = self.h_files.selection()
        if sel and int(sel[0]) < len(changes):
            c = changes[int(sel[0])]
            self.h_path.configure(text=f"{c.path}" + ("\nИзменён после операции." if c.changed_after else ""))
        elif changes:
            self.h_path.configure(text="Выберите файл, чтобы увидеть полный путь.")
        else:
            self.h_path.configure(text="В записи нет файлов.")

    def _undo_selected(self) -> None:
        row = self._selected_history()
        if row is None or not row.can_undo or self._busy:
            return

        def work(ctx: ModContext) -> None:
            store = ctx.backups
            checked = check_history_row(store, row)              # что вернётся и что менялось после операции
            if not self.ask(undo_plan_text(checked), question="Вернуть файлы?"):
                ctx.log("Откат отменён: файлы остались как есть.", tag="muted")
                return
            report = store.undo(row.id)                          # защита от чужих правок: без force
            if not report.ok:
                names = ", ".join(Path(p).name for p in report.conflicts)
                if not self.ask(f"Эти файлы изменены после операции: {names}.\nЕсли откатить, ваши правки "
                                "в них будут потеряны.", question="Откатить всё равно?"):
                    ctx.log("Откат отменён: файлы остались как есть.", tag="muted")
                    return
                report = store.undo(row.id, force=True)          # только после явного второго согласия
            ctx.log(f"Откат выполнен, возвращено файлов: {len(report.restored)}", tag="ok")

        self.run_in_background(self._friendly(work), "Откат")

    # =========================== меню КОМПАС ==========================================================
    def _kompas_menu(self) -> None:
        """Добавить или убрать пункты MKGA в меню КОМПАС («Приложения → Утилиты»). Работает только при закрытом КОМПАС."""
        from .. import kompas_menu as km
        entries: list = []
        try:
            state = km.status()
            for ver in km.versions_without_config():
                self.log(f"КОМПАС {ver}: файла настроек ещё нет (свежая установка). Запустите КОМПАС и закройте его один раз, "
                         "затем повторите: пункты для этой версии добавятся.", tag="muted")
            if not state:
                self.log("Файл настроек КОМПАС не найден: пункты меню добавить нельзя.", tag="error")
                return
            present = sum(state.values())
            text = ("Пункты MKGA в меню КОМПАС (Приложения → Утилиты) позволят открыть хаб и моды прямо из КОМПАС.\n"
                    "Для этого меняется файл настроек КОМПАС: КОМПАС должен быть закрыт, изменение можно откатить "
                    "(страница «История изменений»).\n\n"
                    + (f"Сейчас пунктов MKGA: {present}.\n\n" if present else "")
                    + "Да: добавить или обновить пункты.\nНет: убрать пункты MKGA.\nОтмена: ничего не менять.")
            answer = messagebox.askyesnocancel("Пункты в меню КОМПАС", text, parent=self.root)
            if answer is None:
                return
            if answer:
                exe = km.find_exe()
                if exe is None:
                    self.log("Не нашёл MKGA.exe для пунктов меню (нужна собранная версия: python tools/build_exe.py).",
                             tag="error")
                    return
                entries = km.installed_entries(exe, self.mods_dir)
            reports = km.apply(entries, store=self.ctx.backups)
        except (km.MenuError, OSError) as e:
            self.log(f"Меню КОМПАС не изменено: {e}", tag="error")
            return
        for r in reports:
            self.log(f"КОМПАС {r.version}: пунктов MKGA было {r.before}, стало {r.after}" if r.changed
                     else f"КОМПАС {r.version}: без изменений", tag="ok" if r.changed else "muted")
        if entries and any(r.changed for r in reports):
            self.log("Откройте КОМПАС: пункты появятся в меню «Приложения → Утилиты».", tag="muted")
        self.refresh_history()

    # =========================== обновление хаба ======================================================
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
