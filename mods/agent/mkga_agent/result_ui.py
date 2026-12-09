"""Карточка созданной модели в переписке ИИ-агента (A23).

Только вид: имя, картинка, путь и три кнопки. Открытие в КОМПАС выполняется НЕ здесь и не в потоке
Tk, а через `open_callback`: вызывающий код передаёт функцию, которая ставит открытие в рабочий поток
мода (`ComWorker`). Если передан `worker` (и `kompas`), карточка сама ставит задачу через
`worker.submit`, но тоже не вызывает COM в потоке Tk.
"""

from __future__ import annotations

import base64
import math
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

from mkga.ai.result_card import CreatedModel, open_in_kompas, show_in_folder

__all__ = ["ResultCard", "CreatedModelCard"]


class ResultCard(ttk.Frame):
    """Карточка результата `recipe_create`/`part_create_from_standard`/`assembly_create`.

    `open_callback(path)` должен САМ увести открытие в рабочий поток (см. описание модуля).
    `show_callback(path)` и `copy_callback(text)` нужны тестам/окну; по умолчанию используются
    системные действия.
    """

    IMAGE_W = 280
    IMAGE_H = 190

    def __init__(self, parent: tk.Misc, model: CreatedModel, theme: Any, *,
                 open_callback: Callable[[Path], Any] | None = None,
                 show_callback: Callable[[Path], Any] | None = None,
                 copy_callback: Callable[[str], Any] | None = None,
                 on_open: Callable[[Path], Any] | None = None,
                 worker: Any = None, kompas: Any = None):
        super().__init__(parent, style="Card.TFrame", padding=theme.pad)
        self.model = model
        self.theme = theme
        self.open_callback = open_callback or on_open
        self.show_callback = show_callback
        self.copy_callback = copy_callback
        self.worker = worker
        self.kompas = kompas
        self._photo = None

        self.columnconfigure(1, weight=1)
        row = 0
        if model.image:
            photo = self._make_photo(model.image)
            if photo is not None:
                self._photo = photo
                ttk.Label(self, image=photo, style="Card.TLabel").grid(
                    row=0, column=0, rowspan=2, sticky="n", padx=(0, theme.pad_small))
        ttk.Label(self, text=model.name, style="Card.Heading.TLabel", wraplength=theme.px(620),
                  justify="left").grid(row=0, column=1, sticky="w")
        self.path_label = ttk.Label(self, text=str(model.path), style="Card.Muted.TLabel",
                                    font=theme.font_mono, wraplength=theme.px(620), justify="left")
        self.path_label.grid(row=1, column=1, sticky="w", pady=(theme.px(2), 0))
        row = 2
        buttons = ttk.Frame(self, style="CardInner.TFrame")
        buttons.grid(row=row, column=0, columnspan=2, sticky="w", pady=(theme.pad_small, 0))
        self.open_button = ttk.Button(buttons, text="Открыть в КОМПАС", style="Card.Primary.TButton",
                                      command=self._open)
        self.open_button.pack(side="left", padx=(0, theme.pad_small))
        self.show_button = ttk.Button(buttons, text="Показать в папке", style="Card.TButton",
                                      command=self._show)
        self.show_button.pack(side="left", padx=(0, theme.pad_small))
        self.copy_button = ttk.Button(buttons, text="Копировать путь", style="Card.TButton",
                                      command=self._copy)
        self.copy_button.pack(side="left")
        if self.open_callback is None and self.worker is None:
            self.open_button.state(["disabled"])

    def _make_photo(self, image: bytes):
        data = base64.b64encode(image).decode("ascii")
        try:
            photo = tk.PhotoImage(master=self, data=data)
        except tk.TclError:
            return None
        max_w, max_h = self.theme.px(self.IMAGE_W), self.theme.px(self.IMAGE_H)
        width, height = photo.width(), photo.height()
        if width > max_w or height > max_h:
            factor = max(1, math.ceil(max(width / max_w, height / max_h)))
            try:
                photo = photo.subsample(factor, factor)
            except tk.TclError:
                return None
        images = getattr(self.theme, "images", None)
        if images is not None:
            images.append(photo)
        return photo

    def _open(self) -> None:
        """Передать открытие в рабочий поток: сам метод COM не вызывает."""
        if self.open_callback is not None:
            self.open_callback(self.model.path)
            return
        if self.worker is None:
            return
        kompas = self.kompas() if callable(self.kompas) else self.kompas
        if kompas is None:
            return
        submit = getattr(self.worker, "submit", None)
        if submit is None and callable(self.worker):
            submit = self.worker
        if submit is not None:
            submit(lambda: open_in_kompas(kompas, self.model.path))

    def _show(self) -> None:
        if self.show_callback is not None:
            self.show_callback(self.model.path)
        else:
            show_in_folder(self.model.path)

    def _copy(self) -> None:
        text = str(self.model.path)
        if self.copy_callback is not None:
            self.copy_callback(text)
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            pass


#: Синоним для вызывающего кода.
CreatedModelCard = ResultCard
