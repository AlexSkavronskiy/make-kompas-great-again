"""Домашняя страница хаба: поиск, плитки установленных модов, обновления и служебные ссылки.

Страница собирается в переданном родителе, поэтому позже её можно положить и во вкладку, и в окно:

    page = HomePage(parent, theme, on_open_mod=..., on_open_service=..., on_update=...)
    page.refresh(build_tiles(installed, pinned, recent), updates_line(...))

Плитка открывается щелчком. Правая кнопка мыши открывает меню «Закрепить»/«Открепить»:
состояние сообщается необязательным callback `on_pin(mod_id, pinned)`, а страница сразу
перерисовывает плитки. Поиск фильтрует уже переданные плитки и дополнительно сообщает запрос
в `on_search(query)`: вызывающий код может пересобрать их через `home_model.build_tiles`.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Iterable

from .. import home_model
from ..home_model import HomeTile
from . import mod_icon
from .theme import LIGHT, Theme

SERVICES: tuple[tuple[str, str], ...] = (
    ("catalog", "Каталог модов"),
    ("history", "История изменений"),
    ("log", "Журнал"),
    ("settings", "Настройки"),
)


class _FallbackTheme:
    """Минимальная тема, если страницу создали без apply_theme (например, отдельная проверка)."""

    def __init__(self, widget: tk.Misc):
        try:
            scale = widget.winfo_fpixels("1i") / 96.0
        except tk.TclError:
            scale = 1.0

        def px(n: float) -> int:
            return max(1, round(n * scale))

        self.px = px
        self.pad = px(16)
        self.pad_small = px(8)
        self.palette = LIGHT
        self.compact = False

    def card(self, parent: tk.Misc, padding: int | None = None, **kw) -> ttk.Frame:
        return ttk.Frame(parent, style="Card.TFrame", padding=self.pad if padding is None else padding, **kw)


def _noop(*_args, **_kwargs) -> None:
    pass


class HomePage(ttk.Frame):
    """Домашняя страница хаба (виджет, не окно)."""

    def __init__(
        self,
        parent: tk.Misc,
        theme: Theme | None = None,
        on_open_mod: Callable[[str], None] | None = None,
        on_open_service: Callable[[str], None] | None = None,
        on_update: Callable[[], None] | None = None,
        *,
        on_pin: Callable[[str, bool], None] | None = None,
        on_search: Callable[[str], None] | None = None,
        mods_dir: str | Path | None = None,
    ):
        super().__init__(parent)
        self.theme = theme or self._find_theme(parent) or _FallbackTheme(self)
        self.on_open_mod = on_open_mod or _noop
        self.on_open_service = on_open_service or _noop
        self.on_update = on_update or _noop
        self.on_pin = on_pin or _noop
        self.on_search = on_search or _noop
        self.mods_dir = Path(mods_dir) if mods_dir is not None else None
        self._tiles: list[HomeTile] = []
        self._updates: str | None = None
        self._tile_cards: list[ttk.Frame] = []
        self._images: list[tk.PhotoImage] = []
        self._columns = 0
        self._layout_columns = 0
        self.columns = 0

        t = self.theme
        self.configure(padding=(t.pad, t.pad, t.pad, t.pad_small))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        head = self.head = ttk.Frame(self)      # хаб добавляет сюда плашку КОМПАС (колонки 3 и 4)
        head.grid(row=0, column=0, sticky="ew", pady=(0, t.pad_small))
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text="Главная", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(head, text="Поиск", style="Muted.TLabel").grid(row=0, column=1, sticky="e",
                                                                  padx=(0, t.pad_small))
        self.search_var = tk.StringVar(master=self)
        self.search_entry = ttk.Entry(head, textvariable=self.search_var, width=26)
        self.search_entry.grid(row=0, column=2, sticky="e")
        self.search_var.trace_add("write", lambda *_args: self._on_search())

        self.updates_row = ttk.Frame(self)
        self.updates_row.grid(row=1, column=0, sticky="ew", pady=(0, t.pad))
        self.updates_row.columnconfigure(0, weight=1)
        self.updates_label = ttk.Label(self.updates_row, text="", style="PillAccent.TLabel")
        self.updates_label.grid(row=0, column=0, sticky="w")
        self.update_label = self.updates_label          # короткое имя для вызывающего кода
        self.update_button = ttk.Button(self.updates_row, text="Обновить", style="Primary.TButton",
                                        command=self._update_clicked)
        self.update_button.grid(row=0, column=1, sticky="e", padx=(t.pad_small, 0))
        self.update_btn = self.update_button
        self.updates_row.grid_remove()

        self.tiles_frame = ttk.Frame(self)
        self.tiles_frame.grid(row=2, column=0, sticky="nsew")
        self.tiles_grid = self.tiles_frame
        self.tiles_frame.bind("<Configure>", self._on_tiles_configure)

        links = ttk.Frame(self)
        links.grid(row=3, column=0, sticky="ew", pady=(t.pad, 0))
        self.links: dict[str, ttk.Button] = {}
        self.service_links: dict[str, ttk.Button] = {}
        for i, (key, title) in enumerate(SERVICES):
            button = ttk.Button(links, text=title, style="Ghost.TButton",
                                command=lambda name=title: self._open_service(name))
            button.grid(row=0, column=i, sticky="w", padx=(0 if i == 0 else t.pad_small, 0))
            self.links[title] = button
            self.service_links[key] = button

        self.empty_label = ttk.Label(self.tiles_frame, text="Установленных модов пока нет",
                                     style="Muted.TLabel", anchor="center", justify="center")

    @property
    def tile_frames(self) -> list[ttk.Frame]:
        """Карточки плиток в текущем порядке (для вызывающего кода и проверок)."""
        return list(self._tile_cards)

    # --- тема ---------------------------------------------------------------------------------
    @staticmethod
    def _find_theme(parent: tk.Misc) -> Theme | None:
        try:
            return getattr(parent.winfo_toplevel(), "_mkga_theme", None)
        except (AttributeError, tk.TclError):
            return None

    # --- обновление содержимого ---------------------------------------------------------------
    def refresh(self, tiles: Iterable[HomeTile], updates_line: str | None = None) -> None:
        """Показать плитки и строку обновлений (None или пустая строка: строку скрыть)."""
        self._tiles = [self._coerce_tile(tile) for tile in (tiles or [])]
        self._updates = updates_line
        self._render_tiles()
        self._show_updates(updates_line)

    @staticmethod
    def _coerce_tile(item: object) -> HomeTile:
        if isinstance(item, HomeTile):
            return item
        if isinstance(item, dict):
            mod_id = str(item.get("mod_id", item.get("id", "")))
            return HomeTile(mod_id=mod_id, name=str(item.get("name", mod_id)),
                            description=home_model._one_line(item.get("description", "")),
                            icon=str(item.get("icon", "") or ""), pinned=bool(item.get("pinned", False)),
                            last_opened=item.get("last_opened"))
        return HomeTile(mod_id=str(getattr(item, "mod_id", getattr(item, "id", ""))),
                        name=str(getattr(item, "name", "")),
                        description=home_model._one_line(getattr(item, "description", "")),
                        icon=str(getattr(item, "icon", "") or ""),
                        pinned=bool(getattr(item, "pinned", False)),
                        last_opened=getattr(item, "last_opened", None))

    def _show_updates(self, text: str | None) -> None:
        if text:
            self.updates_label.configure(text=str(text))
            self.updates_row.grid()
        else:
            self.updates_label.configure(text="")
            self.updates_row.grid_remove()

    def visible_tiles(self) -> list[HomeTile]:
        """Плитки, которые должны быть видны при текущем поиске."""
        words = home_model._query_words(self.search_var.get())
        if not words:
            return list(self._tiles)
        return [tile for tile in self._tiles
                if home_model._matches(tile.mod_id, tile.name, tile.description, words)]

    def _on_search(self, _event=None) -> None:
        # on_search может синхронно вызвать refresh(); локальная фильтрация после него не мешает.
        self.on_search(self.search_var.get())
        self._render_tiles()

    def _render_tiles(self) -> None:
        for card in self._tile_cards:
            card.destroy()
        self._tile_cards = []
        self._images = []
        tiles = self.visible_tiles()
        if not tiles:
            self.empty_label.grid(row=0, column=0, sticky="nsew", pady=self.theme.pad)
            self.empty_label.configure(
                text="Ничего не найдено" if self.search_var.get().strip() else "Установленных модов пока нет")
        else:
            self.empty_label.grid_remove()
        for tile in tiles:
            self._tile_cards.append(self._build_tile(tile))
        self._layout_tiles()

    def _build_tile(self, tile: HomeTile) -> ttk.Frame:
        t = self.theme
        card = t.card(self.tiles_frame)
        card.configure(width=t.px(220), height=t.px(126))
        card.grid_propagate(False)
        card.columnconfigure(1, weight=1)
        photo = self._tile_icon(tile, t.px(44))
        if photo is not None:
            icon = ttk.Label(card, image=photo, style="Card.TLabel")
            icon.grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, t.pad_small))
            card.image = photo  # type: ignore[attr-defined]
        name = ttk.Label(card, text=tile.name, style="Card.Heading.TLabel",
                         wraplength=t.px(150), justify="left")
        name.grid(row=0, column=1, sticky="ew")
        description = ttk.Label(card, text=self._one_line(tile.description, t.px(150)),
                                style="Card.Muted.TLabel", justify="left")
        description.grid(row=1, column=1, sticky="new", pady=(t.pad_small // 2, 0))
        if tile.pinned:
            pin = ttk.Label(card, text="Закреплено", style="Card.Small.Muted.TLabel")
            pin.grid(row=2, column=0, columnspan=2, sticky="sw", pady=(t.pad_small, 0))
        else:
            pin = None
        widgets = [card, name, description] + ([pin] if pin is not None else [])
        if photo is not None:
            widgets.append(icon)
        for widget in widgets:
            widget.bind("<Button-1>", lambda _event, mod_id=tile.mod_id: self._open_mod(mod_id))
            widget.bind("<Button-3>", lambda event, item=tile: self._show_tile_menu(event, item))
            widget.bind("<Button-2>", lambda event, item=tile: self._show_tile_menu(event, item))
        card.tile = tile  # type: ignore[attr-defined]
        return card

    def _one_line(self, text: str, width: int) -> str:
        """Одна строка: слишком длинное описание обрезается с многоточием, а не переносится."""
        if not text:
            return ""
        try:
            fnt = tkfont.nametofont("TkDefaultFont")
            if fnt.measure(text) <= width:
                return text
            ellipsis = "…"
            lo, hi, best = 0, len(text), ellipsis
            while lo <= hi:
                middle = (lo + hi) // 2
                candidate = text[:middle].rstrip() + ellipsis
                if fnt.measure(candidate) <= width:
                    best, lo = candidate, middle + 1
                else:
                    hi = middle - 1
            return best
        except tk.TclError:
            return text

    def _tile_icon(self, tile: HomeTile, size: int) -> tk.PhotoImage | None:
        try:
            if isinstance(tile.icon, mod_icon.IconChoice):
                choice = tile.icon
            elif self.mods_dir is not None:
                choice = mod_icon.choose_icon(self.mods_dir / tile.mod_id, tile.mod_id)
            else:
                choice = mod_icon.IconChoice(mod_icon.BADGE, tile.mod_id)
            photo = tk.PhotoImage(master=self, data=mod_icon.base64_png(choice, size))
        except (tk.TclError, ValueError, OSError):
            return None
        self._images.append(photo)
        return photo

    # --- раскладка плиток ---------------------------------------------------------------------
    def _columns_for_width(self, width: int) -> int:
        t = self.theme
        tile = t.px(220) + t.pad_small
        return max(1, int(max(1, width) // max(1, tile)))

    def _on_tiles_configure(self, event=None) -> None:
        width = int(getattr(event, "width", 0) or self.tiles_frame.winfo_width())
        columns = self._columns_for_width(width)
        if columns != self._columns:
            self._columns = columns
            self.columns = columns
            self._layout_tiles()

    def _layout_tiles(self) -> None:
        if not self._tile_cards:
            return
        columns = self._columns or self._columns_for_width(self.tiles_frame.winfo_width())
        self._columns = self.columns = columns
        for column in range(max(self._layout_columns, columns)):   # лишние столбцы больше не растягиваются
            self.tiles_frame.columnconfigure(column, weight=0, uniform="")
        for column in range(columns):
            self.tiles_frame.columnconfigure(column, weight=1, uniform="home-tiles")
        self._layout_columns = columns
        for index, card in enumerate(self._tile_cards):
            card.grid(row=index // columns, column=index % columns, sticky="nsew",
                      padx=self.theme.pad_small // 2, pady=self.theme.pad_small // 2)

    # --- действия -----------------------------------------------------------------------------
    def _open_mod(self, mod_id: str) -> None:
        self.on_open_mod(mod_id)

    def _open_service(self, name: str) -> None:
        self.on_open_service(name)

    def _update_clicked(self) -> None:
        self.on_update()

    def _show_tile_menu(self, event, tile: HomeTile) -> str:
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label="Открепить" if tile.pinned else "Закрепить",
                         command=lambda: self._toggle_pin(tile.mod_id))
        self._context_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _toggle_pin(self, mod_id: str) -> None:
        tile = next((item for item in self._tiles if item.mod_id == mod_id), None)
        if tile is None:
            return
        pinned = not tile.pinned
        self._tiles = [HomeTile(mod_id=item.mod_id, name=item.name, description=item.description,
                                icon=item.icon, pinned=pinned if item.mod_id == mod_id else item.pinned,
                                last_opened=item.last_opened) for item in self._tiles]
        self._render_tiles()
        self.on_pin(mod_id, pinned)