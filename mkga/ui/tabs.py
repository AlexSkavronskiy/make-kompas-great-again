"""Полоса вкладок MKGA (T10): домашняя вкладка, вкладки модов, прокрутка, перетаскивание.

Виджет самостоятельный: он не знает ни о модах, ни о страницах окна. Владелец передаёт обработчики
в конструктор и сам решает, что показывать при выборе, закрытии и переносе вкладки. Рисование идёт
на tk.Canvas цветами палитры MKGA (mkga/ui/theme.py), скругления и значок домика рисует
mkga/ui/raster.py. Все размеры задаются через theme.px().

Поведение:
  * вкладки сжимаются до минимальной ширины, затем появляются стрелки прокрутки;
  * длинный заголовок сокращается многоточием;
  * перетаскивание внутри полосы меняет порядок (on_reorder), вниз или вверх дальше theme.px(30)
    вызывает on_tear_off;
  * правая кнопка мыши вызывает on_context, средняя закрывает вкладку;
  * смена палитры подхватывается через refresh_theme(), как у остальных самодельных виджетов.
"""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Hashable

from . import raster
from .theme import LIGHT, make_photo

MIN_TAB_W = 110          # минимальная ширина обычной вкладки, «пиксели при 96 DPI»
MAX_TAB_W = 220
HOME_TAB_W = 44          # вкладка с пустым заголовком: только домик
STRIP_H = 38
ARROW_W = 28
NEW_W = 36
GAP = 2
PAD_X = 12
DRAG_START = 4           # порог начала перетаскивания мышью
TEAR_DISTANCE = 30       # отрыв: дальше этого расстояния по вертикали от полосы


@dataclass
class _Tab:
    key: Hashable
    title: str
    icon: tk.PhotoImage | None = None
    closable: bool = True
    dirty: bool = False
    x0: int = 0
    x1: int = 0
    width: int = 0


