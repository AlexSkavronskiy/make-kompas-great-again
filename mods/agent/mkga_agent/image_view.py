"""Просмотр картинки внутри окна мода «ИИ-агент» (задача A20).

Картинка из переписки открывается отдельным окном: вписывается в окно, масштабируется колесом мыши
и клавишами +/-, возвращается к 100%, двигается перетаскиванием. Внешняя программа открывается
только по явному пункту контекстного меню и только в Windows.

PNG и GIF показывает сам Tk. JPEG без Pillow показать нельзя: вместо картинки выводится пояснение,
но пункт «Открыть во внешней программе» остаётся.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import sys
import tkinter as tk
from fractions import Fraction
from tkinter import ttk

from mkga.ui.theme import LIGHT, apply_theme, geometry_over, screen_size

__all__ = ["ImageViewer", "show_image"]

MIN_SCALE = 1 / 16
MAX_SCALE = 16.0
ZOOM_STEP = 1.25
_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def _raw(image: dict) -> bytes:
    """Байты картинки из нормализованного словаря (`data` bytes или base64)."""
    if not isinstance(image, dict):
        return b""
    data = image.get("data")
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if not isinstance(data, str) or not data:
        return b""
    text = data.strip()
    if text.startswith("data:"):
        _header, sep, text = text.partition(",")
        if not sep:
            return b""
    try:
        return base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        return b""


def _photo(master: tk.Misc, data: bytes):
    """PhotoImage для PNG/GIF; None, если формат Tk не понимает (например JPEG)."""
    if not data:
        return None
    try:
        return tk.PhotoImage(master=master, data=base64.b64encode(data).decode("ascii"))
    except tk.TclError:
        return None


def external_file(image: dict):
    """Файл картинки в служебной временной папке MKGA для «Открыть во внешней программе».

    Это не файл человека: папка ``<work_dir>/tmp/images`` входит в `allowed_image_dirs`.
    Имя по SHA-256 содержимого, поэтому повторное открытие не плодит копии.
    """
    from mkga.mcp.tools import local_dir

    data = _raw(image)
    if not data:
        raise ValueError("нет данных картинки")
    mime = str(image.get("mime") or "").lower()
    suffix = _EXT.get(mime, ".png")
    folder = local_dir() / "tmp" / "images"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (hashlib.sha256(data).hexdigest()[:24] + suffix)
    if not path.exists() or path.stat().st_size != len(data):
        path.write_bytes(data)  # mkga: allow-unsafe-io (служебная временная папка MKGA)
    return path


class ImageViewer(tk.Toplevel):
    """Окно картинки. `image` это словарь `{"mime", "data", "name"}` из `acp_images.extract_images`."""

    def __init__(self, master: tk.Misc, image: dict, theme=None, *, title: str | None = None):
        owner = master.winfo_toplevel() if master is not None else None
        super().__init__(owner)
        if owner is None:
            owner = self
        self.image = image if isinstance(image, dict) else {}
        self.theme = (theme or getattr(master, "theme", None) or getattr(master, "_mkga_theme", None)
                      or getattr(owner, "theme", None) or getattr(owner, "_mkga_theme", None))
        if self.theme is None:
            self.theme = apply_theme(self, LIGHT)
        t = self.theme
        p = t.palette
        self.scale = 1.0
        self._fit = True
        self._photo = None
        self._source = _photo(self, _raw(self.image))
        self.placeholder = ""
        if self._source is None:
            self.placeholder = self._placeholder_text()

        name = str(self.image.get("name") or "картинка")
        self.title(title or f"MKGA: {name}")
        self.transient(owner)
        self.configure(background=p.bg)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self._build()
        natural_w = self._source.width() if self._source is not None else t.px(640)
        natural_h = self._source.height() if self._source is not None else t.px(420)
        screen_w, screen_h = screen_size(self)
        width = min(max(natural_w + t.px(32), t.px(420)), max(t.px(320), screen_w - t.px(80)))
        height = min(max(natural_h + t.px(96), t.px(320)), max(t.px(240), screen_h - t.px(120)))
        self.geometry(geometry_over(owner, width, height))
        self.minsize(t.px(320), t.px(240))
        self.bind("<Map>", lambda _e: self.fit_to_window() if self._fit else None, add="+")
        self.after_idle(self.fit_to_window)

    # ------------------------------------------------------------------ построение

    def _placeholder_text(self) -> str:
        name = str(self.image.get("name") or "картинка")
        mime = str(self.image.get("mime") or "")
        if mime == "image/jpeg" or mime == "image/jpg":
            return (f"JPEG: {name}\n\nБез Pillow Tk не показывает JPEG. "
                    "Правая кнопка мыши: «Открыть во внешней программе».")
        return f"{name}\n\nНе удалось показать картинку в окне."

    def _build(self) -> None:
        t, p = self.theme, self.theme.palette
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        bar = ttk.Frame(self, padding=(t.pad_small, t.pad_small))
        bar.grid(row=0, column=0, sticky="ew")
        ttk.Button(bar, text="−", width=3, command=self.zoom_out).pack(side="left")
        ttk.Button(bar, text="+", width=3, command=self.zoom_in).pack(side="left", padx=(t.px(4), 0))
        ttk.Button(bar, text="100%", command=self.actual_size).pack(side="left", padx=(t.px(4), 0))
        ttk.Button(bar, text="По окну", command=self.fit_to_window).pack(side="left", padx=(t.px(4), 0))
        self._scale_var = tk.StringVar(value="100%")
        ttk.Label(bar, textvariable=self._scale_var).pack(side="left", padx=(t.px(8), 0))
        ttk.Label(bar, text=str(self.image.get("name") or ""), foreground=p.muted).pack(
            side="right", padx=(t.px(8), 0))

        self.canvas = tk.Canvas(self, background=p.surface, highlightthickness=0, takefocus=1)
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind("<B1-Motion>", lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda _e: self.zoom_in())
        self.canvas.bind("<Button-5>", lambda _e: self.zoom_out())

        self._menu = tk.Menu(
            self, tearoff=0, background=p.surface, foreground=p.text,
            activebackground=p.accent_soft, activeforeground=p.text,
            disabledforeground=p.muted, font=t.font_small,
        )
        self._menu.add_command(label="100%", command=self.actual_size)
        self._menu.add_command(label="По размеру окна", command=self.fit_to_window)
        self._menu.add_separator()
        self._menu.add_command(
            label="Открыть во внешней программе",
            command=self.open_external,
            state="normal" if sys.platform == "win32" else "disabled",
        )
        for sequence in ("<Button-3>", "<Control-Button-1>"):
            self.canvas.bind(sequence, self._show_menu)
            self.bind(sequence, self._show_menu)

        for sequence, command in (
            ("<KeyPress-plus>", self.zoom_in), ("<KP_Add>", self.zoom_in),
            ("<KeyPress-equal>", self.zoom_in),
            ("<KeyPress-minus>", self.zoom_out), ("<KP_Subtract>", self.zoom_out),
            ("<KeyPress-1>", self.actual_size), ("<KeyPress-0>", self.fit_to_window),
        ):
            self.bind(sequence, lambda _e, fn=command: fn())

    def _show_menu(self, event) -> str:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()
        return "break"

    # ------------------------------------------------------------------ масштаб

    def _clamp(self, scale: float) -> float:
        scale = max(MIN_SCALE, min(MAX_SCALE, float(scale)))
        source = getattr(self, "_source", None)
        if source is not None:
            # защита от гигантского PhotoImage: не больше 4096 пикселей по стороне
            scale = min(scale, 4096 / max(1, source.width()), 4096 / max(1, source.height()))
        return max(MIN_SCALE, scale)

    def set_scale(self, scale: float) -> None:
        self.scale = self._clamp(scale)
        self._fit = False
        self._render()

    def zoom_in(self) -> None:
        self.set_scale(self.scale * ZOOM_STEP)

    def zoom_out(self) -> None:
        self.set_scale(self.scale / ZOOM_STEP)

    def actual_size(self) -> None:
        self.set_scale(1.0)

    def fit_to_window(self) -> None:
        """Вписать картинку целиком в холст (включая увеличение маленьких)."""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._fit = True
        if self._source is None:
            self._render()
            return
        width = max(1, self.canvas.winfo_width() - self.theme.px(8))
        height = max(1, self.canvas.winfo_height() - self.theme.px(8))
        if width < 10 or height < 10:
            return
        self.scale = self._clamp(min(width / self._source.width(), height / self._source.height()))
        self._render()

    def _on_resize(self, _event=None) -> None:
        if self._fit:
            self.after_idle(self.fit_to_window)
        elif self._source is None:
            self._render()
        else:
            self._update_scrollregion()

    def _on_wheel(self, event) -> None:
        if getattr(event, "delta", 0) > 0:
            self.zoom_in()
        elif getattr(event, "delta", 0) < 0:
            self.zoom_out()

    def _scaled_photo(self):
        """PhotoImage в текущем масштабе: zoom/subsample с рациональным приближением."""
        source = self._source
        if source is None:
            return None
        if abs(self.scale - 1.0) < 1e-6:
            return source
        fraction = Fraction(self.scale).limit_denominator(16)
        if fraction.numerator > 32:
            fraction = Fraction(max(1, round(self.scale)), 1)
        numerator = max(1, fraction.numerator)
        denominator = max(1, min(32, fraction.denominator))
        try:
            photo = source.zoom(numerator, numerator) if numerator != 1 else source
            if denominator != 1:
                photo = photo.subsample(denominator, denominator)
            return photo
        except tk.TclError:
            return source

    def _render(self) -> None:
        t, p = self.theme, self.theme.palette
        self.canvas.delete("all")
        self._photo = self._scaled_photo()
        if self._photo is None:
            width = max(t.px(220), self.canvas.winfo_width() - t.px(40))
            self.canvas.create_text(
                t.px(20), t.px(20), anchor="nw", text=self.placeholder,
                fill=p.muted, font=t.font_small, width=width,
            )
        else:
            self.canvas.create_image(0, 0, anchor="nw", image=self._photo)
        self._update_scrollregion()
        self._scale_var.set(f"{round(self.scale * 100)}%")

    def _update_scrollregion(self) -> None:
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        if self._photo is not None:
            width = max(width, self._photo.width())
            height = max(height, self._photo.height())
        self.canvas.configure(scrollregion=(0, 0, max(1, width), max(1, height)))

    # ------------------------------------------------------------------ внешняя программа

    def open_external(self) -> None:
        """Открыть копию картинки программой Windows по умолчанию. На других ОС ничего не делает."""
        if sys.platform != "win32":
            return
        try:
            path = external_file(self.image)
            os.startfile(str(path))  # noqa: S606  # mkga: allow-unsafe-io (явный пункт меню, файл не меняется)
        except (OSError, ValueError):
            pass


def show_image(master: tk.Misc, image: dict, theme=None, *, title: str | None = None) -> ImageViewer:
    """Открыть картинку в окне мода. Возвращает окно (ему можно сразу задать масштаб)."""
    return ImageViewer(master, image, theme, title=title)