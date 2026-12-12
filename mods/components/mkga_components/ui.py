"""Окно мода «Каталог комплектующих»: дерево стандартов, параметры, 2D-чертёж, имя детали и создание.

Слева каталог (папки и стандарты) с поиском, посередине параметры выбранного стандарта (выпадающие списки
типоразмера, длины и класса прочности, таблица размеров с расшифровкой букв), справа упрощённый чертёж, снизу
имя будущего файла, «Наименование» детали, папка сохранения и галочка «открыть деталь после создания».
Логика (каталог, имена, построение) в соседних модулях; здесь только интерфейс на `mkga.ui.base.WindowBase`.
"""

from __future__ import annotations

import os
import re
import threading
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from mkga.core import constants as C, fasten, selection
from mkga.core.kompas import com_thread
from mkga.release_stage import label as stage_label
from mkga.ui.base import WindowBase
from mkga.ui.theme import LIGHT, Palette, screen_size

from . import drawing, place, sets, stack_view
from .builder import NONSTANDARD_MARK, BuildError, Request, apply_overrides, create_part, editable_keys, plan
from .catalog import Catalog, Standard, fmt_number, load_catalog, safe_filename, size_display
from .shapes import ShapeError, thread_after_cut

NO_CLASS = "не указывать"

_DIAMETER = re.compile(r"^\D*(\d+(?:[.,]\d+)?)\s*$")


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Русское множественное число: _plural(2, «отверстие», «отверстия», «отверстий»)."""
    n10, n100 = n % 10, n % 100
    return one if n10 == 1 and n100 != 11 else few if 2 <= n10 <= 4 and not 12 <= n100 <= 14 else many


def _placement_selection(items: list[dict]) -> tuple[list[int], int]:
    holes = [i for i, item in enumerate(items) if fasten.is_hole(item)]
    planes = [i for i, item in enumerate(items) if item.get("surface") == "plane"]
    if not items:
        raise fasten.FastenError("Ничего не выделено. Выделите отверстие и опорную плоскость.")
    if not holes:
        if any(item["kind"] == "feature" for item in items):
            raise fasten.FastenError("Выделена операция в дереве. Выделите грань отверстия или круглую кромку на модели.")
        raise fasten.FastenError(f"{selection.summary(items)}. Выделите грань отверстия или круглую кромку.")
    if not planes:
        raise fasten.FastenError("Не хватает плоской грани или конструктивной плоскости для опоры.")
    if len(planes) > 1:
        raise fasten.FastenError(f"Выделено опорных плоскостей: {len(planes)}. Оставьте одну.")
    plane = planes[0]
    for index in holes:
        fasten.seat_from(items[index], items[plane])
    return holes, plane


def _diameter_of(size: str) -> str:
    """«M5 паз 6» -> «M5»: диаметр резьбы из типоразмера (у т-гаек к нему добавлен паз)."""
    m = re.match(r"^M[\d.,]+", size)
    return m.group(0) if m else size


def _diameter_value(label: str) -> float:
    m = _DIAMETER.match(str(label).strip())
    return float(m.group(1).replace(",", ".")) if m else 0.0


def default_folder() -> Path:
    docs = Path.home() / "Documents"
    return docs if docs.is_dir() else Path.home()


class ComponentsWindow(WindowBase):
    def __init__(self, ctx, catalog: Catalog, *, version: str = "", palette: Palette = LIGHT,
                 user_dir: Path | None = None, builtin_dir: Path | None = None, names_file: Path | None = None,
                 parent=None):
        super().__init__(ctx, "Каталог комплектующих: MKGA", size=(1260, 800), min_size=(1020, 640),
                         palette=palette, parent=parent)
        self.catalog = catalog
        self.user_dir = user_dir
        self.builtin_dir = builtin_dir
        self.names_file = names_file          # свои имена стандартов (names.json)
        self.version = version
        self.std: Standard | None = None
        self._tree_ids: dict[str, str] = {}
        self._saved_open: set[str] = set()      # какие группы дерева раскрыты пользователем (по умолчанию все свёрнуты)
        self._built_with_search = False
        self._redraw_job: str | None = None
        self.register("created", self._on_created)
        self.register("open_path", self._open_path)

        self._fastener_sets = sets.load_sets(ctx.settings)
        self._selected_set: sets.FastenerSet | None = None
        self._last_components: dict = {}   # запись place.make_record, не COM-объекты
        self._selection_valid = False
        self._sets_poll_job: str | None = None

        s = ctx.settings
        self.search_var = tk.StringVar()
        self.size_var = tk.StringVar()
        self.length_var = tk.StringVar()
        self.class_var = tk.StringVar(value=NO_CLASS)
        self.length_hint_var = tk.StringVar()
        self.folder_var = tk.StringVar(value=s.get("folder", str(default_folder())))
        self.open_var = tk.BooleanVar(value=bool(s.get("open_after", True)))
        self.file_var = tk.StringVar()
        self.title_var = tk.StringVar()
        self.section_var = tk.StringVar()
        self.file_note_var = tk.StringVar()
        self._file_auto = self._title_auto = ""      # что подставлено автоматически
        self._manual_file = self._manual_title = False   # пользователь правил имя вручную
        # Свои значения отдельных размеров (C05): поля блока «Размеры», значения таблицы, для какого (стандарт, типоразмер)
        self.dims_open = False
        self._dim_vars: dict[str, tk.StringVar] = {}
        self._dim_labels: dict[str, ttk.Label] = {}
        self._dim_table: dict[str, float] = {}
        self._dims_for: tuple[str, str] | None = None
        self.mark_var = tk.BooleanVar(value=True)
        self.dims_error_var = tk.StringVar()
        self.set_name_var = tk.StringVar()
        self.set_diameter_var = tk.StringVar()
        self.set_length_var = tk.StringVar()
        self.set_items_var = tk.StringVar()
        self._build()
        self._fill_tree()
        for problem in catalog.problems:
            ctx.log(f"Каталог: {problem}", tag="error")
        last = s.get("last_standard")
        first = last if last in catalog.standards else ("din-912" if "din-912" in catalog.standards else next(iter(sorted(catalog.standards)), None))
        if first:
            self._select_standard(first)

    # --- построение интерфейса -------------------------------------------------------------------------------
    def _build(self) -> None:
        t, root = self.theme, self.page      # root здесь: страница окна (WindowBase.page)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        header = ttk.Frame(root, padding=(t.pad, t.pad_small, t.pad, 0))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(2, weight=1)
        ttk.Label(header, text="Каталог комплектующих", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text=f"версия {stage_label(self.version)}" if self.version else "", style="Small.Muted.TLabel"
                  ).grid(row=0, column=1, sticky="sw", padx=(t.pad_small, 0), pady=(0, t.px(6)))
        pill, check = self.build_kompas_pill(header)
        pill.grid(row=0, column=3, sticky="e", padx=(0, t.pad_small))
        check.grid(row=0, column=4, sticky="e")

        body = ttk.Frame(root, padding=(t.pad, t.pad_small, t.pad, 0))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(2, weight=1)
        body.rowconfigure(0, weight=1, minsize=t.px(300))   # на маленьком экране чертёж не должен схлопываться
        self._main_cards = [self._build_tree_card(body), self._build_params_card(body), self._build_drawing_card(body)]
        self._main_cards[0].grid(row=0, column=0, sticky="ns", padx=(0, t.pad))
        self._main_cards[1].grid(row=0, column=1, sticky="ns", padx=(0, t.pad))
        self._main_cards[2].grid(row=0, column=2, sticky="nsew")
        self._build_create_card(body).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(t.pad_small, 0))
        # Наборы крепежа (M03): режим окна. Кнопка внизу показывает карточку наборов НА МЕСТЕ дерева, параметров и
        # чертежа (иначе шаги и «Поставить» уходят под журнал, во вкладке хаба окно не растёт); папка остаётся видна.
        self.sets_card = self._build_sets_card(body)
        self.sets_card.grid(row=0, column=0, columnspan=3, sticky="nsew")
        self.sets_card.grid_remove()

        self.build_log_card(root, height=1).grid(row=2, column=0, sticky="ew", padx=t.pad, pady=(t.pad_small, 0))
        self.build_footer(root).grid(row=3, column=0, sticky="ew")
        # в режиме наборов эти две кнопки прячутся: там действие «Поставить в выделенное»
        self._catalog_actions = [self.add_action("Создать деталь", self._create, primary=True, icon="play"),
                                 self.add_action("Свои детали…", self._custom, icon="info")]
        self.sets_toggle = self.add_action("Наборы крепежа", self._toggle_sets)

    def add_action(self, text: str, handler, *, primary: bool = False, icon: str | None = None) -> ttk.Button:
        btn = ttk.Button(self._actions, text=self.label(text, icon),
                         style="Primary.TButton" if primary else "TButton", command=handler)
        btn.pack(side="left", padx=(self.theme.pad_small, 0))
        self._buttons.append(btn)
        return btn

    def _build_tree_card(self, parent) -> ttk.Frame:
        t = self.theme
        card = t.card(parent)
        card.rowconfigure(2, weight=1)
        ttk.Label(card, text="Каталог", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        search = ttk.Entry(card, textvariable=self.search_var, style="Card.TEntry", width=26)
        search.grid(row=1, column=0, sticky="ew", pady=(t.pad_small, t.pad_small))
        self.search_var.trace_add("write", lambda *_: self._fill_tree())
        self.tree = ttk.Treeview(card, show="tree", selectmode="browse", height=5)
        wide = screen_size(self.root)[0] >= t.px(1500)      # на узких экранах дерево уже, иначе чертёж сжимается до нуля
        self.tree.column("#0", width=t.px(310 if wide else 262), stretch=True)
        self.tree.grid(row=2, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.tree.yview)
        sb.grid(row=2, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        ttk.Label(card, text="Поиск: обозначение, аналог или название", style="Card.Small.Muted.TLabel"
                  ).grid(row=3, column=0, sticky="w", pady=(t.pad_small, 0))
        return card

    def _build_params_card(self, parent) -> ttk.Frame:
        t = self.theme
        card = t.card(parent)
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=1)
        wrap = t.px(340)
        ttk.Label(card, text="Параметры", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        head_buttons = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        head_buttons.grid(row=1, column=0, columnspan=2, sticky="w", pady=(t.px(4), 0))
        self.std_title = ttk.Label(card, style="Card.TLabel", wraplength=wrap, justify="left")
        self.std_title.grid(row=2, column=0, columnspan=2, sticky="w", pady=(t.pad_small, 0))
        self.std_aliases = ttk.Label(card, style="Card.Small.Muted.TLabel", wraplength=wrap, justify="left")
        self.std_aliases.grid(row=3, column=0, columnspan=2, sticky="w")

        self.size_label, self.size_box = self._combo(card, 4, 0, "Типоразмер", self.size_var)
        self.length_label, self.length_box = self._combo(card, 4, 1, "Длина, мм", self.length_var)
        self.length_hint = ttk.Label(card, textvariable=self.length_hint_var, style="Card.Small.Muted.TLabel",
                                     wraplength=wrap, justify="left")
        self.length_hint.grid(row=6, column=0, columnspan=2, sticky="w", pady=(t.px(2), 0))
        self.class_label, self.class_box = self._combo(card, 7, 0, "Класс прочности", self.class_var, span=2)
        self.size_box.bind("<<ComboboxSelected>>", lambda e: self._on_size_changed())
        self.size_box.bind("<KeyRelease>", lambda e: self._on_size_changed())
        self.length_box.bind("<<ComboboxSelected>>", lambda e: self._params_changed())
        self.length_box.bind("<KeyRelease>", lambda e: self._params_changed())
        self.class_box.bind("<<ComboboxSelected>>", lambda e: self._params_changed())

        self.std_verified = ttk.Label(card, style="Card.TLabel", wraplength=wrap, justify="left")
        self.std_verified.grid(row=9, column=0, columnspan=2, sticky="w", pady=(t.pad, 0))
        self.fav_btn = ttk.Button(head_buttons, text="☆ В избранное", style="Card.Ghost.TButton", command=self._toggle_favorite)
        self.fav_btn.pack(side="left", padx=(0, t.px(4)))
        info = ttk.Button(head_buttons, text="Источник…", style="Card.Ghost.TButton", command=self._show_source)
        info.pack(side="left")
        names = ttk.Button(head_buttons, text="Свои имена…", style="Card.Ghost.TButton", command=self._edit_names)
        names.pack(side="left", padx=(t.px(4), 0))
        self._buttons += [self.fav_btn, info, names]
        self.dims_frame = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        self.dims_frame.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        self.dims_frame.columnconfigure(1, weight=1)
        self.dims_frame.grid_remove()                     # свёрнут по умолчанию
        card.rowconfigure(11, weight=1)
        return card

    def _combo(self, card, row: int, col: int, text: str, var: tk.StringVar, span: int = 1):
        """Подпись над выпадающим списком (две подписи в ряд). Возвращает (подпись, список)."""
        t = self.theme
        label = ttk.Label(card, text=text, style="Card.Muted.TLabel")
        label.grid(row=row, column=col, columnspan=span, sticky="w", pady=(t.pad_small, 0), padx=(0, t.pad_small))
        box = ttk.Combobox(card, textvariable=var, state="readonly", style="Card.TCombobox", width=12 if span == 1 else 28)
        box.grid(row=row + 1, column=col, columnspan=span, sticky="ew", padx=(0, t.pad_small if col == 0 and span == 1 else 0))
        return label, box

    def _build_drawing_card(self, parent) -> ttk.Frame:
        t = self.theme
        card = t.card(parent)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        top = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        ttk.Label(top, text="Чертёж", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        # «Размеры»: свои значения размеров (блок раскрывается в карточке параметров); в заголовке чертежа, чтобы не
        # добавлять строку в карточку параметров (на 1366x768 окно иначе не помещается без прокрутки)
        self.dims_btn = ttk.Button(top, text="Размеры ▸", style="Card.Ghost.TButton", command=self._toggle_dims)
        self.dims_btn.grid(row=0, column=1, sticky="e")
        self._buttons.append(self.dims_btn)
        self.views_hint = ttk.Label(top, style="Card.Small.Muted.TLabel")
        self.views_hint.grid(row=1, column=0, columnspan=2, sticky="w")
        self.canvas = tk.Canvas(card, background=self.theme.palette.surface, highlightthickness=0, borderwidth=0,
                                width=t.px(320), height=t.px(120))   # запрашиваемый размер мал: чертёж растягивается по месту, а не распирает окно
        self.canvas.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        self.canvas.bind("<Configure>", lambda e: self._schedule_redraw())
        self.legend_frame = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        self.legend_frame.grid(row=2, column=0, sticky="ew", pady=(t.pad_small, 0))
        for col in (1, 3):
            self.legend_frame.columnconfigure(col, weight=1)
        return card

    def _build_create_card(self, parent) -> ttk.Frame:
        t = self.theme
        card = t.card(parent, padding=t.pad_small + t.px(4))
        card.columnconfigure(1, weight=3)
        card.columnconfigure(4, weight=2)
        file_label = ttk.Label(card, text="Файл", style="Card.Muted.TLabel")
        file_label.grid(row=0, column=0, sticky="w", padx=(0, t.pad))
        file_row = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        file_row.grid(row=0, column=1, sticky="ew")
        file_row.columnconfigure(0, weight=1)
        self.file_entry = ttk.Entry(file_row, textvariable=self.file_var, style="Card.TEntry")
        self.file_entry.grid(row=0, column=0, sticky="ew")
        ttk.Label(file_row, textvariable=self.file_note_var, style="Card.Small.Muted.TLabel").grid(
            row=0, column=1, sticky="w", padx=(t.px(4), 0))
        title_label = ttk.Label(card, text="Наименование", style="Card.Muted.TLabel")
        title_label.grid(row=1, column=0, sticky="w", padx=(0, t.pad), pady=(t.px(4), 0))
        title_row = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        title_row.grid(row=1, column=1, sticky="ew", pady=(t.px(4), 0))
        title_row.columnconfigure(0, weight=1)
        self.title_entry = ttk.Entry(title_row, textvariable=self.title_var, style="Card.TEntry")
        self.title_entry.grid(row=0, column=0, sticky="ew")
        reset = ttk.Button(title_row, text="Имена по стандарту", style="Card.Ghost.TButton", command=self._reset_names)
        reset.grid(row=0, column=1, padx=(t.pad_small, 0))
        self._buttons.append(reset)
        for entry in (self.file_entry, self.title_entry):
            entry.bind("<KeyRelease>", lambda e: self._on_name_edited())
        separator = ttk.Separator(card, orient="vertical")
        separator.grid(row=0, column=2, rowspan=2, sticky="ns", padx=t.pad)
        right = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        right.grid(row=0, column=3, rowspan=2, columnspan=2, sticky="nsew")
        right.columnconfigure(0, weight=1)
        entry = ttk.Entry(right, textvariable=self.folder_var, style="Card.TEntry")
        entry.grid(row=0, column=0, sticky="ew")
        entry.bind("<KeyRelease>", lambda e: self._refresh_preview())
        browse = ttk.Button(right, text="Папка…", style="Card.TButton", command=self._browse)
        browse.grid(row=0, column=1, padx=(t.pad_small, 0))
        self._buttons.append(browse)
        open_check = ttk.Checkbutton(right, text="Открыть деталь в новой вкладке КОМПАС", variable=self.open_var,
                                     style="Card.TCheckbutton")
        open_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(t.px(4), 0))
        section_row = ttk.Frame(right, style="CardInner.TFrame", padding=0)      # строка в правом блоке, а не третья строка полей
        section_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(t.px(2), 0))
        ttk.Label(section_row, text="Раздел спецификации:", style="Card.Muted.TLabel").pack(side="left", padx=(0, t.pad_small))
        ttk.Label(section_row, textvariable=self.section_var, style="Card.TLabel").pack(side="left")
        # в режиме наборов остаётся только папка: имя и наименование одной детали там не нужны,
        # а место нужно кнопкам «Поставить» и «Отменить» (окно 2308x1200 на 200%)
        self._create_only = [file_label, file_row, title_label, title_row, separator, open_check, section_row]
        # в режиме наборов поле папки встаёт на место имени файла и получает подпись
        self._create_right = right
        self._sets_folder_label = ttk.Label(card, text="Папка для деталей набора", style="Card.Muted.TLabel")
        self._sets_folder_label.grid(row=0, column=0, sticky="w", padx=(0, t.pad))
        self._sets_folder_label.grid_remove()
        return card

    # --- наборы крепежа (M03) ----------------------------------------------------------------------------------
    def _build_sets_card(self, parent) -> ttk.Frame:
        t = self.theme
        card = t.card(parent)
        card.columnconfigure(0, weight=3)
        card.columnconfigure(1, weight=2)
        card.rowconfigure(1, weight=1)
        self._sets_open = False
        self.sets_steps_var = tk.StringVar()
        self.sets_status_var = tk.StringVar(value="КОМПАС не подключён")
        ttk.Label(card, text="Наборы крепежа", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w",
                                                                                pady=(0, t.pad_small))
        ttk.Label(card, text="Как ляжет набор", style="Card.Heading.TLabel").grid(row=0, column=1, sticky="w",
                                                                                 padx=(t.pad, 0), pady=(0, t.pad_small))
        body = ttk.Frame(card, style="CardInner.TFrame", padding=0)
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        # справа схема стопки (размеры из таблиц): видно, какая деталь ложится на плоскость, а какая сверху
        self.stack_canvas = tk.Canvas(card, background=t.palette.surface, highlightthickness=0, borderwidth=0,
                                      width=t.px(360), height=t.px(260))
        self.stack_canvas.grid(row=1, column=1, sticky="nsew", padx=(t.pad, 0))
        self.stack_canvas.bind("<Configure>", lambda e: self._draw_stack())
        wrap = t.px(720)
        # строка 1: набор + кнопки
        ttk.Label(body, text="Набор", style="Card.Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, t.pad_small))
        self.set_box = ttk.Combobox(body, textvariable=self.set_name_var, state="readonly", style="Card.TCombobox", width=40)
        self.set_box.grid(row=0, column=1, sticky="w", padx=(0, t.pad_small))
        self.set_box.bind("<<ComboboxSelected>>", lambda e: self._on_set_selected())
        self.new_set_btn = ttk.Button(body, text="Новый набор…", style="Card.TButton", command=lambda: self._open_set_editor(False))
        self.new_set_btn.grid(row=0, column=2, padx=(0, t.px(4)))
        self.edit_set_btn = ttk.Button(body, text="Изменить…", style="Card.TButton", command=lambda: self._open_set_editor(True))
        self.edit_set_btn.grid(row=0, column=3, padx=(0, t.px(4)))
        self.delete_set_btn = ttk.Button(body, text="Удалить", style="Card.TButton", command=self._delete_set)
        self.delete_set_btn.grid(row=0, column=4)
        # строка 2: диаметр + длина (отдельной строкой, чтобы не уезжали за край окна)
        ttk.Label(body, text="Диаметр", style="Card.Muted.TLabel").grid(row=1, column=0, sticky="w", padx=(0, t.pad_small), pady=(t.px(4), 0))
        self.set_diameter_box = ttk.Combobox(body, textvariable=self.set_diameter_var, state="readonly", style="Card.TCombobox", width=8)
        self.set_diameter_box.grid(row=1, column=1, sticky="w", padx=(0, t.pad_small), pady=(t.px(4), 0))
        self.set_diameter_box.bind("<<ComboboxSelected>>", lambda e: self._on_set_diameter_changed())
        self.set_length_label = ttk.Label(body, text="Длина винта, мм", style="Card.Muted.TLabel")
        self.set_length_label.grid(row=1, column=2, sticky="w", padx=(0, t.pad_small), pady=(t.px(4), 0))
        self.set_length_box = ttk.Combobox(body, textvariable=self.set_length_var, state="readonly", style="Card.TCombobox", width=8)
        self.set_length_box.grid(row=1, column=3, sticky="w", pady=(t.px(4), 0))
        self.set_length_box.bind("<<ComboboxSelected>>", lambda e: self._on_set_length_changed())
        # строка 3: шаги (всегда видимы)
        self.sets_steps = ttk.Label(body, textvariable=self.sets_steps_var, style="Card.Small.Muted.TLabel",
                                    justify="left", anchor="nw", wraplength=wrap)
        self.sets_steps.grid(row=2, column=0, columnspan=5, sticky="w", pady=(t.pad_small, 0))
        # строка 4: живой статус выделения
        self.sets_status = ttk.Label(body, textvariable=self.sets_status_var, style="Card.TLabel",
                                     justify="left", anchor="nw", wraplength=wrap)
        self.sets_status.grid(row=3, column=0, columnspan=5, sticky="w", pady=(t.px(4), 0))
        # строка 6 (под кнопками): стек набора с высотами
        self.set_items = ttk.Label(body, textvariable=self.set_items_var, style="Card.TLabel",
                                   justify="left", anchor="nw", wraplength=wrap)
        self.set_items.grid(row=5, column=0, columnspan=5, sticky="w", pady=(t.px(4), 0))
        # строка 5: кнопки действий (над составом)
        row = ttk.Frame(body, style="CardInner.TFrame", padding=0)
        # кнопки выше состава набора: в минимальном окне (200%) низ карточки обрезается, а состав виден на схеме
        row.grid(row=4, column=0, columnspan=5, sticky="w", pady=(t.pad_small, 0))
        self.place_btn = ttk.Button(row, text="Поставить в выделенное", style="Primary.TButton", command=self._place_selected)
        self.place_btn.pack(side="left", padx=(0, t.px(4)))
        self.undo_btn = ttk.Button(row, text="Отменить последнюю расстановку", style="Card.TButton", command=self._undo_place)
        self.undo_btn.pack(side="left")
        # кнопка «Поставить» включается по выделению (не в _buttons: там её отключает/включает занятость)
        self._buttons += [self.new_set_btn, self.edit_set_btn, self.delete_set_btn, self.undo_btn]
        self.register("sets_status", self._on_sets_status)
        self._update_sets_steps()
        self._refresh_sets()
        self._update_place_button()
        return card

    def _update_sets_steps(self) -> None:
        # папка для деталей набора видна в поле ниже, отдельной строкой в шагах её не повторяем
        self.sets_steps_var.set(
            "1. Откройте сборку в КОМПАС (деталь с отверстиями уже вставлена).\n"
            "2. Выделите в КОМПАС грань отверстия или круглую кромку и, удерживая Ctrl, опорную грань или плоскость. "
            "Для нескольких отверстий выделите их все и одну плоскость.\n"
            "3. Нажмите «Поставить в выделенное». Отмена: «Отменить последнюю расстановку».")

    def _toggle_sets(self) -> None:
        self._sets_open = not self._sets_open
        if self._sets_open:
            for card in self._main_cards:
                card.grid_remove()
            for widget in getattr(self, "_create_only", ()):
                widget.grid_remove()
            if hasattr(self, "_create_right"):
                self._sets_folder_label.grid()
                self._create_right.grid_configure(column=1, columnspan=4, rowspan=1)
            for button in getattr(self, "_catalog_actions", ()):
                button.pack_forget()
            self.sets_card.grid()
            self._update_sets_steps()
            self._start_selection_poll()
        else:
            self.sets_card.grid_remove()
            for card in self._main_cards:
                card.grid()
            for widget in getattr(self, "_create_only", ()):
                widget.grid()
            if hasattr(self, "_create_right"):
                self._sets_folder_label.grid_remove()
                self._create_right.grid_configure(column=3, columnspan=2, rowspan=2)
            for button in getattr(self, "_catalog_actions", ()):
                button.pack(side="left", padx=(self.theme.pad_small, 0), before=self.sets_toggle)
            self._stop_selection_poll()
        toggle = getattr(self, "sets_toggle", None)
        if toggle is not None:
            toggle.configure(text=self.label("К каталогу" if self._sets_open else "Наборы крепежа", None))
        self.fit_min_size()

    # --- живой статус выделения (не блокирует окно) ---------------------------------------------------------
    def _start_selection_poll(self) -> None:
        if self._sets_poll_job is None:
            self._sets_poll_job = self.root.after(0, self._poll_selection)

    def _poll_selection(self) -> None:
        self._sets_poll_job = None
        if self._closing or not self._sets_open:
            return
        if not self._busy and not getattr(self, "_sel_reading", False):    # не плодить потоки, если КОМПАС отвечает медленно
            self._sel_reading = True
            threading.Thread(target=self._read_selection, daemon=True).start()
        self._sets_poll_job = self.root.after(1500, self._poll_selection)

    def _stop_selection_poll(self) -> None:
        if self._sets_poll_job is not None:
            try:
                self.root.after_cancel(self._sets_poll_job)
            except tk.TclError:
                pass
            self._sets_poll_job = None

    def close(self) -> bool:
        """Остановить опрос выделения при закрытии окна или вкладки."""
        self._stop_selection_poll()
        return super().close()

    def _read_selection(self) -> None:
        status, valid = "КОМПАС не подключён", False
        try:
            with com_thread():
                try:
                    kompas = self.ctx.kompas()
                    status, valid = self._describe_selection(kompas)
                finally:
                    self.ctx.reset_kompas()     # и при ошибке: номер потока Windows может выдать снова
        except Exception as e:  # noqa: BLE001 - показываем настоящую причину, а не только «не подключён»
            text = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            status, valid = f"Не удалось прочитать выделение: {text}"[:160], False
        finally:
            self._sel_reading = False
        self.post("sets_status", status, valid)

    def _describe_selection(self, kompas) -> tuple[str, bool]:
        """Текст статуса и пригодно ли выделение для расстановки (без COM-потока: читается в рабочем потоке)."""
        try:
            doc = kompas.app7.ActiveDocument
        except Exception:
            return "КОМПАС не подключён", False
        if doc is None:
            return "Активного документа нет: откройте сборку", False
        if getattr(doc, "DocumentType", None) != C.ksDocumentAssembly:
            return "Активный документ не сборка", False
        items = selection.read_selection(kompas, doc)
        try:
            holes, _ = _placement_selection(items)
        except fasten.FastenError as error:
            return str(error), False
        n = len(holes)
        return f"Сейчас выделено: {n} {_plural(n, 'отверстие', 'отверстия', 'отверстий')} ✓, плоскость ✓ — можно ставить", True

    def _on_sets_status(self, status: str, valid: bool) -> None:
        self.sets_status_var.set(status)
        self._selection_valid = bool(valid)
        self._update_place_button()

    def _update_place_button(self) -> None:
        btn = getattr(self, "place_btn", None)
        if btn is None:
            return
        can = (not self._busy and self._selection_valid
               and self._selected_set is not None and bool(self._selected_set.items))
        btn.state(["!disabled"] if can else ["disabled"])

    def on_busy_changed(self, busy: bool) -> None:
        self._update_place_button()

    def _refresh_sets(self) -> None:
        """Заполнить список наборов и выбрать сохранённый (иначе первый)."""
        names = [s.name for s in self._fastener_sets]
        self.set_box.configure(values=names)
        if not names:
            self._selected_set = None
            self.set_name_var.set("")
            self.set_items_var.set("")
            self._update_place_button()
            return
        current = self.set_name_var.get()
        if current not in names:
            current = names[0]
        self.set_name_var.set(current)
        self._selected_set = self._fastener_sets[names.index(current)]
        self._fill_sets_fields()

    def _fill_sets_fields(self) -> None:
        std_set = self._selected_set
        if std_set is None:
            return
        diameters = self._common_diameters(std_set)
        self.set_diameter_box.configure(values=[size_display(x) for x in diameters])
        current = _diameter_of(std_set.items[0].size) if std_set.items else ""
        self.set_diameter_var.set(size_display(current) if current in diameters else "")
        screw_std, screw_item = self._screw_item(std_set)
        if screw_std is not None:
            self.set_length_box.configure(values=[fmt_number(x) for x in screw_std.lengths_for(screw_item.size)])
            self.set_length_var.set(fmt_number(screw_item.length) if screw_item.length is not None else "")
            self.set_length_label.grid()
            self.set_length_box.grid()
        else:
            self.set_length_var.set("")
            self.set_length_label.grid_remove()
            self.set_length_box.grid_remove()
        self.set_items_var.set(self._describe_items(std_set))
        self._draw_stack()
        self._update_place_button()

    def _common_diameters(self, std_set) -> list[str]:
        labels = None
        for item in std_set.items:
            std = self.catalog.standards.get(item.standard)
            if std is None:
                continue
            cur = {_diameter_of(z) for z in std.size_labels}     # «M5 паз 6» у т-гаек: общий только диаметр
            labels = cur if labels is None else labels & cur
        return sorted(labels or (), key=_diameter_value)

    def _screw_item(self, std_set):
        for item in std_set.items:
            std = self.catalog.standards.get(item.standard)
            if std is not None and std.has_length:
                return std, item
        return None, None

    def _draw_stack(self) -> None:
        """Схема стопки сбоку (stack_view): плита, детали набора в масштабе, зазоры и подписи."""
        canvas = getattr(self, "stack_canvas", None)
        if canvas is None:
            return
        std_set = self._selected_set
        if std_set is None or not std_set.items:
            stack_view.draw(canvas, self.theme, None)
            return
        try:
            stack_view.draw(canvas, self.theme, sets.stack_outline(self.catalog.standards, std_set))
        except sets.SetError as e:
            stack_view.draw(canvas, self.theme, None, str(e), error=True)

    def _describe_items(self, std_set) -> str:
        """Состав набора стопкой, как в редакторе: верхняя деталь первой; деталь на плоскости и зазоры помечены."""
        try:
            lines = sets.stack_lines(self.catalog.standards, std_set)
        except sets.SetError as e:
            return str(e)
        text = "\n".join(reversed(lines))
        warning = sets.screw_warning(self.catalog.standards, std_set)
        return f"{text}\n{warning}" if warning else text

    def _on_set_selected(self) -> None:
        name = self.set_name_var.get()
        for std_set in self._fastener_sets:
            if std_set.name == name:
                self._selected_set = std_set
                self._fill_sets_fields()
                return

    def _on_set_diameter_changed(self) -> None:
        std_set = self._selected_set
        if std_set is None:
            return
        try:
            updated = sets.with_diameter(self.catalog.standards, std_set, self.set_diameter_var.get())
        except sets.SetError as e:
            self.log(f"Ошибка: {e}", tag="error")
            self._fill_sets_fields()
            return
        self._replace_set(std_set, updated)

    def _on_set_length_changed(self) -> None:
        std_set = self._selected_set
        if std_set is None:
            return
        screw_std, screw_item = self._screw_item(std_set)
        if screw_std is None:
            return
        try:
            length = float(self.set_length_var.get().replace(",", "."))
        except ValueError:
            return
        items = tuple(sets.FastenerItem(i.standard, i.size, length if i is screw_item else i.length) for i in std_set.items)
        self._replace_set(std_set, sets.FastenerSet(std_set.name, items))

    def _replace_set(self, old: sets.FastenerSet, new: sets.FastenerSet) -> None:
        self._fastener_sets[self._fastener_sets.index(old)] = new
        self._selected_set = new
        sets.save_sets(self.ctx.settings, self._fastener_sets)
        self._fill_sets_fields()

    def _place_selected(self) -> None:
        if self._busy:
            return
        std_set = self._selected_set
        if std_set is None or not std_set.items:
            self.log("Сначала выберите набор крепежа.", tag="error")
            return
        folder = Path(self.folder_var.get().strip())

        def work(ctx) -> None:
            kompas = ctx.kompas()
            doc = kompas.app7.ActiveDocument
            if doc is None:
                self.log("Нет активного документа: откройте сборку.", tag="error")
                return
            if getattr(doc, "DocumentType", None) != C.ksDocumentAssembly:
                self.log("Активный документ не сборка: набор ставится только в открытую сборку.", tag="error")
                return
            top = doc.TopPart
            raw = selection.selected_raw(doc)
            face_get_normal = kompas.supports("face_get_normal") if raw else None
            items = [selection.describe(obj, top, face_get_normal=face_get_normal) for obj in raw]
            try:
                holes, plane = _placement_selection(items)
            except fasten.FastenError as error:
                self.log(str(error), tag="error")
                return
            ctx.log(f"{selection.summary(items)}. Ставлю набор «{std_set.name}»…")
            start = place.part_count(doc)
            components = place.place_many(kompas, ctx.session, self.catalog.standards, doc, folder, std_set,
                                         [raw[i] for i in holes], raw[plane])
            # не COM-объекты: они принадлежат этому потоку и после него недоступны (0x8001010E)
            self._last_components = place.make_record(doc, start)
            n_holes = len(holes)
            n_parts = len(components)
            ctx.log(f"Поставлено {n_parts} {_plural(n_parts, 'деталь', 'детали', 'деталей')} в "
                    f"{n_holes} {_plural(n_holes, 'отверстие', 'отверстия', 'отверстий')}.", tag="ok")
            ctx.log(f"Файлы деталей сохранены в папке: {folder}", tag="muted")

        self.run_in_background(work, "Расстановка набора")

    def _undo_place(self) -> None:
        if self._busy:
            return
        if not self._last_components:
            self.log("Нечего отменять: расстановка ещё не выполнялась.", tag="muted")
            return

        def work(ctx) -> None:
            kompas = ctx.kompas()
            doc = kompas.app7.ActiveDocument
            if doc is None:
                self.log("Нет активного документа.", tag="error")
                return
            try:
                components = place.components_from_record(doc, self._last_components)
            except place.PlaceError as e:
                self.log(str(e), tag="error")
                return
            place.undo_last(doc, components)
            self._last_components = {}
            ctx.log(f"Отменено: удалено компонентов {len(components)}.", tag="ok")

        self.run_in_background(work, "Отмена расстановки")

    # --- редактор набора (диалог) -----------------------------------------------------------------------------
    def _delete_set(self) -> None:
        std_set = self._selected_set
        if std_set is None:
            return
        if not messagebox.askyesno("Удалить набор", f"Удалить набор «{std_set.name}»?", parent=self.root):
            return
        self._fastener_sets.remove(std_set)
        sets.save_sets(self.ctx.settings, self._fastener_sets)
        self._selected_set = None
        self.set_name_var.set("")
        self.set_items_var.set("")
        self._refresh_sets()
        self._update_place_button()

    def _save_set(self, name: str, items: list[sets.FastenerItem], source: sets.FastenerSet | None,
                  seat: int = 0) -> str:
        """Проверить и сохранить набор (из редактора). Возвращает текст ошибки («» — сохранено)."""
        name = name.strip()
        if not name:
            return "Введите название набора."
        if not items:
            return "Добавьте хотя бы одну деталь в набор."
        if any(s.name == name for s in self._fastener_sets if source is None or s is not source):
            return "Набор с таким названием уже есть."
        new = sets.FastenerSet(name, tuple(items), seat)
        try:
            sets.resolve(self.catalog.standards, new)
        except sets.SetError as e:
            return str(e)
        if source is not None and source in self._fastener_sets:
            self._fastener_sets[self._fastener_sets.index(source)] = new
        else:
            self._fastener_sets.append(new)
        sets.save_sets(self.ctx.settings, self._fastener_sets)
        self.set_name_var.set(name)
        self._refresh_sets()
        self._update_place_button()
        return ""

    def _open_set_editor(self, edit: bool) -> None:
        t = self.theme
        c = self.catalog
        self._ed_supported = sorted((s for s in c.standards.values() if sets.supported(s)),
                                    key=lambda s: (s.kind_name, s.number))
        self._ed_source = self._selected_set if edit and self._selected_set is not None else None
        self._ed_items = list(self._ed_source.items) if self._ed_source is not None else []
        self._ed_seat = self._ed_source.seat if self._ed_source is not None else 0   # деталь на плоскости (снизу)
        self._ed_std: Standard | None = None
        self._ed_stds: list[Standard] = []

        top = tk.Toplevel(self.root)
        top.title("Изменить набор" if edit else "Новый набор")
        top.configure(background=t.palette.bg)
        top.transient(self.root)
        top.resizable(True, True)
        top.columnconfigure(0, weight=1)
        top.rowconfigure(0, weight=1)
        self._ed_top = top

        frame = t.card(top)
        frame.grid(row=0, column=0, padx=(t.pad, t.pad_small), pady=t.pad, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        wrap = t.px(640)
        # справа: как будет выглядеть набор (обновляется при каждой правке)
        preview = t.card(top)
        preview.grid(row=0, column=1, padx=(0, t.pad), pady=t.pad, sticky="nsew")
        preview.columnconfigure(0, weight=1)
        preview.rowconfigure(1, weight=1)
        top.columnconfigure(1, weight=1)
        ttk.Label(preview, text="Как будет выглядеть", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        self._ed_canvas = tk.Canvas(preview, background=t.palette.surface, highlightthickness=0, borderwidth=0,
                                    width=t.px(420), height=t.px(420))
        self._ed_canvas.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        self._ed_canvas.bind("<Configure>", lambda e: self._ed_draw())

        self._ed_name_var = tk.StringVar(value=self._ed_source.name if self._ed_source else "")
        self._ed_search_var = tk.StringVar()
        self._ed_size_var = tk.StringVar()
        self._ed_length_var = tk.StringVar()
        self._ed_stack_var = tk.StringVar()
        self._ed_error_var = tk.StringVar()

        ttk.Label(frame, text="Название набора", style="Card.Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self._ed_name_var, style="Card.TEntry", width=64).grid(
            row=1, column=0, sticky="ew", pady=(0, t.pad_small))

        ttk.Label(frame, text="Детали каталога (поиск: обозначение, аналог или название)", style="Card.Muted.TLabel"
                  ).grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self._ed_search_var, style="Card.TEntry", width=64).grid(
            row=3, column=0, sticky="ew", pady=(0, t.pad_small))
        self._ed_search_var.trace_add("write", lambda *_: self._ed_refresh_stds())

        std_box = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        std_box.grid(row=4, column=0, sticky="nsew", pady=(0, t.pad_small))
        std_box.columnconfigure(0, weight=1)
        std_box.rowconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)
        self._ed_std_tree = ttk.Treeview(std_box, show="tree", selectmode="browse", height=3)
        self._ed_std_tree.grid(row=0, column=0, sticky="nsew")
        std_scroll = ttk.Scrollbar(std_box, orient="vertical", command=self._ed_std_tree.yview)
        std_scroll.grid(row=0, column=1, sticky="ns")
        self._ed_std_tree.configure(yscrollcommand=std_scroll.set)
        self._ed_std_tree.bind("<<TreeviewSelect>>", self._ed_on_std_select)

        pick = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        pick.grid(row=5, column=0, sticky="ew", pady=(0, t.pad_small))
        ttk.Label(pick, text="Типоразмер", style="Card.Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, t.pad_small))
        self._ed_size_box = ttk.Combobox(pick, textvariable=self._ed_size_var, state="readonly", style="Card.TCombobox", width=10)
        self._ed_size_box.grid(row=0, column=1, sticky="w", padx=(0, t.pad_small))
        self._ed_size_box.bind("<<ComboboxSelected>>", self._ed_on_size_change)
        self._ed_length_label = ttk.Label(pick, text="Длина, мм", style="Card.Muted.TLabel")
        self._ed_length_label.grid(row=0, column=2, sticky="w", padx=(0, t.pad_small))
        self._ed_length_box = ttk.Combobox(pick, textvariable=self._ed_length_var, state="readonly", style="Card.TCombobox", width=8)
        self._ed_length_box.grid(row=0, column=3, sticky="w", padx=(0, t.pad_small))
        ttk.Button(pick, text="Добавить", style="Card.TButton", command=self._ed_add_part).grid(row=0, column=4, sticky="w")

        ttk.Label(frame, text="Детали набора, как в стопке: сверху верхняя деталь (винт), снизу нижняя",
                  style="Card.Muted.TLabel", wraplength=wrap, justify="left").grid(row=6, column=0, sticky="w")
        parts_box = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        parts_box.grid(row=7, column=0, sticky="nsew", pady=(0, t.pad_small))
        parts_box.columnconfigure(0, weight=1)
        parts_box.rowconfigure(0, weight=1)
        frame.rowconfigure(7, weight=1)
        self._ed_parts_tree = ttk.Treeview(parts_box, show="tree", selectmode="browse", height=4)
        self._ed_parts_tree.grid(row=0, column=0, sticky="nsew")
        parts_scroll = ttk.Scrollbar(parts_box, orient="vertical", command=self._ed_parts_tree.yview)
        parts_scroll.grid(row=0, column=1, sticky="ns")
        self._ed_parts_tree.configure(yscrollcommand=parts_scroll.set)

        order = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        order.grid(row=8, column=0, sticky="w", pady=(0, t.pad_small))
        ttk.Button(order, text="Вверх", style="Card.TButton", width=8, command=lambda: self._ed_move(1)).pack(side="left", padx=(0, t.px(4)))
        ttk.Button(order, text="Вниз", style="Card.TButton", width=8, command=lambda: self._ed_move(-1)).pack(side="left", padx=(0, t.px(4)))
        ttk.Button(order, text="Удалить", style="Card.TButton", width=8, command=self._ed_remove).pack(side="left")
        ttk.Button(order, text="Эта на плоскость", style="Card.TButton", command=self._ed_set_seat).pack(
            side="left", padx=(t.pad_small, 0))
        gap_row = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        gap_row.grid(row=9, column=0, sticky="w", pady=(0, t.pad_small))
        ttk.Label(gap_row, text="Зазор над выбранной деталью, мм", style="Card.Muted.TLabel").pack(side="left")
        self._ed_gap_var = tk.StringVar(value="0")
        gap_entry = ttk.Entry(gap_row, textvariable=self._ed_gap_var, style="Card.TEntry", width=8)
        gap_entry.pack(side="left", padx=(t.pad_small, t.px(4)))
        gap_entry.bind("<Return>", lambda e: self._ed_apply_gap())
        ttk.Button(gap_row, text="Задать", style="Card.TButton", command=self._ed_apply_gap).pack(side="left")
        self._ed_parts_tree.bind("<<TreeviewSelect>>", lambda e: self._ed_on_part_select())

        ttk.Label(frame, text="Получится", style="Card.Muted.TLabel").grid(row=10, column=0, sticky="w", pady=(t.pad_small, 0))
        ttk.Label(frame, textvariable=self._ed_stack_var, style="Card.TLabel", wraplength=wrap, justify="left").grid(
            row=11, column=0, sticky="w")
        ttk.Label(frame, text="Деталь с пометкой «на плоскости» ложится на плоскость, которую вы выделите в КОМПАС; "
                         "детали выше встают на неё, детали ниже окажутся под плоскостью (например т-гайка под стенкой "
                         "профиля: задайте у неё зазор, равный толщине стенки). «Вверх» и «Вниз» двигают деталь "
                         "по стопке. Винт или болт в наборе только один.",
                  style="Card.Small.Muted.TLabel", wraplength=wrap, justify="left").grid(
            row=12, column=0, sticky="w", pady=(t.px(4), 0))
        self._ed_error = ttk.Label(frame, textvariable=self._ed_error_var, style="Card.Small.Muted.TLabel",
                                   foreground=t.palette.error, wraplength=wrap, justify="left")
        self._ed_error.grid(row=13, column=0, sticky="w", pady=(t.px(4), 0))

        buttons = ttk.Frame(frame, style="CardInner.TFrame", padding=0)
        buttons.grid(row=14, column=0, sticky="ew", pady=(t.pad, 0))
        ttk.Button(buttons, text="Сохранить", style="Primary.TButton", command=self._ed_save).pack(side="left")
        ttk.Button(buttons, text="Отмена", style="Card.Ghost.TButton", command=top.destroy).pack(side="right")

        self._ed_refresh_stds()
        self._ed_refresh_parts()

        top.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - top.winfo_width()) // 2
        y = self.root.winfo_rooty() + t.px(40)
        # окно целиком на экране: снизу кнопка «Сохранить» (на 200% и 1800 px окно не помещалось)
        screen_h = top.winfo_screenheight()
        height = min(top.winfo_reqheight(), screen_h - t.px(80))
        y = min(y, screen_h - height - t.px(60))
        top.geometry(f"{top.winfo_reqwidth()}x{height}+{max(0, x)}+{max(0, y)}")
        top.focus_set()

    def _ed_refresh_stds(self) -> None:
        q = self._ed_search_var.get().strip().lower()
        shown = []
        for s in self._ed_supported:
            hay = " ".join((s.number, s.kind_name, s.full_name, *s.aliases)).lower()
            if not q or q in hay:
                shown.append(s)
        self._ed_stds = shown
        self._ed_std_tree.delete(*self._ed_std_tree.get_children())
        for i, s in enumerate(shown):
            self._ed_std_tree.insert("", "end", iid=str(i), text=f"{s.number}  ·  {s.kind_name}")

    def _ed_on_std_select(self, _event=None) -> None:
        sel = self._ed_std_tree.selection()
        self._ed_std = self._ed_stds[int(sel[0])] if sel else None
        self._ed_fill_size()

    def _ed_fill_size(self) -> None:
        s = self._ed_std
        if s is None:
            self._ed_size_box.configure(values=[])
            self._ed_size_var.set("")
            self._ed_show_length(False)
            return
        self._ed_size_box.configure(values=[size_display(x) for x in s.size_labels])
        pick = "M8" if "M8" in s.size_labels else ("M6" if "M6" in s.size_labels else (s.size_labels[0] if s.size_labels else ""))
        self._ed_size_var.set(size_display(pick))
        self._ed_on_size_change()

    def _ed_on_size_change(self, _event=None) -> None:
        s = self._ed_std
        has = s is not None and s.has_length
        self._ed_show_length(has)
        if not has:
            self._ed_length_var.set("")
            return
        size = s.accepts_size(self._ed_size_var.get())
        lengths = s.lengths_for(size) if size else []
        self._ed_length_box.configure(values=[fmt_number(x) for x in lengths])
        if lengths and self._ed_length_var.get() not in [fmt_number(x) for x in lengths]:
            preferred = [x for x in lengths if x >= 3 * s.dims(size).get("d", 0)]
            self._ed_length_var.set(fmt_number((preferred or lengths)[0]))

    def _ed_show_length(self, show: bool) -> None:
        if show:
            self._ed_length_label.grid()
            self._ed_length_box.grid()
        else:
            self._ed_length_label.grid_remove()
            self._ed_length_box.grid_remove()

    def _ed_add_part(self) -> None:
        s = self._ed_std
        if s is None:
            self._ed_error_var.set("Сначала выберите стандарт детали из списка.")
            return
        size = s.accepts_size(self._ed_size_var.get())
        if size is None:
            self._ed_error_var.set(f"В {s.number} нет типоразмера «{self._ed_size_var.get()}».")
            return
        length = None
        if s.has_length:
            try:
                length = float(self._ed_length_var.get().replace(",", "."))
            except ValueError:
                self._ed_error_var.set(f"Для {s.number} {size_display(size)} нужна длина винта.")
                return
            if not s.length_ok(size, length):
                self._ed_error_var.set(f"Длина {length:g} мм недопустима для {s.number} {size_display(size)}.")
                return
        if sets.is_screw(s) and any(
                (o := self.catalog.standards.get(i.standard)) is not None and sets.is_screw(o) for i in self._ed_items):
            self._ed_error_var.set("В наборе уже есть винт или болт: второй добавить нельзя.")
            return
        self._ed_items.append(sets.FastenerItem(s.id, size, length))
        self._ed_error_var.set("")
        self._ed_refresh_parts()

    def _ed_refresh_parts(self) -> None:
        tree = self._ed_parts_tree
        tree.delete(*tree.get_children())
        # показываем стопкой сверху вниз; iid остаётся индексом в _ed_items (0 = нижняя деталь)
        for i in reversed(range(len(self._ed_items))):
            it = self._ed_items[i]
            s = self.catalog.standards.get(it.standard)
            text = s.names(it.size, it.length).file_stem if s else f"{it.standard} {it.size}"
            if i == self._ed_seat and len(self._ed_items) > 1:
                text += "   ◆ на плоскости"
            if it.gap and i < len(self._ed_items) - 1:
                text += f"   ↕ зазор над ней {fmt_number(it.gap)} мм"
            tree.insert("", "end", iid=str(i), text=text)
        self._ed_update_stack()

    def _ed_set(self) -> sets.FastenerSet:
        seat = min(self._ed_seat, max(len(self._ed_items) - 1, 0))
        return sets.FastenerSet(self._ed_name_var.get() or "набор", tuple(self._ed_items), seat)

    def _ed_update_stack(self) -> None:
        self._ed_draw()
        if not self._ed_items:
            self._ed_stack_var.set("Набор пуст: добавьте детали.")
            return
        try:
            tmp = self._ed_set()
            text = sets.stack_text(self.catalog.standards, tmp, top_down=True)
            warning = sets.screw_warning(self.catalog.standards, tmp)
            self._ed_stack_var.set(f"{text}\n{warning}" if warning else text)
        except sets.SetError as e:
            self._ed_stack_var.set(str(e))

    def _ed_draw(self) -> None:
        canvas = getattr(self, "_ed_canvas", None)
        if canvas is None:
            return
        if not self._ed_items:
            stack_view.draw(canvas, self.theme, None, "Добавьте детали: здесь появится, как ляжет набор")
            return
        try:
            stack_view.draw(canvas, self.theme, sets.stack_outline(self.catalog.standards, self._ed_set()))
        except sets.SetError as e:
            stack_view.draw(canvas, self.theme, None, str(e), error=True)

    def _ed_selected(self) -> int | None:
        sel = self._ed_parts_tree.selection()
        return int(sel[0]) if sel else None

    def _ed_on_part_select(self) -> None:
        i = self._ed_selected()
        if i is not None and i < len(self._ed_items):
            self._ed_gap_var.set(fmt_number(self._ed_items[i].gap))

    def _ed_set_seat(self) -> None:
        """Выбранная деталь ложится на плоскость (например шайба, а т-гайка под плоскостью)."""
        i = self._ed_selected()
        if i is None:
            self._ed_error_var.set("Выберите в списке деталь, которая ляжет на плоскость.")
            return
        self._ed_seat = i
        self._ed_error_var.set("")
        self._ed_refresh_parts()
        self._ed_parts_tree.selection_set(str(i))

    def _ed_apply_gap(self) -> None:
        """Зазор между выбранной деталью и деталью над ней (например толщина стенки профиля)."""
        i = self._ed_selected()
        if i is None:
            self._ed_error_var.set("Выберите в списке деталь, над которой нужен зазор.")
            return
        try:
            gap = float(self._ed_gap_var.get().replace(",", ".").strip() or 0)
        except ValueError:
            self._ed_error_var.set("Зазор: введите число в миллиметрах, например 5.")
            return
        if not 0.0 <= gap <= 1000.0:
            self._ed_error_var.set("Зазор должен быть от 0 до 1000 мм.")
            return
        if i == len(self._ed_items) - 1 and gap:
            self._ed_error_var.set("Над верхней деталью ничего нет: зазор задают детали, над которой стоит другая.")
            return
        self._ed_items[i] = replace(self._ed_items[i], gap=gap)
        self._ed_error_var.set("")
        self._ed_refresh_parts()
        self._ed_parts_tree.selection_set(str(i))

    def _ed_move(self, delta: int) -> None:
        """Сдвинуть выбранную деталь по стопке: +1 выше (кнопка «Вверх»), -1 ниже."""
        sel = self._ed_parts_tree.selection()
        if not sel:
            return
        i, j = int(sel[0]), int(sel[0]) + delta
        if 0 <= j < len(self._ed_items):
            self._ed_items[i], self._ed_items[j] = self._ed_items[j], self._ed_items[i]
            if self._ed_seat in (i, j):                  # пометка «на плоскости» едет вместе с деталью
                self._ed_seat = j if self._ed_seat == i else i
            self._ed_refresh_parts()
            self._ed_parts_tree.selection_set(str(j))
            self._ed_parts_tree.see(str(j))

    def _ed_remove(self) -> None:
        sel = self._ed_parts_tree.selection()
        if sel:
            i = int(sel[0])
            self._ed_items.pop(i)
            if self._ed_seat > i or self._ed_seat >= len(self._ed_items):
                self._ed_seat = max(self._ed_seat - 1, 0)
            self._ed_refresh_parts()

    def _ed_save(self) -> None:
        err = self._save_set(self._ed_name_var.get(), self._ed_items, self._ed_source, self._ed_set().seat)
        if err:
            self._ed_error_var.set(err)
        else:
            self._ed_top.destroy()

    # --- дерево ------------------------------------------------------------------------------------------------
    # --- избранное ------------------------------------------------------------------------------------------------
    def favorites(self) -> list[str]:
        """Id избранных стандартов (в порядке добавления), без тех, которых уже нет в каталоге."""
        raw = self.ctx.settings.get("favorites", [])
        return [i for i in raw if isinstance(i, str) and i in self.catalog.standards] if isinstance(raw, list) else []

    def _toggle_favorite(self) -> None:
        if self.std is None:
            return
        favs = self.favorites()
        if self.std.id in favs:
            favs.remove(self.std.id)
        else:
            favs.append(self.std.id)
        self.ctx.settings.set("favorites", favs)
        self._update_fav_button()
        self._fill_tree()                     # раскрытые группы остаются раскрытыми

    def _update_fav_button(self) -> None:
        if self.std is None:
            return
        on = self.std.id in self.favorites()
        self.fav_btn.configure(text="★ В избранном" if on else "☆ В избранное")

    # --- дерево ---------------------------------------------------------------------------------------------------
    def _open_groups(self) -> set[str]:
        """Ключи раскрытых групп и подгрупп (у подгруппы ключ «папка/подгруппа»)."""
        out: set[str] = set()
        stack = list(self.tree.get_children())
        while stack:
            iid = stack.pop()
            key = self._group_key(iid)
            if key and self.tree.item(iid, "open"):
                out.add(key)
            stack.extend(self.tree.get_children(iid))
        return out

    def _group_key(self, iid: str) -> str:
        for tag in self.tree.item(iid, "tags"):
            if str(tag).startswith("g:"):
                return str(tag)[2:]
        return ""

    def _fill_tree(self) -> None:
        """Дерево: сверху «Избранное» (копии избранных стандартов), затем папки. Все группы свёрнуты, раскрыты только те, что
        открыл пользователь; при поиске раскрываются все, где есть совпадения."""
        if self.tree.get_children() and not self._built_with_search:
            self._saved_open = self._open_groups()
        self.tree.delete(*self.tree.get_children())
        self._tree_ids.clear()
        query = self.search_var.get().strip()
        self._built_with_search = bool(query)
        found = {s.id for s in self.catalog.search(query)}

        def add_standard(parent: str, s) -> None:
            mark = "  ★" if s.origin == "user" else ""
            iid = self.tree.insert(parent, "end", text=f"{s.number}  ·  {s.kind_name}{mark}")
            self._tree_ids[iid] = s.id

        def is_open(key: str) -> bool:
            return bool(query) or key in self._saved_open

        favs = [self.catalog.standards[i] for i in self.favorites() if i in found]
        if favs:
            node = self.tree.insert("", "end", text=f"★ Избранное  ({len(favs)})", open=is_open("fav"), tags=("g:fav",))
            for s in favs:
                add_standard(node, s)
        for cid, cname in self.catalog.categories:
            standards = [s for s in self.catalog.in_category(cid) if s.id in found]
            if not standards:
                continue
            node = self.tree.insert("", "end", text=f"{cname}  ({len(standards)})", open=is_open(cid), tags=(f"g:{cid}",))
            for sid, sname, members in self.catalog.subgroups(cid, standards):
                if not sid:                                   # без подгруппы: прямо в папке (после подгрупп)
                    for s in members:
                        add_standard(node, s)
                    continue
                sub = self.tree.insert(node, "end", text=f"{sname}  ({len(members)})", open=is_open(f"{cid}/{sid}"),
                                       tags=(f"g:{cid}/{sid}",))
                for s in members:
                    add_standard(sub, s)
        if self.std is not None:
            self._focus_tree(self.std.id, reveal=bool(query))

    def _focus_tree(self, std_id: str, reveal: bool = True) -> None:
        """Выделить стандарт в дереве. Если уже выделена его копия (в избранном или в папке), остаётся она."""
        sel = self.tree.selection()
        if sel and self._tree_ids.get(sel[0]) == std_id:
            if reveal:
                self.tree.see(sel[0])
            return
        for iid, sid in self._tree_ids.items():
            if sid == std_id:
                self.tree.selection_set(iid)
                if reveal:
                    self.tree.see(iid)
                return

    def _on_tree_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if sel and sel[0] in self._tree_ids and self._tree_ids[sel[0]] != getattr(self.std, "id", None):
            self._select_standard(self._tree_ids[sel[0]])

    # --- выбор стандарта и параметров -----------------------------------------------------------------------------
    def _select_standard(self, std_id: str) -> None:
        std = self.catalog.standards[std_id]
        self.std = std
        self.ctx.settings.set("last_standard", std_id)
        self._focus_tree(std_id, reveal=False)      # группы остаются свёрнутыми: раскрывает их только пользователь или поиск
        self._update_fav_button()
        self.std_title.configure(text=f"{std.full_name} {std.number}")
        aliases = ("Аналоги: " + "; ".join(std.aliases)) if std.aliases else ""
        if std.is_renamed:
            was = std.defaults
            aliases = (aliases + "\n" if aliases else "") + f"Имена изменены вами (по стандарту: «{was[1]} {was[0]}»)"
        self.std_aliases.configure(text=aliases)
        self._manual_file = self._manual_title = False
        if std.verified:
            self.std_verified.configure(text="✓ Таблица сверена с оригиналом стандарта", foreground=self.theme.palette.ok)
        else:
            self.std_verified.configure(text="Таблица не сверена с оригиналом стандарта" if self.theme.compact else
                                        "Таблица не сверена с оригиналом стандарта (размеры из открытых источников)",
                                        foreground=self.theme.palette.muted)
        labels = std.size_labels
        self.size_box.configure(values=[size_display(x) for x in labels])
        old = self.size_var.get().replace(",", ".")
        pick = old if old in labels else ("M8" if "M8" in labels else labels[0])
        self.size_var.set(size_display(pick))
        if std.length_free:                 # деталь «в размер»: при смене стандарта длина по умолчанию, а не от прежней детали
            self.length_var.set("")
        if std.variants:                    # обязательный выбор исполнения (например покрытие профиля), первый по умолчанию
            self.class_label.configure(text=std.variant_label)
            self.class_box.configure(values=std.variant_names)
            old_variant = self.class_var.get()
            self.class_var.set(old_variant if old_variant in std.variant_names else std.variant_names[0])
        else:
            self.class_label.configure(text="Класс прочности")
            self.class_box.configure(values=[NO_CLASS, *std.classes])
            self.class_var.set(NO_CLASS)
        for widget in (self.class_label, self.class_box):
            widget.grid() if (std.classes or std.variants) else widget.grid_remove()
        self.size_box.configure(state="normal" if std.supports_custom_diameter else "readonly")
        self.length_box.configure(state="normal" if (std.length_free or std.has_length) else "readonly")
        for widget in (self.length_label, self.length_box):
            widget.grid() if std.has_length else widget.grid_remove()
        self._on_size_changed()
        self.fit_min_size()        # у разных стандартов разная высота расшифровки: окно не должно обрезать карточки

    # --- свои размеры (блок «Размеры») ---------------------------------------------------------------------------
    def _toggle_dims(self) -> None:
        self.dims_open = not self.dims_open
        if self.dims_open:
            self.dims_frame.grid()
        else:
            self.dims_frame.grid_remove()
        self._update_dims_button()
        self.fit_min_size()

    def _update_dims_button(self) -> None:
        changed = len(self._dim_changes())
        mark = f" (изменено: {changed})" if changed else ""
        self.dims_btn.configure(text=f"Размеры{mark} {'▾' if self.dims_open else '▸'}")

    def _rebuild_dim_fields(self, std: Standard, size: str) -> None:
        """Поля размеров для типоразмера со значениями таблицы (правки прежнего типоразмера сбрасываются)."""
        t = self.theme
        for child in self.dims_frame.winfo_children():
            child.destroy()
        self._dim_vars.clear()
        self._dim_labels.clear()
        self._dims_for = (std.id, size)
        self.dims_error_var.set("")
        dims = std.dims(size)
        keys = editable_keys(std, size)
        self._dim_table = {k: float(dims[k]) for k in keys}
        meanings = {key: meaning for _l, meaning, key in drawing.LEGENDS.get(std.shape, []) if key}
        if not keys:
            ttk.Label(self.dims_frame, text="У этой детали размеры не правятся", style="Card.Small.Muted.TLabel"
                      ).grid(row=0, column=0, columnspan=3, sticky="w")
        for row, key in enumerate(keys):
            label = ttk.Label(self.dims_frame, text=key, style="Card.TLabel", width=4)
            label.grid(row=row, column=0, sticky="w", padx=(0, t.px(4)))
            ttk.Label(self.dims_frame, text=meanings.get(key, ""), style="Card.Small.Muted.TLabel").grid(
                row=row, column=1, sticky="w", padx=(0, t.pad_small))
            var = tk.StringVar(value=fmt_number(dims[key]))
            entry = ttk.Entry(self.dims_frame, textvariable=var, style="Card.TEntry", width=8)
            entry.grid(row=row, column=2, sticky="e", pady=(0, t.px(2)))
            entry.bind("<KeyRelease>", lambda e: self._on_dim_edited())
            reset = ttk.Button(self.dims_frame, text="↺", style="Card.Ghost.TButton", width=2, takefocus=False,
                               command=lambda k=key: self._reset_dim(k))
            reset.grid(row=row, column=3, sticky="e", padx=(t.px(2), 0))
            self._dim_vars[key] = var
            self._dim_labels[key] = label
        n = len(keys)
        if keys:
            bottom = ttk.Frame(self.dims_frame, style="CardInner.TFrame", padding=0)
            bottom.grid(row=n, column=0, columnspan=4, sticky="ew", pady=(t.px(4), 0))
            ttk.Checkbutton(bottom, text="Пометка «нестандартный размер» в имени", variable=self.mark_var,
                            style="Card.TCheckbutton", command=self._on_dim_edited).pack(side="left")
            ttk.Button(bottom, text="Сбросить", style="Card.Ghost.TButton", command=self._reset_all_dims
                       ).pack(side="right")
            ttk.Label(self.dims_frame, textvariable=self.dims_error_var, style="Card.Small.Muted.TLabel",
                      foreground=t.palette.error, wraplength=t.px(320), justify="left"
                      ).grid(row=n + 1, column=0, columnspan=4, sticky="w")
        self._update_dims_button()

    def _dim_values(self) -> tuple[dict[str, float], list[str]]:
        """Свои значения, отличающиеся от таблицы, и ошибки ввода (не число)."""
        out: dict[str, float] = {}
        bad: list[str] = []
        for key, var in self._dim_vars.items():
            text = var.get().strip().replace(",", ".")
            try:
                value = float(text)
            except ValueError:
                bad.append(key)
                continue
            if abs(value - self._dim_table[key]) > 1e-9:
                out[key] = value
        return out, bad

    def _dim_changes(self) -> dict[str, float]:
        return self._dim_values()[0]

    def _reset_dim(self, key: str) -> None:
        if key in self._dim_vars:
            self._dim_vars[key].set(fmt_number(self._dim_table[key]))
            self._on_dim_edited()

    def _reset_all_dims(self) -> None:
        for key in self._dim_vars:
            self._dim_vars[key].set(fmt_number(self._dim_table[key]))
        self._on_dim_edited()

    def _on_dim_edited(self) -> None:
        self._update_dims_button()
        self._refresh_preview()

    def _effective_dims(self, std: Standard, size: str, length: float | None) -> dict[str, float]:
        """Размеры для чертежа и расшифровки: таблица со своими правками; ошибки правок показываются под полями."""
        changes, bad = self._dim_values()
        pal = self.theme.palette
        for key, label in self._dim_labels.items():
            label.configure(foreground=pal.error if (key in changes or key in bad) else pal.text)
        error = f"Не число: {', '.join(bad)}" if bad else ""
        try:
            dims, _ = apply_overrides(std, size, changes)
        except BuildError as e:
            dims, error = std.dims(size), error or str(e)
        if changes and not error:
            try:
                std.shape_obj.check(dims, length)
            except ShapeError as e:
                error = f"Так деталь не построить: {e}"
        self.dims_error_var.set(error)
        return dims

    def _current_size(self) -> str | None:
        return self.std.accepts_size(self.size_var.get()) if self.std else None

    def _params_changed(self) -> None:
        """Сменили длину или класс: имена снова считаются по стандарту (правка вручную относилась к прежней детали)."""
        self._manual_file = self._manual_title = False
        self._update_length_hint()
        self._refresh_preview()

    def _on_size_changed(self) -> None:
        self._manual_file = self._manual_title = False
        std, size = self.std, self._current_size()
        if not std or not size:
            if std:
                self._update_length_hint()          # введён размер, который нельзя рассчитать: сказать об этом
            return
        if self._dims_for != (std.id, size):
            self._rebuild_dim_fields(std, size)
        if std.has_length:
            lengths = std.lengths_for(size)
            self.length_box.configure(values=[fmt_number(x) for x in lengths])
            keep = self.length_var.get()
            rng = std.length_range(size)
            if rng is not None:                 # свободная длина: сохраняем введённую, пока она в пределах
                keep_ok = self._length() is not None and rng[0] <= self._length() <= rng[1]
                if not keep_ok:
                    default = std.length_default if std.length_default and rng[0] <= std.length_default <= rng[1] else None
                    self.length_var.set(fmt_number(default if default else (lengths[0] if lengths else rng[0])))
            elif keep not in [fmt_number(x) for x in lengths]:
                preferred = [x for x in lengths if x >= 3 * std.dims(size).get("d", 0)]
                self.length_var.set(fmt_number((preferred or lengths)[0]))
        self._update_length_hint()
        self._refresh_preview()

    def _update_length_hint(self) -> None:
        """Подсказка под длиной: пределы для деталей «в размер»; предупреждение, если размер не из таблицы стандарта."""
        std, size = self.std, self._current_size()
        if not std or not size:
            self.length_hint_var.set("Типоразмер не из таблицы и не может быть рассчитан: введите, например, M7" if std and std.supports_custom_diameter else "")
            self.length_hint.configure(foreground=self.theme.palette.error if std and std.supports_custom_diameter else self.theme.palette.muted)
            return
        value = self._length()
        rng = std.length_range(size)
        if rng is not None:
            ok = value is not None and rng[0] <= value <= rng[1]
            self.length_hint_var.set(f"Любая длина от {fmt_number(rng[0])} до {fmt_number(rng[1])} мм"
                                     + ("" if ok else "  ·  введите число в этих пределах"))
            self.length_hint.configure(foreground=self.theme.palette.muted if ok else self.theme.palette.error)
            return
        warnings = []
        if std.is_custom_size(size):
            warnings.append(f"диаметр {size_display(size)} не из таблицы, размеры условные")
        if std.has_length and value is not None and not std.length_ok(size, value):
            cut_hint = std.cut_hint(size, value)
            if cut_hint:
                dims = self._effective_dims(std, size, value) if self._dims_for == (std.id, size) else std.dims(size)
                left = thread_after_cut(dims, value, std.blank_length(size, value))
                if left == 0.0:
                    cut_hint += "; после обрезки резьбы не останется"
                self.length_hint_var.set(cut_hint)
                self.length_hint.configure(foreground=self.theme.palette.error)
                return
            warnings.append(f"длины {fmt_number(value)} мм нет в ряду стандарта")
            lengths = std.lengths_for(size)
            if std.blank_length(size, value) is None and lengths and value > lengths[-1]:
                warnings.append(f"из стандартного винта не сделать, длиннее {size_display(size)} x {fmt_number(lengths[-1])}")
        if warnings:
            self.length_hint_var.set("Возможно, не стандартный размер, проверьте: " + "; ".join(warnings))
            self.length_hint.configure(foreground=self.theme.palette.error)
        else:
            self.length_hint_var.set("")
            self.length_hint.configure(foreground=self.theme.palette.muted)

    def _length(self) -> float | None:
        text = self.length_var.get().replace(",", ".")
        try:
            return float(text) if self.std and self.std.has_length and text else None
        except ValueError:
            return None

    def _strength(self) -> str | None:
        value = self.class_var.get()
        return None if value in ("", NO_CLASS) or not (self.std and self.std.classes) else value

    def _variant(self) -> str | None:
        return self.class_var.get() if self.std and self.std.variants else None

    def _show_source(self) -> None:
        std = self.std
        if std is None:
            return
        text = f"{std.number}\n\nИсточник размеров:\n{std.source}"
        if std.notes:
            text += f"\n\nДопущения модели:\n{std.notes}"
        text += f"\n\nСверено с оригиналом: " + ("да" if std.verified else "нет")
        messagebox.showinfo("Источник и допущения", text, parent=self.root)

    # --- предпросмотр ---------------------------------------------------------------------------------------------
    def _refresh_preview(self) -> None:
        std, size = self.std, self._current_size()
        if not std or not size:
            return
        length = self._length()
        dims = self._effective_dims(std, size, length) if self._dims_for == (std.id, size) else std.dims(size)
        self._fill_dims(std, size, length, dims)
        try:
            names = std.names(size, length, self._strength(), self._variant())
        except KeyError:
            return
        file_stem, title = names.file_stem, names.title
        cut_from = std.cut_from(size, length)
        if self._dim_changes() and self.mark_var.get() and not (cut_from and cut_from in title):
            file_stem, title = safe_filename(file_stem + NONSTANDARD_MARK), title + NONSTANDARD_MARK
        self._file_auto, self._title_auto = file_stem, title
        if not self._manual_file:
            self.file_var.set(file_stem)
        if not self._manual_title:
            self.title_var.set(title)
        self.section_var.set(std.section_name)
        self._update_file_note()
        self._schedule_redraw()

    def _update_file_note(self) -> None:
        """Подсказка справа от имени файла: расширение и состояние папки или файла."""
        folder = Path(self.folder_var.get().strip() or ".")
        stem = safe_filename(self.file_var.get().removesuffix(".m3d"))
        note = ".m3d"
        if not folder.is_dir():
            note += "   (папки нет)"
        elif stem and (folder / f"{stem}.m3d").exists():
            note += "   (уже есть: будет заменён)"
        self.file_note_var.set(note)

    def _on_name_edited(self) -> None:
        self._manual_file = self.file_var.get() != self._file_auto
        self._manual_title = self.title_var.get() != self._title_auto
        self._update_file_note()

    def _reset_names(self) -> None:
        self._manual_file = self._manual_title = False
        self._refresh_preview()

    def _fill_dims(self, std: Standard, size: str, length: float | None, dims: dict | None = None) -> None:
        """Расшифровка размеров под чертёжом: «буква = значение» и что это, в две колонки (свои значения цветом)."""
        for child in self.legend_frame.winfo_children():
            child.destroy()
        dims = std.dims(size) if dims is None else dims
        table = std.dims(size)
        changed = {k for k, v in dims.items() if k in table and v != table[k]}
        keys = {letter: key for letter, _m, key in drawing.LEGENDS.get(std.shape, [])}
        rows = drawing.legend(std.shape, dims, length)
        per_col = (len(rows) + 1) // 2
        for i, (sym, meaning, value) in enumerate(rows):
            col, row = (0, i) if i < per_col else (2, i - per_col)
            label = ttk.Label(self.legend_frame, text=f"{sym} = {value}", style="Card.TLabel")
            if keys.get(sym) in changed:
                label.configure(foreground=self.theme.palette.error)
            label.grid(row=row, column=col, sticky="w", padx=(0, self.theme.pad_small))
            ttk.Label(self.legend_frame, text=meaning, style="Card.Small.Muted.TLabel").grid(
                row=row, column=col + 1, sticky="w", padx=(0, self.theme.pad))

    def _schedule_redraw(self) -> None:
        if self._redraw_job is not None:
            self.root.after_cancel(self._redraw_job)
        self._redraw_job = self.root.after(30, self._redraw)

    def _redraw(self) -> None:
        self._redraw_job = None
        std, size = self.std, self._current_size()
        if not std or not size or self._closing:
            return
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 50 or h < 50:
            return
        try:
            variant = std.variant(self._variant())
            fill = "#%02X%02X%02X" % variant.color if variant is not None and variant.color else None
            dims = self._effective_dims(std, size, self._length()) if self._dims_for == (std.id, size) else std.dims(size)
            d = drawing.draw(std.shape, dims, self._length(), fill=fill)
        except KeyError:
            self.canvas.delete("all")
            self.canvas.create_text(w / 2, h / 2, text="Для этой формы чертежа пока нет", fill=self.theme.palette.muted,
                                    font=self.theme.font_small)
            return
        drawing.render_tk(self.canvas, d, self.theme.palette, self.theme.font_small, w, h,
                          dpi_scale=max(1.0, self.theme.px(10) / 10))
        self.views_hint.configure(text="   ·   ".join(f"{name}: {where}" for name, where in d.caption))

    # --- действия -------------------------------------------------------------------------------------------------
    def _browse(self) -> None:
        start = self.folder_var.get() if Path(self.folder_var.get()).is_dir() else str(default_folder())
        chosen = filedialog.askdirectory(parent=self.root, initialdir=start, mustexist=False,
                                         title="Папка для сохранения детали")
        if chosen:
            self.folder_var.set(str(Path(chosen)))
            self._refresh_preview()

    def _request(self, overwrite: bool = False) -> Request:
        std, size = self.std, self._current_size()
        if std is None or size is None:
            raise BuildError("выберите стандарт и типоразмер")
        changes, bad = self._dim_values() if self._dims_for == (std.id, size) else ({}, [])
        if bad:
            raise BuildError(f"размеры {', '.join(bad)}: введите число")
        return Request(std, size, self._length(), Path(self.folder_var.get().strip()), self._strength(), self._variant(),
                       allow_custom=True, overrides=changes or None, mark_nonstandard=bool(self.mark_var.get()),
                       open_after=bool(self.open_var.get()), overwrite=overwrite,
                       file_stem=self.file_var.get() if self._manual_file else None,
                       title=self.title_var.get() if self._manual_title else None)

    def _create(self) -> None:
        if self._busy:
            return
        try:
            req = self._request()
            p = plan(req)
        except BuildError as e:
            self.log(f"Ошибка: {e}", tag="error")
            return
        if p.nonstandard or p.cut_from:
            warnings = list(p.nonstandard)
            if p.cut_from:
                warnings.append(f"нестандартная длина: делается из {p.cut_from}, "
                                f"обрезать до {fmt_number(req.length)} мм")
            text = ("Это возможно не стандартный размер, проверьте его:\n\n• " + "\n• ".join(warnings)
                    + "\n\nДеталь будет создана с этими размерами. Продолжить?")
            if not messagebox.askokcancel("Нестандартный размер", text, parent=self.root, icon="warning"):
                return
        if p.exists:
            if not messagebox.askyesno("Файл уже есть",
                                       f"Файл «{p.path.name}» уже существует.\n\nЗаменить его? Старый вариант сохранится "
                                       f"в истории изменений, замену можно будет отменить.", parent=self.root):
                return
            req = self._request(overwrite=True)
        s = self.ctx.settings
        s.set("folder", str(req.folder))
        s.set("open_after", req.open_after)

        def work(ctx) -> None:
            ctx.log(f"Создаю «{p.file_stem}»…")
            result = create_part(ctx, req)
            ctx.log(f"Готово: {result.path}", tag="ok")
            ctx.log(f"Объём {result.volume_mm3:.3f} мм³ совпал с расчётом {result.expected_mm3:.3f} мм³.", tag="muted")
            if result.opened:
                ctx.log("Деталь открыта в новой вкладке КОМПАС.", tag="muted")
            self.post("created", str(result.path))

        self.run_in_background(work, "Создание детали")

    def _on_created(self, path: str) -> None:
        self._refresh_preview()   # файл теперь существует: подсказка «будет заменён» актуальна

    def _edit_names(self) -> None:
        if self.std is not None:
            from .names import open_names_dialog
            open_names_dialog(self)

    def save_names(self, std_id: str, fields: dict[str, str] | None) -> None:
        """Запомнить свои имена стандарта (None: вернуть по умолчанию). Файл пишется через сессию отката."""
        from .catalog import serialize_name_overrides
        if self.names_file is None:
            self.log("Свои имена сохранить некуда: у мода нет папки данных.", tag="error")
            return
        overrides = {k: dict(v) for k, v in self.catalog.name_overrides.items()}
        if fields:
            overrides[std_id] = fields
        else:
            overrides.pop(std_id, None)
        text = serialize_name_overrides(overrides)
        with self.ctx.session("Свои имена в каталоге") as session:
            session.write_text(self.names_file, text)
        self.reload_catalog(quiet=True)
        self.log("Свои имена стандарта сохранены." if fields else "Имена стандарта возвращены по умолчанию.", tag="ok")

    def _custom(self) -> None:
        from .custom import open_custom_dialog
        open_custom_dialog(self)

    # --- свои детали (окно custom.py вызывает эти методы) -------------------------------------------------------------
    def open_user_folder(self) -> None:
        if self.user_dir is None:
            return
        self.user_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.user_dir))   # mkga: allow-unsafe-io (только показать папку в проводнике, файлы не меняются)

    def _open_path(self, path: str) -> None:
        try:
            os.startfile(path)             # mkga: allow-unsafe-io (открыть файл в программе по умолчанию, не меняя его)
        except OSError:
            self.open_user_folder()

    def create_template(self) -> None:
        """Заготовка своей детали на основе выбранного стандарта (новый файл в папке своих деталей, с откатом)."""
        from .custom import template_for
        if self.std is None or self.user_dir is None:
            return
        name, text = template_for(self.std)
        self.user_dir.mkdir(parents=True, exist_ok=True)
        stem, n = name[:-5], 2
        while (self.user_dir / name).exists():
            name = f"{stem}-{n}.json"
            n += 1
        target = self.user_dir / name

        def work(ctx) -> None:
            with ctx.session(f"Заготовка своей детали «{name}»") as session:
                session.write_text(target, text)
            ctx.log(f"Создана заготовка: {target}", tag="ok")
            ctx.log("Поправьте размеры и источник в файле, сохраните его и нажмите «Свои детали» → «Обновить каталог».",
                    tag="muted")
            self.post("open_path", str(target))

        self.run_in_background(work, "Создание заготовки")

    def copy_ai_prompt(self) -> None:
        from .custom import ai_prompt
        self.root.clipboard_clear()
        self.root.clipboard_append(ai_prompt(self.std))
        self.log("Инструкция для ИИ скопирована в буфер обмена: вставьте её в чат с ИИ.", tag="ok")

    def reload_catalog(self, quiet: bool = False) -> None:
        if self.builtin_dir is None:
            return
        self.catalog = load_catalog(self.builtin_dir, self.user_dir, self.names_file)
        for problem in self.catalog.problems:
            self.log(f"Каталог: {problem}", tag="error")
        self._fill_tree()
        keep = self.std.id if self.std and self.std.id in self.catalog.standards else None
        if keep or self.catalog.standards:
            self._select_standard(keep or next(iter(sorted(self.catalog.standards))))
        if not quiet:
            self.log(f"Каталог обновлён: стандартов {len(self.catalog.standards)}.", tag="ok")


def run_app(ctx, catalog: Catalog, *, version: str = "", user_dir: Path | None = None,
            builtin_dir: Path | None = None, names_file: Path | None = None) -> None:
    win = ComponentsWindow(ctx, catalog, version=version, user_dir=user_dir, builtin_dir=builtin_dir,
                           names_file=names_file)
    win.mainloop()