class TabStrip(ttk.Frame):
    """Полоса вкладок. Ключи вкладок произвольные, но должны быть хешируемыми и уникальными."""

    def __init__(
        self,
        master: tk.Misc | None = None,
        *,
        on_select: Callable[[Hashable], None] | None = None,
        on_close: Callable[[Hashable], None] | None = None,
        on_new: Callable[[], None] | None = None,
        on_reorder: Callable[[list], None] | None = None,
        on_tear_off: Callable[[Hashable, int, int], None] | None = None,
        on_context: Callable[[Hashable, tk.Event], None] | None = None,
        content_bg: str | None = None,
        background: str | None = None,
        **kwargs,
    ):
        super().__init__(master, **kwargs)
        self.on_select = on_select
        self.on_close = on_close
        self.on_new = on_new
        self.on_reorder = on_reorder
        self.on_tear_off = on_tear_off
        self.on_context = on_context
        self._content_override = content_bg
        self._background_override = background

        self._order: list[Hashable] = []
        self._tabs: dict[Hashable, _Tab] = {}
        self._selected: Hashable | None = None
        self._offset = 0
        self._hover: tuple[str, Hashable | None] | None = None
        self._press: dict | None = None
        self._layout: dict = {}
        self._theme_obj = None
        self._palette = LIGHT
        self._px_fn = lambda n: max(1, int(n))
        self._strip_bg = background or LIGHT.surface
        self._content_bg = content_bg or LIGHT.bg
        self._font = tkfont.nametofont("TkDefaultFont")
        self._font_arrow = self._font
        self._font_plus = self._font
        self._font_home = self._font
        self._photos: dict[tuple, tk.PhotoImage] = {}
        self._photo_used: set[tuple] = set()
        self._shortcut_toplevels: set[int] = set()
        self.shortcuts: dict[str, Callable] = {}   # сочетание -> обработчик (для тестов и меню)

        self._canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, relief="flat")
        self.canvas = self._canvas
        self._canvas.pack(fill="both", expand=True)
        self._bind_events()
        self.refresh_theme()

    # ------------------------------------------------------------------ публичный API
    def add(self, key: Hashable, title: str, icon: tk.PhotoImage | None = None,
            closable: bool = True, index: int | None = None) -> None:
        """Добавить вкладку. Пустой заголовок означает домашнюю вкладку: рисуется домик."""
        if key in self._tabs:
            raise ValueError(f"вкладка {key!r} уже есть")
        tab = _Tab(key=key, title=str(title), icon=icon, closable=bool(closable))
        self._tabs[key] = tab
        if index is None:
            self._order.append(key)
        else:
            pos = max(0, min(int(index), len(self._order)))
            self._order.insert(pos, key)
        if self._selected is None:
            self._selected = key
        self._redraw()

    def remove(self, key: Hashable) -> None:
        """Убрать вкладку. Если она была выбрана, выбирается соседняя, on_select при этом не вызывается."""
        if key not in self._tabs:
            raise KeyError(key)
        index = self._order.index(key)
        del self._order[index]
        del self._tabs[key]
        if self._hover is not None and self._hover[1] == key:
            self._hover = None
        if self._press is not None and self._press.get("key") == key:
            self._press = None
        if self._selected == key:
            self._selected = None
            if self._order:
                self._selected = self._order[min(index, len(self._order) - 1)]
                self._ensure_visible(self._selected)
        self._redraw()

    def select(self, key: Hashable | None) -> None:
        """Выбрать вкладку программно, без вызова on_select. key=None снимает выбор."""
        if key is None:
            self._selected = None
            self._redraw()
            return
        if key not in self._tabs:
            raise KeyError(key)
        self._selected = key
        self._ensure_visible(key)
        self._redraw()

    def selected(self) -> Hashable | None:
        return self._selected

    def keys(self) -> list[Hashable]:
        return list(self._order)

    def set_title(self, key: Hashable, title: str) -> None:
        tab = self._tab(key)
        tab.title = str(title)
        if key == self._selected:
            self._ensure_visible(key)
        self._redraw()

    def set_dirty(self, key: Hashable, dirty: bool) -> None:
        """Признак несохранённых изменений: точка вместо крестика, пока указатель не над вкладкой."""
        tab = self._tab(key)
        tab.dirty = bool(dirty)
        self._redraw()

    def set_icon(self, key: Hashable, icon: tk.PhotoImage | None) -> None:
        tab = self._tab(key)
        tab.icon = icon
        if key == self._selected:
            self._ensure_visible(key)
        self._redraw()

    def bind_shortcuts(self, toplevel: tk.Misc) -> None:
        """Ctrl+Tab, Ctrl+Shift+Tab, Ctrl+W и Ctrl+T для окна-владельца."""
        if id(toplevel) in self._shortcut_toplevels:
            return
        self._shortcut_toplevels.add(id(toplevel))
        def step(delta: int):
            def handler(_event=None):
                keys = self._order
                if keys:
                    if self._selected in keys:
                        index = keys.index(self._selected)
                    else:
                        index = -1 if delta > 0 else 0
                    key = keys[(index + delta) % len(keys)]
                    if key != self._selected:
                        self.select(key)
                        self._call(self.on_select, key)
                return "break"
            return handler

        def close(_event=None):
            key = self._selected
            tab = self._tabs.get(key)
            if tab is not None and tab.closable:
                self._call(self.on_close, key)
            return "break"

        def new(_event=None):
            self._call(self.on_new)
            return "break"

        for sequence, handler in (
            ("<Control-Tab>", step(1)),
            ("<Control-Shift-Tab>", step(-1)),
            ("<Control-ISO_Left_Tab>", step(-1)),
            ("<Control-w>", close),
            ("<Control-W>", close),
            ("<Control-t>", new),
            ("<Control-T>", new),
        ):
            self.shortcuts[sequence] = handler
            try:
                toplevel.bind(sequence, handler, add="+")
            except tk.TclError:
                pass    # ISO_Left_Tab есть только в X11 (Linux), в Windows Tk такого имени клавиши не знает

    def drop_target_at(self, x_root: int, y_root: int) -> bool:
        """True, если точка экрана находится над полосой: сюда можно вернуть перетаскиваемую вкладку."""
        try:
            if not self.winfo_viewable():
                return False
            x0, y0 = self.winfo_rootx(), self.winfo_rooty()
            return (x0 <= x_root < x0 + self.winfo_width()
                    and y0 <= y_root < y0 + self.winfo_height())
        except tk.TclError:
            return False

    def insert_index_at(self, x_root: int) -> int:
        """Позиция вставки вкладки под координатой экрана: от 0 до числа вкладок."""
        self._compute_layout()
        layout = self._layout
        x = x_root - self._canvas.winfo_rootx()
        if not self._order:
            return 0
        if x < layout["view_x0"]:
            return 0
        if x >= layout["view_x1"]:
            return len(self._order)
        content_x = x - layout["view_x0"] + self._offset
        for index, key in enumerate(self._order):
            tab = self._tabs[key]
            if content_x < (tab.x0 + tab.x1) / 2.0:
                return index
        return len(self._order)

    def _drag_index_at(self, x_root: int) -> int:
        """Индекс вкладки под указателем при перетаскивании: наехали на соседнюю, встали на её место."""
        if not self._order:
            return 0
        self._compute_layout()
        layout = self._layout
        x = x_root - self._canvas.winfo_rootx()
        if layout["view_x0"] <= x < layout["view_x1"]:
            content_x = x - layout["view_x0"] + self._offset
            for index, key in enumerate(self._order):
                tab = self._tabs[key]
                if tab.x0 <= content_x < tab.x1:
                    return index
        index = self.insert_index_at(x_root)
        return max(0, min(index, len(self._order) - 1))

    def elide_title(self, title: str, max_width: int) -> str:
        """Сократить заголовок многоточием, чтобы он помещался в max_width пикселей."""
        if max_width <= 0:
            return ""
        if self._measure(title) <= max_width:
            return title
        ellipsis = "…"
        if self._measure(ellipsis) > max_width:
            return ""
        low, high = 0, len(title)
        while low < high:
            middle = (low + high + 1) // 2
            if self._measure(title[:middle].rstrip() + ellipsis) <= max_width:
                low = middle
            else:
                high = middle - 1
        return title[:low].rstrip() + ellipsis

    # короткие имена для вызывающего кода и тестов
    _elide = elide_title
    _elide_title = elide_title

    def refresh_theme(self) -> None:
        """Перечитать палитру и шрифты из темы окна и перерисоваться."""
        self._sync_theme(self._find_theme())
        self._redraw()

    @property
    def overflow(self) -> bool:
        """Вкладки не помещаются: показаны стрелки прокрутки."""
        return bool(self._layout.get("overflow"))

    @property
    def scroll_offset(self) -> int:
        return self._offset

    # ------------------------------------------------------------------ тема и размеры
    def _find_theme(self):
        widget = self
        while widget is not None:
            theme = getattr(widget, "_mkga_theme", None)
            if theme is not None:
                return theme
            widget = getattr(widget, "master", None)
        return None

    def _sync_theme(self, theme) -> None:
        if theme is not None and theme is self._theme_obj:
            return
        self._theme_obj = theme
        if theme is None:
            self._palette = LIGHT
            try:
                scale = self.winfo_fpixels("1i") / 96.0
            except tk.TclError:
                scale = 1.0
            self._px_fn = lambda n: max(1, round(n * scale))
        else:
            self._palette = theme.palette
            self._px_fn = theme.px
        self._strip_bg = self._background_override or self._palette.surface
        self._content_bg = self._content_override or self._palette.bg
        self._font = tkfont.nametofont("TkDefaultFont")
        try:
            family = self._font.actual("family")
            size = int(self._font.actual("size"))
            self._font_arrow = tkfont.Font(self, family=family, size=size + 4)
            self._font_plus = tkfont.Font(self, family=family, size=size + 5)
            self._font_home = theme.font_title if theme is not None else self._font
        except tk.TclError:
            self._font_arrow = self._font_plus = self._font_home = self._font
        self._photos.clear()
        self._canvas.configure(background=self._strip_bg, height=self._px(STRIP_H))

    def _px(self, value: float) -> int:
        return self._px_fn(value)

    def _measure(self, text: str) -> int:
        try:
            return int(self._font.measure(text))
        except tk.TclError:
            return len(text) * 8

    # ------------------------------------------------------------------ раскладка
    def _compute_layout(self) -> None:
        width = max(1, self._canvas.winfo_width())
        height = max(1, self._canvas.winfo_height())
        plus_w = min(self._px(NEW_W), width)
        area_x1 = max(0, width - plus_w)
        arrow = min(self._px(ARROW_W), area_x1 // 2)
        gap = self._px(GAP)
        count = len(self._order)

        desired: dict[Hashable, int] = {}
        minimal: dict[Hashable, int] = {}
        for key in self._order:
            tab = self._tabs[key]
            minimal[key] = self._px(HOME_TAB_W) if tab.title == "" else self._px(MIN_TAB_W)
            desired[key] = self._desired_width(tab)

        min_total = sum(minimal.values()) + gap * max(0, count - 1)
        overflow = count > 0 and min_total > area_x1
        if overflow:
            view_x0, view_x1 = arrow, max(arrow, area_x1 - arrow)
        else:
            view_x0, view_x1 = 0, area_x1
        available = max(0, view_x1 - view_x0)

        if overflow:
            widths = minimal
        else:
            widths = self._fit_widths(desired, minimal, available)

        x = 0
        for key in self._order:
            tab = self._tabs[key]
            tab.x0 = x
            tab.width = widths[key]
            tab.x1 = x + tab.width
            x += tab.width + gap
        content_w = max(0, x - gap) if count else 0
        max_offset = max(0, content_w - available) if overflow else 0
        self._offset = max(0, min(self._offset, max_offset)) if overflow else 0
        # «+» стоит сразу за вкладками, а при переполнении закреплён справа за стрелкой.
        plus_w = min(self._px(NEW_W), width)
        if overflow:
            plus_x = area_x1
        else:
            plus_x = min(area_x1, content_w + (gap if count else 0))
        self._layout = {
            "w": width, "h": height, "plus_x": plus_x, "plus_w": plus_w,
            "area_x1": area_x1, "arrow": arrow, "view_x0": view_x0, "view_x1": view_x1,
            "overflow": overflow, "content_w": content_w, "max_offset": max_offset,
        }

    def _desired_width(self, tab: _Tab) -> int:
        if tab.title == "":
            return self._px(HOME_TAB_W)
        width = self._px(PAD_X) + self._measure(tab.title) + self._px(8)
        if tab.icon is not None:
            icon_w, _icon_h = self._icon_size(tab.icon)
            if icon_w:
                width += icon_w + self._px(6)
        if tab.closable or tab.dirty:
            width += self._close_width()
        return min(self._px(MAX_TAB_W), max(self._px(MIN_TAB_W), width))

    def _fit_widths(self, desired: dict, minimal: dict, available: int) -> dict:
        """Ужать вкладки до доступной ширины, но не ниже minimal (сумма minimal помещается)."""
        widths = dict(desired)
        count = len(widths)
        if count == 0:
            return widths
        gap = self._px(GAP)
        excess = sum(widths.values()) + gap * (count - 1) - available
        while excess > 0:
            capacities = {key: widths[key] - minimal[key] for key in widths if widths[key] > minimal[key]}
            capacity = sum(capacities.values())
            if capacity <= 0:
                break
            changed = 0
            for key, cap in capacities.items():
                if excess <= 0:
                    break
                cut = min(cap, max(1, round(excess * cap / capacity)))
                widths[key] -= cut
                excess -= cut
                changed += cut
            if changed <= 0:
                break
        return widths

    def _ensure_visible(self, key: Hashable) -> None:
        self._compute_layout()
        if not self._layout.get("overflow") or key not in self._tabs:
            return
        tab = self._tabs[key]
        view_w = self._layout["view_x1"] - self._layout["view_x0"]
        if tab.x0 < self._offset:
            self._offset = tab.x0
        elif tab.x1 > self._offset + view_w:
            self._offset = tab.x1 - view_w
        self._offset = max(0, min(self._offset, self._layout["max_offset"]))

    def _tab(self, key: Hashable) -> _Tab:
        if key not in self._tabs:
            raise KeyError(key)
        return self._tabs[key]

    def _tab_rect(self, key: Hashable) -> tuple[int, int, int, int]:
        self._compute_layout()
        tab = self._tab(key)
        layout = self._layout
        x0 = layout["view_x0"] + tab.x0 - self._offset
        return x0, self._tab_y0(key), x0 + tab.width, layout["h"]

    def _tab_y0(self, key: Hashable) -> int:
        return 0 if key == self._selected else self._px(4)

    def _icon_size(self, icon: tk.PhotoImage) -> tuple[int, int]:
        try:
            return int(icon.width()), int(icon.height())
        except (tk.TclError, AttributeError):
            return 0, 0

    def _close_width(self) -> int:
        return self._px(28)

    def _close_geometry(self, key: Hashable, x0: int | None = None) -> tuple[int, int, int, int] | None:
        """Координаты крестика: (лево, право, лево зоны нажатия, право зоны нажатия)."""
        tab = self._tab(key)
        if not (tab.closable or tab.dirty):
            return None
        if x0 is None:
            x0 = self._tab_rect(key)[0]
        right = x0 + tab.width - self._px(8)
        left = right - self._px(16)
        return left, right, left - self._px(4), right + self._px(4)

    def _close_kind(self, key: Hashable) -> str:
        tab = self._tab(key)
        if not (tab.closable or tab.dirty):
            return ""
        hovered = self._hover is not None and self._hover[1] == key and self._hover[0] in ("tab", "close")
        if tab.dirty and not hovered:
            return "dot"
        if tab.closable:
            return "cross"
        return "dot"

    # ------------------------------------------------------------------ рисование
    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        theme = self._find_theme()
        if theme is not self._theme_obj and (theme is not None or self._theme_obj is not None):
            self._sync_theme(theme)
        self._compute_layout()
        canvas = self._canvas
        palette = self._palette
        layout = self._layout
        self._photo_used = set()
        canvas.delete("all")
        canvas.configure(background=self._strip_bg)
        width, height = layout["w"], layout["h"]
        canvas.create_line(0, height - 1, width, height - 1, fill=palette.border)
        for key in self._order:
            self._draw_tab(key)
        self._draw_arrows()
        if len(self._photos) > len(self._photo_used) + 8:
            for key in list(self._photos):
                if key not in self._photo_used:
                    del self._photos[key]

    def _draw_tab(self, key: Hashable) -> None:
        tab = self._tabs[key]
        layout = self._layout
        palette = self._palette
        x0 = layout["view_x0"] + tab.x0 - self._offset
        y0 = self._tab_y0(key)
        x1, y1 = x0 + tab.width, layout["h"]
        if x1 < layout["view_x0"] or x0 > layout["view_x1"]:
            return
        selected = key == self._selected
        hovered = self._hover is not None and self._hover[1] == key and self._hover[0] in ("tab", "close")
        if selected:
            photo = self._tab_photo(x1 - x0, y1 - y0, self._content_bg, palette.border)
            self._canvas.create_image(x0, y0, image=photo, anchor="nw")
        elif hovered:
            photo = self._tab_photo(x1 - x0, y1 - y0, palette.accent_soft, None)
            self._canvas.create_image(x0, y0, image=photo, anchor="nw")

        foreground = palette.text if selected or hovered else palette.muted
        center_y = (y0 + y1) // 2
        if tab.title == "":
            if tab.icon is not None:
                self._canvas.create_image((x0 + x1) // 2, center_y, image=tab.icon, anchor="center")
            else:
                self._canvas.create_text((x0 + x1) // 2, center_y, text="⌂",
                                         font=self._font_home, fill=foreground, anchor="center")
        else:
            text_x = x0 + self._px(PAD_X)
            if tab.icon is not None:
                icon_w, _icon_h = self._icon_size(tab.icon)
                if icon_w:
                    self._canvas.create_image(text_x, center_y, image=tab.icon, anchor="w")
                    text_x += icon_w + self._px(6)
            close_space = self._close_width() if (tab.closable or tab.dirty) else 0
            max_width = x1 - self._px(8) - close_space - text_x
            title = self.elide_title(tab.title, max_width)
            if title:
                self._canvas.create_text(text_x, center_y, text=title, font=self._font,
                                         fill=foreground, anchor="w")
        self._draw_close(key, x0)

    def _draw_close(self, key: Hashable, x0: int) -> None:
        kind = self._close_kind(key)
        geometry = self._close_geometry(key, x0)
        if not kind or geometry is None:
            return
        left, right, _hit_left, _hit_right = geometry
        center_x = (left + right) // 2
        center_y = (self._tab_y0(key) + self._layout["h"]) // 2
        palette = self._palette
        if kind == "dot":
            radius = self._px(3)
            self._canvas.create_oval(center_x - radius, center_y - radius,
                                     center_x + radius, center_y + radius,
                                     fill=palette.accent, outline="")
            return
        if self._hover == ("close", key):
            size = self._px(20)
            photo = self._pill_photo(size, size, palette.border)
            self._canvas.create_image(center_x - size // 2, center_y - size // 2,
                                      image=photo, anchor="nw")
        radius = self._px(4)
        color = palette.text if self._hover == ("close", key) else palette.muted
        width = max(1, self._px(1.3))
        self._canvas.create_line(center_x - radius, center_y - radius,
                                 center_x + radius, center_y + radius,
                                 fill=color, width=width, capstyle=tk.ROUND)
        self._canvas.create_line(center_x - radius, center_y + radius,
                                 center_x + radius, center_y - radius,
                                 fill=color, width=width, capstyle=tk.ROUND)

    def _draw_arrows(self) -> None:
        layout = self._layout
        if not layout["overflow"]:
            self._draw_new_button()
            return
        palette = self._palette
        arrow = layout["arrow"]
        height = layout["h"]
        for kind, x0, text in (("left", 0, "‹"), ("right", layout["area_x1"] - arrow, "›")):
            if arrow <= 0:
                continue
            hovered = self._hover == (kind, None)
            self._canvas.create_rectangle(x0, 0, x0 + arrow, height,
                                          fill=self._strip_bg, outline="")
            if hovered:
                photo = self._pill_photo(max(1, arrow - self._px(4)), max(1, height - self._px(12)),
                                         palette.accent_soft)
                self._canvas.create_image(x0 + self._px(2), self._px(6), image=photo, anchor="nw")
            disabled = ((kind == "left" and self._offset <= 0)
                        or (kind == "right" and self._offset >= layout["max_offset"]))
            color = palette.disabled_text if disabled else palette.text if hovered else palette.muted
            self._canvas.create_text(x0 + arrow / 2, height / 2, text=text,
                                     font=self._font_arrow, fill=color, anchor="center")
        self._draw_new_button()

    def _draw_new_button(self) -> None:
        layout = self._layout
        x0, x1 = layout["plus_x"], layout["plus_x"] + layout["plus_w"]
        if x1 <= x0:
            return
        palette = self._palette
        hovered = self._hover == ("plus", None)
        self._canvas.create_rectangle(x0, 0, x1, layout["h"], fill=self._strip_bg, outline="")
        if hovered and self.on_new is not None:
            photo = self._pill_photo(max(1, x1 - x0 - self._px(4)), max(1, layout["h"] - self._px(12)),
                                     palette.accent_soft)
            self._canvas.create_image(x0 + self._px(2), self._px(6), image=photo, anchor="nw")
        color = palette.text if hovered and self.on_new is not None else palette.muted
        if self.on_new is None:
            color = palette.disabled_text
        self._canvas.create_text((x0 + x1) / 2, layout["h"] / 2, text="+",
                                 font=self._font_plus, fill=color, anchor="center")

    def _photo(self, key: tuple, make: Callable[[], tk.PhotoImage]) -> tk.PhotoImage:
        photo = self._photos.get(key)
        if photo is None:
            photo = make()
            self._photos[key] = photo
        self._photo_used.add(key)
        return photo

    def _tab_photo(self, width: int, height: int, fill: str, border: str | None) -> tk.PhotoImage:
        """Скруглённые верхние углы, низ прямой: выбранная вкладка сливается с содержимым."""
        radius = min(self._px(8), max(0, (width - 2) // 2), max(0, (height - 2) // 2))
        key = ("tab", width, height, radius, fill, border or "", self._palette.name)

        def make() -> tk.PhotoImage:
            side = 2 * radius + 2
            image = raster.Image(side, height)
            if border:
                image.rrect(0, 0, side, height, radius, border)
                image.rrect(0, radius, side, max(1, height - radius), 0, border)
                bw = max(1, self._px(1))
                inner = side - 2 * bw
                if inner >= 1 and height - bw >= 1:
                    image.rrect(bw, bw, inner, height - bw, max(0, radius - bw), fill)
                    image.rrect(bw, radius, inner, max(1, height - radius), 0, fill)
            else:
                image.rrect(0, 0, side, height, radius, fill)
                image.rrect(0, radius, side, max(1, height - radius), 0, fill)
            if width == side:
                return tk.PhotoImage(master=self._canvas, data=image.to_base64_png())
            return make_photo(self._canvas, image, (radius, width, height))

        return self._photo(key, make)

    def _pill_photo(self, width: int, height: int, fill: str) -> tk.PhotoImage:
        width, height = max(1, width), max(1, height)
        radius = min(self._px(6), width // 2, height // 2)
        key = ("pill", width, height, radius, fill, self._palette.name)

        def make() -> tk.PhotoImage:
            image = raster.Image(width, height)
            image.rrect(0, 0, width, height, radius, fill)
            return tk.PhotoImage(master=self._canvas, data=image.to_base64_png())

        return self._photo(key, make)

    # ------------------------------------------------------------------ мышь и прокрутка
    def _bind_events(self) -> None:
        canvas = self._canvas
        canvas.bind("<Configure>", lambda _event: self._redraw())
        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", self._on_leave)
        canvas.bind("<ButtonPress-1>", self._on_press)
        canvas.bind("<B1-Motion>", self._on_drag)
        canvas.bind("<ButtonRelease-1>", self._on_release)
        canvas.bind("<ButtonPress-2>", self._on_middle)
        canvas.bind("<ButtonPress-3>", self._on_context)
        canvas.bind("<MouseWheel>", self._on_wheel)
        canvas.bind("<Button-4>", lambda _event: self._wheel_button(-1))
        canvas.bind("<Button-5>", lambda _event: self._wheel_button(1))

    def _hit(self, x: int, y: int) -> tuple[str | None, Hashable | None]:
        self._compute_layout()
        layout = self._layout
        if y < 0 or y >= layout["h"]:
            return None, None
        if layout["plus_x"] <= x < layout["plus_x"] + layout["plus_w"]:
            return "plus", None
        if layout["overflow"]:
            arrow = layout["arrow"]
            if arrow > 0 and x < arrow:
                return "left", None
            if arrow > 0 and x >= layout["area_x1"] - arrow:
                return "right", None
        if x < layout["view_x0"] or x >= layout["view_x1"]:
            return None, None
        for key in self._order:
            tab = self._tabs[key]
            x0 = layout["view_x0"] + tab.x0 - self._offset
            if x0 <= x < x0 + tab.width:
                if tab.closable:
                    geometry = self._close_geometry(key, x0)
                    if geometry is not None and geometry[2] <= x < geometry[3]:
                        return "close", key
                return "tab", key
        return None, None

    def _on_press(self, event) -> None:
        kind, key = self._hit(event.x, event.y)
        if kind == "plus":
            self._call(self.on_new)
            return
        if kind == "left":
            self._scroll_by(-self._scroll_step())
            return
        if kind == "right":
            self._scroll_by(self._scroll_step())
            return
        if kind == "close":
            self._close(key)
            self._press = None
            return
        if kind == "tab":
            if key != self._selected:
                self._selected = key
                self._ensure_visible(key)
                self._redraw()
                self._call(self.on_select, key)
            self._press = {"key": key, "x": event.x, "y": event.y, "started": False, "torn": False}

    def _on_middle(self, event) -> None:
        kind, key = self._hit(event.x, event.y)
        if kind in ("tab", "close"):
            self._close(key)

    def _on_context(self, event) -> None:
        kind, key = self._hit(event.x, event.y)
        if kind in ("tab", "close"):
            self._call(self.on_context, key, event)

    def _on_motion(self, event) -> None:
        if self._press is not None:
            self._drag_to(event)
            return
        kind, key = self._hit(event.x, event.y)
        hover = (kind, key) if kind in ("tab", "close", "left", "right", "plus") else None
        if hover != self._hover:
            self._hover = hover
            self._redraw()
        self._canvas.configure(cursor="hand2" if kind in ("tab", "close", "plus") else "")

    def _on_leave(self, _event=None) -> None:
        if self._press is not None:
            return
        if self._hover is not None:
            self._hover = None
            self._redraw()
        self._canvas.configure(cursor="")

    def _on_drag(self, event) -> None:
        if self._press is not None:
            self._drag_to(event)

    def _drag_to(self, event) -> None:
        press = self._press
        if press is None or press.get("torn"):
            return
        key = press["key"]
        if key not in self._tabs:
            self._press = None
            return
        if not press["started"]:
            if max(abs(event.x - press["x"]), abs(event.y - press["y"])) < self._px(DRAG_START):
                return
            press["started"] = True
        x_root, y_root = self._event_root(event)
        top = self._canvas.winfo_rooty()
        bottom = top + self._canvas.winfo_height()
        outside = max(top - y_root, y_root - bottom, 0)
        if outside > self._px(TEAR_DISTANCE):
            press["torn"] = True
            self._call(self.on_tear_off, key, x_root, y_root)
            return
        if y_root < top or y_root > bottom:
            return
        target = self._drag_index_at(x_root)
        current = self._order.index(key)
        if target == current:
            return
        self._order.pop(current)
        self._order.insert(target, key)
        self._ensure_visible(key)
        self._redraw()
        self._call(self.on_reorder, self.keys())

    def _on_release(self, _event=None) -> None:
        self._press = None
        self._redraw()

    def _event_root(self, event) -> tuple[int, int]:
        x_root = getattr(event, "x_root", 0) or self._canvas.winfo_rootx() + event.x
        y_root = getattr(event, "y_root", 0) or self._canvas.winfo_rooty() + event.y
        return int(x_root), int(y_root)

    def _scroll_step(self) -> int:
        view = self._layout.get("view_x1", 0) - self._layout.get("view_x0", 0)
        return max(self._px(MIN_TAB_W), view // 2)

    def _scroll_by(self, delta: int) -> None:
        if not self._layout.get("overflow"):
            return
        self._offset = max(0, min(self._offset + delta, self._layout["max_offset"]))
        self._redraw()

    def _on_wheel(self, event) -> str | None:
        if not self._layout.get("overflow"):
            return None
        delta = getattr(event, "delta", 0)
        if delta:
            self._scroll_by(-self._scroll_step() if delta > 0 else self._scroll_step())
            return "break"
        return None

    def _wheel_button(self, direction: int) -> str | None:
        if not self._layout.get("overflow"):
            return None
        self._scroll_by(direction * self._scroll_step())
        return "break"

    def _close(self, key: Hashable | None) -> None:
        if key is None:
            return
        tab = self._tabs.get(key)
        if tab is not None and tab.closable:
            self._call(self.on_close, key)

    @staticmethod
    def _call(callback, *args) -> None:
        if callback is not None:
            callback(*args)