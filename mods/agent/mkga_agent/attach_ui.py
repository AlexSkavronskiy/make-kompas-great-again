"""Вложения в окне ИИ-агента (задача A17): кнопка «Прикрепить», Ctrl+V, перетаскивание, миниатюры с крестиком.

Файлы человека здесь только читаются (`mkga.ai.attachments.load_file`). Копии в папку диалога кладёт история
(`HistoryStore.add_attachment`) в момент отправки; пока сообщение не отправлено, вложения живут в памяти окна, и
крестик просто убирает их из списка.
"""

from __future__ import annotations

import base64
import math
import sys
import tkinter as tk
from tkinter import filedialog, ttk

from mkga.ai import attachments as ai_attachments
from mkga.ui import winfiles

__all__ = ["AttachmentStrip"]

#: сторона миниатюры (логические пиксели)
THUMB = 56
#: ширина плитки миниатюры (логические пиксели)
TILE_W = 132
#: Windows: виртуальный код клавиши V (не зависит от раскладки, Ctrl+V работает и в русской)
VK_V = 86


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class AttachmentStrip:
    """Ряд миниатюр под полем ввода и всё, что добавляет в него вложения."""

    def __init__(self, window, parent):
        self.window = window
        self.theme = window.theme
        self.items: list[ai_attachments.Attachment] = []
        self.frame = ttk.Frame(parent, style="CardInner.TFrame")
        self._photos: list[tk.PhotoImage] = []
        self.tiles: list[tk.Frame] = []
        self._grid_kw: dict = {}
        self.on_change = None          # вызывается после добавления или удаления
        self.drop_enabled = False
        self._columns = 0
        parent.bind("<Configure>", self._on_parent_configure, add="+")

    # ------------------------------------------------------------------ размещение

    def grid(self, **kw) -> None:
        """Запомнить место в сетке; полоса видна, только когда есть вложения."""
        self._grid_kw = dict(kw)
        self._refresh(notify=False)

    def enable_drop(self) -> bool:
        """Перетаскивание файлов в окно (только Windows, без сторонних библиотек)."""
        self.drop_enabled = winfiles.enable_file_drop(self.window.root, self.add_paths)
        return self.drop_enabled

    # ------------------------------------------------------------------ добавление

    def _report(self, errors: list[str]) -> None:
        if not errors:
            return
        for error in errors:
            self.window.render.add_system(error)
        self.window.set_status(errors[-1] if len(errors) == 1 else f"Не приложено файлов: {len(errors)}")

    def _room(self) -> bool:
        return len(self.items) < ai_attachments.MAX_PER_MESSAGE

    def add(self, attachment: ai_attachments.Attachment) -> bool:
        if not self._room():
            self._report([f"В одном сообщении не больше {ai_attachments.MAX_PER_MESSAGE} вложений."])
            return False
        self.items.append(attachment)
        self._refresh()
        self.window.set_status(f"Приложено: {attachment.name}")
        return True

    def add_paths(self, paths) -> int:
        """Приложить файлы по путям (кнопка, перетаскивание, файлы из буфера). Возвращает число добавленных."""
        added = 0
        errors: list[str] = []
        for path in list(paths or []):
            if not self._room():
                errors.append(f"В одном сообщении не больше {ai_attachments.MAX_PER_MESSAGE} вложений.")
                break
            try:
                attachment = ai_attachments.load_file(path)
            except ai_attachments.AttachmentError as exc:
                errors.append(str(exc))
                continue
            self.items.append(attachment)
            added += 1
        self._refresh()
        if added:
            self.window.set_status(f"Приложено файлов: {added}")
        self._report(errors)
        return added

    def choose(self) -> None:
        """Кнопка «Прикрепить»: обычное окно выбора файлов."""
        try:
            paths = filedialog.askopenfilenames(parent=self.window.root, title="Прикрепить файлы",
                                                filetypes=ai_attachments.FILE_DIALOG_TYPES)
        except tk.TclError:
            return
        if paths:
            self.add_paths(paths)

    def paste(self) -> bool:
        """Ctrl+V: картинка или скопированные файлы из буфера обмена Windows. False: вставлять как обычный текст."""
        if not winfiles.available():
            return False
        try:
            png = winfiles.clipboard_image()
        except ai_attachments.AttachmentError as exc:
            self._report([str(exc)])
            return True
        except OSError:
            png = None
        if png:
            try:
                self.add(ai_attachments.from_bytes(ai_attachments.clipboard_name(), png))
            except ai_attachments.AttachmentError as exc:
                self._report([str(exc)])
            return True
        try:
            files = winfiles.clipboard_files()
        except OSError:
            files = []
        if files:
            self.add_paths(files)
            return True
        return False

    def on_ctrl_key(self, event):
        """Привязка <Control-KeyPress> поля ввода: Ctrl+V с картинкой не вставляет текст."""
        keysym = str(getattr(event, "keysym", "") or "").lower()
        is_v = keysym == "v" or (sys.platform == "win32" and getattr(event, "keycode", 0) == VK_V)
        if is_v and self.paste():
            return "break"
        return None

    # ------------------------------------------------------------------ удаление и выдача

    def remove(self, index: int) -> None:
        if 0 <= index < len(self.items):
            removed = self.items.pop(index)
            self._refresh()
            self.window.set_status(f"Убрано: {removed.name}")

    def take(self) -> list[ai_attachments.Attachment]:
        """Отдать вложения на отправку и очистить полосу."""
        items, self.items = self.items, []
        self._refresh()
        return items

    def clear(self) -> None:
        self.items = []
        self._refresh()

    # ------------------------------------------------------------------ рисование

    def _thumbnail(self, attachment: ai_attachments.Attachment):
        """Миниатюра PNG и GIF средствами Tk; JPEG, WEBP и PDF без Pillow не рисуются (плитка с подписью)."""
        if attachment.mime not in ("image/png", "image/gif"):
            return None
        try:
            photo = tk.PhotoImage(master=self.frame, data=base64.b64encode(attachment.data).decode("ascii"))
        except tk.TclError:
            return None
        side = self.theme.px(THUMB)
        factor = max(1, math.ceil(max(photo.width(), photo.height()) / max(1, side)))
        if factor > 1:
            try:
                photo = photo.subsample(factor, factor)
            except tk.TclError:
                return None
        return photo

    def _column_count(self) -> int:
        try:
            width = int(self.frame.master.winfo_width())
        except (tk.TclError, ValueError):
            width = 0
        return max(1, width // self.theme.px(TILE_W + 8)) if width > 1 else 4

    def _place_tiles(self) -> None:
        self._columns = self._column_count()
        for index, tile in enumerate(self.tiles):
            tile.grid(row=index // self._columns, column=index % self._columns, sticky="w",
                      padx=(0, self.theme.px(6)), pady=(0, self.theme.px(6)))

    def _on_parent_configure(self, _event=None) -> None:
        """Узкое окно: плитки переносятся на новую строку без пересоздания."""
        if self.tiles and self._column_count() != self._columns:
            self._place_tiles()

    def _refresh(self, notify: bool = True) -> None:
        t, p = self.theme, self.theme.palette
        for tile in self.tiles:
            try:
                tile.destroy()
            except tk.TclError:
                pass
        self.tiles = []
        self._photos = []
        try:
            if not self.items:
                self.frame.grid_remove()
            elif self._grid_kw:
                self.frame.grid(**self._grid_kw)
        except tk.TclError:
            return
        for index, attachment in enumerate(self.items):
            tile = tk.Frame(self.frame, background=p.surface, highlightthickness=1,
                            highlightbackground=p.border, highlightcolor=p.border)
            photo = self._thumbnail(attachment)
            if photo is not None:
                self._photos.append(photo)
                preview = tk.Label(tile, image=photo, background=p.surface, borderwidth=0)
            else:
                badge = "PDF" if attachment.kind == "pdf" else ("TXT" if attachment.kind == "text"
                                                                else attachment.mime.split("/")[-1].upper())
                preview = tk.Label(tile, text=badge, background=p.accent_soft, foreground=p.accent,
                                   width=4, height=2, font=("TkDefaultFont", 9, "bold"))
            preview.grid(row=0, column=0, rowspan=2, padx=t.px(4), pady=t.px(4))
            name = tk.Label(tile, text=_short(attachment.name, 16), background=p.surface, foreground=p.text,
                            anchor="w")
            name.grid(row=0, column=1, sticky="w")
            detail = tk.Label(tile, text=attachment.label(), background=p.surface, foreground=p.muted, anchor="w",
                              font=("TkDefaultFont", 8))
            detail.grid(row=1, column=1, sticky="w")
            close = ttk.Button(tile, text="×", style="Card.Ghost.TButton", width=2, padding=t.px(2),
                               command=lambda i=index: self.remove(i))
            close.grid(row=0, column=2, rowspan=2, sticky="ne", padx=(t.px(2), t.px(2)))
            tile.close_button = close           # для тестов и клавиатуры
            self.tiles.append(tile)
        self._place_tiles()
        if notify and self.on_change is not None:
            self.on_change()
