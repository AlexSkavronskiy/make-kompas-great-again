"""Страницы хаба, пригодные для обычного окна и для вкладок (T10).

Здесь живёт содержимое страниц «Каталог/Установленные», «История изменений», «Журнал» и
«Настройки». Раньше оно было частью `HubWindow`; теперь это миксины, которые подключают и
старое окно хаба (`mkga.ui.hub.HubWindow`), и окно-браузер (`mkga.ui.browser.BrowserWindow`).

Миксины не создают окно: ожидается, что у `self` уже есть `root`, `page`, `theme`, `ctx`,
`mods_dir`, `registry`, `log()` и методы `WindowBase` (`post`, `ask`, `run_in_background`, ...).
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


def describe_catalog_error(e: BaseException) -> str:
    """Понятное объяснение, почему не загрузился каталог."""
    if isinstance(e, urllib.error.HTTPError):
        return f"Сервер каталога ответил ошибкой {e.code}."
    if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return "Нет доступа к каталогу. Проверьте подключение к интернету."
    if isinstance(e, RegistryError):
        return f"Каталог повреждён: {e}"
    return f"{type(e).__name__}: {e}"


class CatalogPageMixin:
    """Каталог/установленные моды, карточка мода, установка, запуск."""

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
        if self._live_widget("d_box"):
            self._show_details()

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
        if self._live_widget("tree"):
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
        missing = missing_requirements(row.manifest)
        if missing:
            self.log(f"Мод «{row.name}» не запущен: ему нужны пакеты, которых нет в собранной версии "
                     f"({', '.join(missing)}).", tag="error")
            return
        self._launch_row_mod(row)

    def _launch_row_mod(self, row: ModRow) -> None:
        """Запуск мода из карточки: в старом хабе отдельным процессом, в браузере вкладкой (переопределяется)."""
        mod_id = row.id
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


class HistoryPageMixin:
    """История изменений файлов и откат."""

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
        if not self._live_widget("history_tree"):
            return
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


class LogPageMixin:
    """Журнал хаба: шапка, папка файлов и общая строка журнала."""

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

    def log(self, text: str, tag: str = "") -> None:
        """Строка в журнал окна и (если включено) в файл журнала хаба. Можно вызывать из любого потока."""
        WindowBase.log(self, text, tag)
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


class SettingsPageMixin:
    """Настройки: тема, меню КОМПАС, папки программы."""

    def _kompas_menu(self) -> None:
        """Добавить или убрать пункт MKGA в меню КОМПАС. Работает только при закрытом КОМПАС."""
        from .. import kompas_menu as km
        entries: list = []
        try:
            state = km.status()
            for ver in km.versions_without_config():
                self.log(f"КОМПАС {ver}: файла настроек ещё нет (свежая установка). Запустите КОМПАС и закройте его один раз, "
                         "затем повторите: пункт для этой версии добавится.", tag="muted")
            if not state:
                self.log("Файл настроек КОМПАС не найден: пункт меню добавить нельзя.", tag="error")
                return
            present = sum(state.values())
            text = (f"Пункт «{km.HUB_TITLE}» в меню КОМПАС ({km.MENU_PLACE}) открывает хаб, а в нём все моды вкладками.\n"
                    "Для этого меняется файл настроек КОМПАС: КОМПАС должен быть закрыт, изменение можно откатить "
                    "(страница «История изменений»).\n\n"
                    + (f"Сейчас пунктов MKGA: {present}.\n\n" if present else "")
                    + "Да: добавить или обновить пункт.\nНет: убрать MKGA из меню КОМПАС.\nОтмена: ничего не менять.")
            answer = messagebox.askyesnocancel("MKGA в меню КОМПАС", text, parent=self.root)
            if answer is None:
                return
            if answer:
                exe = km.find_exe()
                if exe is None:
                    self.log("Не нашёл MKGA.exe для пункта меню (нужна собранная версия: python tools/build_exe.py).",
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
            self.log(f"Откройте КОМПАС: пункт «{km.HUB_TITLE}» появится в меню «{km.MENU_PLACE}».", tag="muted")
        if self._live_widget("history_tree"):
            self.refresh_history()

    # --- переход на один пункт меню (хаб 0.3.5) -----------------------------------------------------------------
    MENU_RETRY_MS = 120_000

    def _start_menu_migration(self) -> None:
        """В фоне заменить прежние пункты MKGA в меню КОМПАС (хаб и по пункту на мод) одним пунктом хаба.

        Только у собранной версии (из исходников меню не трогаем). Если КОМПАС запущен, файл менять нельзя: повторяем раз в
        две минуты, пока хаб открыт, и при следующих запусках.
        """
        import sys
        if not getattr(sys, "frozen", False) or os.environ.get("MKGA_NO_MENU_MIGRATION"):
            return
        self.register("menu_migrated", self._on_menu_migrated)
        from .. import kompas_menu as km
        store = self.ctx.backups

        def work() -> None:
            try:
                self.post("menu_migrated", km.migrate(store=store), "")
            except Exception as e:  # noqa: BLE001  (переход вспомогательный: хаб работает и без него)
                self.post("menu_migrated", None, f"{type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_menu_migrated(self, result, error: str) -> None:
        from .. import kompas_menu as km
        if error:
            self.log(f"Меню КОМПАС: не удалось заменить прежние пункты MKGA одним ({error}).", tag="muted")
            return
        for r in result.reports:
            if r.changed:
                self.log(f"Меню КОМПАС {r.version}: вместо {r.before} пунктов MKGA теперь один «{km.HUB_TITLE}» "
                         f"(«{km.MENU_PLACE}»); моды открываются в хабе вкладками.", tag="ok")
        if result.postponed:
            if not getattr(self, "_menu_postponed_logged", False):
                self._menu_postponed_logged = True
                self.log("Меню КОМПАС: прежние пункты MKGA заменятся одним пунктом хаба, когда КОМПАС будет закрыт.",
                         tag="muted")
            try:
                self.root.after(self.MENU_RETRY_MS, self._start_menu_migration)
            except tk.TclError:
                pass

    # --- удаление MKGA -------------------------------------------------------------------------------------------
    def _uninstall(self) -> None:
        """Удалить MKGA: пункт в меню КОМПАС, записи в ИИ-клиентах, затем (после закрытия хаба) папку программы."""
        from .. import kompas_menu as km
        from .. import uninstall as un
        plan = un.make_plan()
        if plan.menu_items and km.is_kompas_running():
            messagebox.showwarning("Удалить MKGA", "КОМПАС запущен. Закройте его (сохранив работу) и повторите: "
                                   "пункт MKGA в меню КОМПАС можно убрать только при закрытом КОМПАС.", parent=self.root)
            return
        if not messagebox.askyesno("Удалить MKGA", "Удалить MKGA с этого компьютера?\n\n" + un.describe(plan, with_data=False),
                                   icon="warning", parent=self.root):
            return
        with_data = bool(plan.data_dirs) and messagebox.askyesno(
            "Удалить MKGA", "Удалить и ваши данные MKGA: установленные моды, настройки, свои детали каталога, историю "
            "отката, ключи ИИ и входы GitHub/GitLab?\n\nПапки уйдут в корзину. «Нет»: данные останутся, при новой установке "
            "MKGA всё будет на месте.", default="no", parent=self.root)
        cleanup = un.remove_integrations(store=self.ctx.backups)
        for line in cleanup.done:
            self.log(line, tag="ok")
        for line in cleanup.errors:
            self.log(line, tag="error")
        if not cleanup.ok:
            self.log("Удаление остановлено: программа не удалена. Исправьте причину и повторите «Удалить MKGA…».",
                     tag="error")
            return
        if with_data:
            for line in un.remove_secrets():
                self.log(line, tag="muted")
        if plan.app_dir is None and not with_data:
            self.log("MKGA убран из КОМПАС и ИИ-клиентов. Запуск из исходников: папку с кодом удалите сами.", tag="ok")
            return
        try:
            log_path = un.schedule_removal(plan.app_dir, plan.data_dirs if with_data else [])
        except un.UninstallError as e:
            self.log(f"Удаление программы не запущено: {e}", tag="error")
            return
        self.log(f"Хаб закрывается, затем папки MKGA уйдут в корзину (журнал: {log_path}).", tag="ok")
        self._quit_hub()

    def _quit_hub(self) -> None:
        app = getattr(self, "app", None)
        if app is not None and hasattr(app, "close"):
            app.close()
        else:
            self.close()

    # =========================== обновление хаба ======================================================


    def _build_settings_page(self, parent: tk.Misc) -> ttk.Frame:
        """Служебная страница «Настройки» для окна-браузера."""
        t = self.theme
        page = ttk.Frame(parent, padding=(t.pad, t.pad, t.pad, 0))
        page.columnconfigure(0, weight=1)
        ttk.Label(page, text="Настройки", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(page, text="Тема, пункты меню КОМПАС и папки MKGA.", style="Small.Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, t.pad))
        card = t.card(page)
        card.grid(row=2, column=0, sticky="ew")
        card.columnconfigure(0, weight=1)
        current = getattr(self, "theme_name", "system")
        ttk.Label(card, text=f"Тема: {THEME_LABEL.get(current, current)}", style="Card.TLabel").grid(
            row=0, column=0, sticky="w")
        buttons = ttk.Frame(card, style="CardInner.TFrame")
        buttons.grid(row=1, column=0, sticky="w", pady=(t.pad_small, 0))
        for name in THEME_CYCLE:
            ttk.Button(buttons, text=THEME_LABEL[name], style="Card.TButton",
                       command=lambda n=name: self._set_theme_from_page(n)).pack(side="left", padx=(0, t.pad_small))
        ttk.Button(card, text="MKGA в меню КОМПАС…", style="Card.TButton",
                   command=self._kompas_menu).grid(row=2, column=0, sticky="w", pady=(t.pad_small, 0))
        ttk.Button(card, text="Папка модов", style="Card.Ghost.TButton",
                   command=self._open_mods_dir).grid(row=3, column=0, sticky="w", pady=(t.pad_small, 0))
        ttk.Button(card, text="Папка журналов", style="Card.Ghost.TButton",
                   command=self._open_log_dir).grid(row=4, column=0, sticky="w", pady=(t.pad_small, 0))
        ttk.Button(card, text="Удалить MKGA…", style="Card.Ghost.TButton",
                   command=self._uninstall).grid(row=5, column=0, sticky="w", pady=(t.pad, 0))
        if callable(getattr(self, "check_updates_now", None)):
            self._build_update_box(page).grid(row=3, column=0, sticky="ew", pady=(t.pad, 0))
        return page

    def _build_update_box(self, parent: tk.Misc) -> ttk.Frame:
        """Карточка «Обновления»: версия хаба, «Проверить обновления», «Обновить до …», если версия найдена."""
        t = self.theme
        card = t.card(parent)
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text="Обновления", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        self._upd_settings_var = tk.StringVar(master=card)
        ttk.Label(card, textvariable=self._upd_settings_var, style="Card.Muted.TLabel", wraplength=t.px(520),
                  justify="left").grid(row=1, column=0, sticky="w", pady=(t.pad_small // 2, 0))
        row = ttk.Frame(card, style="CardInner.TFrame")
        row.grid(row=2, column=0, sticky="w", pady=(t.pad_small, 0))
        ttk.Button(row, text="Проверить обновления", style="Card.TButton",
                   command=self.check_updates_now).pack(side="left", padx=(0, t.pad_small))
        self._upd_settings_btn = ttk.Button(row, text="Обновить", style="Primary.TButton",
                                            command=self._update_clicked)
        self._refresh_update_box()
        return card

    def _refresh_update_box(self) -> None:
        var = getattr(self, "_upd_settings_var", None)
        button = getattr(self, "_upd_settings_btn", None)
        if var is None or button is None or not self._live_widget("_upd_settings_btn"):
            return
        from .. import __version__
        release = getattr(self, "_update_release", None)
        text = f"Установлена версия {stage_label(__version__)}."
        if getattr(self, "_update_ops", None) is None:
            text += " Проверка обновлений выключена в этом запуске."
        if release is not None:
            text += f" Доступна версия {stage_label(release.version)}."
            button.configure(text=f"Обновить до {stage_label(release.version)}")
            button.pack(side="left")
        else:
            button.pack_forget()
        var.set(text)

    def _set_theme_from_page(self, name: str) -> None:
        """Сохранить тему; окно применит её при следующем запуске или перезапуске."""
        self.ctx.settings.set("theme", name)
        self.theme_name = name
        app = getattr(self, "app", None)
        if app is not None:
            app.theme_name = name
        self.log(f"Тема сохранена: {THEME_LABEL.get(name, name)}. Перезапустите хаб, чтобы применить.", tag="muted")


class HubPagesMixin(CatalogPageMixin, HistoryPageMixin, LogPageMixin, SettingsPageMixin):
    """Все страницы хаба. Подключается и старым HubWindow, и BrowserWindow."""

    def _live_widget(self, name: str) -> bool:
        """Виджет страницы существует и ещё не уничтожен (в браузере страница могла закрыться)."""
        widget = getattr(self, name, None)
        if widget is None:
            return False
        try:
            return bool(widget.winfo_exists())
        except (tk.TclError, AttributeError):
            return False

    def on_busy_changed(self, busy: bool) -> None:
        if self._live_widget("d_box"):
            self._show_details()
        if self._live_widget("undo_btn"):
            self._update_history_buttons()
        if not busy:  # после любого действия (установка, откат) обновляем списки
            if self._live_widget("tree"):
                self.refresh_rows()
            if self._page == "history" and self._live_widget("history_tree"):
                self.refresh_history()

    # =========================== каталог ==============================================================

