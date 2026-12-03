"""Всплывающие пояснения («?» с подсказкой при наведении) и надписи-ссылки.

Используются в окнах модов: значок «?» рядом с непонятным термином показывает пояснение,
надпись-ссылка открывает страницу в браузере. Только главный поток Tk.
"""

from __future__ import annotations

import tkinter as tk
import webbrowser
from tkinter import font as tkfont
from tkinter import ttk

__all__ = ["Tooltip", "help_icon", "link_label"]

DELAY_MS = 350


def _theme(widget):
    try:
        return getattr(widget.winfo_toplevel(), "_mkga_theme", None) or getattr(
            widget.nametowidget("."), "_mkga_theme", None)
    except (AttributeError, tk.TclError, KeyError):
        return None


def _px(theme, n: float) -> int:
    return theme.px(n) if theme is not None else max(1, int(n))


class Tooltip:
    """Подсказка у виджета: появляется при наведении, исчезает при уходе мыши или нажатии."""

    def __init__(self, widget: tk.Misc, text: str, width: int = 360, click: bool = True):
        self.widget = widget
        self.text = text
        self.width = width
        self._after: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self._toggle if click else self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        try:
            self._after = self.widget.after(DELAY_MS, self.show)
        except tk.TclError:
            pass

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _toggle(self, _event=None) -> None:
        if self._tip is None:
            self._cancel()
            self.show()
        else:
            self.hide()

    def show(self) -> None:
        self._after = None
        if self._tip is not None or not self.text:
            return
        try:
            if not self.widget.winfo_exists():
                return
            theme = _theme(self.widget)
            p = theme.palette if theme is not None else None
            bg = p.surface if p else "#FFFFFF"
            fg = p.text if p else "#1B1F27"
            border = p.border_strong if p else "#98A2B3"
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            try:
                tip.attributes("-topmost", True)
            except tk.TclError:
                pass
            tip.configure(background=border)
            label = tk.Label(tip, text=self.text, justify="left", background=bg, foreground=fg,
                             wraplength=_px(theme, self.width), padx=_px(theme, 10), pady=_px(theme, 8),
                             font=theme.font_small if theme is not None else None)
            label.pack(padx=1, pady=1)
            tip.update_idletasks()
            x = self.widget.winfo_rootx()
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + _px(theme, 4)
            sw = self.widget.winfo_screenwidth()
            sh = self.widget.winfo_screenheight()
            w, h = tip.winfo_reqwidth(), tip.winfo_reqheight()
            if x + w > sw:
                x = max(0, sw - w - _px(theme, 4))
            if y + h > sh:
                y = max(0, self.widget.winfo_rooty() - h - _px(theme, 4))
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def hide(self, _event=None) -> None:
        self._cancel()
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass


def help_icon(parent: tk.Misc, text: str, card: bool = True) -> ttk.Label:
    """Значок «?» с пояснением при наведении (и по щелчку)."""
    theme = _theme(parent)
    style = "Card.Help.TLabel" if card else "Help.TLabel"
    if theme is not None:
        p = theme.palette
        base = ttk.Style(parent)
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        size = tkfont.nametofont("TkDefaultFont").actual("size")
        base.configure(style, foreground=p.accent, background=p.surface if card else p.bg,
                       font=(family, size, "bold"))
    label = ttk.Label(parent, text="(?)", style=style, cursor="question_arrow")
    label.tooltip = Tooltip(label, text)  # type: ignore[attr-defined]
    return label


def link_label(parent: tk.Misc, text: str, url: str | None, card: bool = True,
               opener=webbrowser.open) -> ttk.Label:
    """Надпись-ссылка: цветом и подчёркиванием, по щелчку открывает адрес в браузере.

    Без адреса это обычная подпись (для своих и локальных серверов).
    """
    theme = _theme(parent)
    if not url:
        return ttk.Label(parent, text=text, style="Card.TLabel" if card else "TLabel")
    style = "Card.Link.TLabel" if card else "Link.TLabel"
    if theme is not None:
        p = theme.palette
        f = tkfont.nametofont("TkDefaultFont").actual()
        ttk.Style(parent).configure(style, foreground=p.accent, background=p.surface if card else p.bg,
                                    font=(f["family"], f["size"], "underline"))
    label = ttk.Label(parent, text=text, style=style, cursor="hand2")
    label.url = url  # type: ignore[attr-defined]
    label.bind("<Button-1>", lambda _e: opener(url))
    Tooltip(label, f"Открыть в браузере: {url}", click=False)
    return label
