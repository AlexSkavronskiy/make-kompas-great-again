"""Отрисовка переписки с ИИ-агентом в tk.Text (без бизнес-логики).

Здесь только вид: сообщения пользователя и модели, минимальная разметка Markdown
(абзацы, списки, код, таблицы), строки вызовов инструментов со свёрнутыми
подробностями и картинки из результатов. Сеть, настройки и инструменты этот
модуль не трогает.

Разбор разметки вынесен в чистые функции `split_blocks`, `parse_table`,
`format_table` и `list_item`: их можно проверять без экрана (без Tk).
"""

from __future__ import annotations

import base64
import binascii
import datetime
import json
import math
import re
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path

from mkga.ai import result_card as result_card_mod
from mkga.ai.attachments import describe

__all__ = [
    "TranscriptRenderer",
    "message_parts",
    "split_blocks",
    "parse_table",
    "format_table",
    "list_item",
    "tool_label",
]

_INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`\n]+)`")
_LIST = re.compile(r"^\s*(?P<marker>[-*+]|\d+[.)])\s+(?P<text>.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_TABLE_SEP = re.compile(r"^:?-{1,}:?$")
_FENCE = "```"
_CELL_JOIN = "  │ "

#: отступы блоков в логических пикселях темы (переводятся через theme.px)
GAP_MESSAGE = 14     # перед новым сообщением (пользователь или модель)
GAP_PARAGRAPH = 6    # между абзацами внутри сообщения
GAP_CODE = 6
GAP_TABLE = 6
GAP_LIST = 2
GAP_HEADING = 8
GAP_BODY = 2         # текст сообщения пользователя под подписью «Вы»
TOOL_GAP = 4         # строка вызова инструмента

#: Короткие русские подписи вызовов инструментов (A24): вместо «⚙ имя» показываем «Читаю деталь…».
TOOL_LABELS = {
    "kompas_status": "Смотрю состояние КОМПАС…",
    "catalog_search": "Ищу в каталоге…",
    "catalog_describe": "Читаю стандарт…",
    "part_inspect": "Читаю деталь…",
    "part_image": "Снимаю вид детали…",
    "recipe_validate": "Проверяю рецепт…",
    "recipe_preview": "Строю предпросмотр…",
    "part_create_from_standard": "Создаю деталь из каталога…",
    "recipe_create": "Создаю деталь…",
    "modeling_guide": "Читаю руководство…",
    "recipe_examples": "Ищу образцы…",
    "recipe_example": "Читаю образец…",
    "assembly_preview": "Строю предпросмотр сборки…",
    "assembly_create": "Создаю сборку…",
    "vcs_status": "Смотрю версии…",
    "vcs_log": "Читаю журнал версий…",
    "vcs_commit": "Сохраняю версию…",
    "vcs_restore": "Восстанавливаю версию…",
    "plan_update": "Составляю план…",
    # Свои инструменты ACP-агента (Claude Code / Codex) — по-русски.
    "Read": "Читаю файл…",
    "Write": "Пишу файл…",
    "Edit": "Правлю файл…",
    "Bash": "Выполняю команду…",
    "Grep": "Ищу в файлах…",
    "Glob": "Ищу файлы…",
}

#: Значки статусов плана (A24): кружок, точка темы, галочка.
_PLAN_GLYPH = {"completed": "✓", "in_progress": "●", "pending": "○"}
_PLAN_COLOR = {"completed": "plan_ok", "in_progress": "plan_active", "pending": "plan_muted"}


def tool_label(name: str) -> str:
    """Человеческая подпись инструмента; у MKGA-инструмента снимаем префикс `mcp__mkga__`."""
    text = str(name or "").strip()
    if not text:
        return "инструмент"
    key = text
    if key.startswith("mcp__mkga__"):
        key = key[len("mcp__mkga__"):]
    return TOOL_LABELS.get(key, text)


# --------------------------------------------------------------------------- разбор Markdown


def _plain_cell(value) -> str:
    """Текст ячейки без простой разметки (жирный и код показываем как есть)."""
    return str(value or "").replace("**", "").replace("`", "").strip()


def parse_table(lines) -> list[list[str]]:
    """Строки таблицы Markdown → список строк из ячеек (строка-разделитель отбрасывается)."""
    rows: list[list[str]] = []
    for line in lines or []:
        raw = str(line).strip()
        if not raw.startswith("|"):
            continue
        body = raw[1:]
        if body.endswith("|"):
            body = body[:-1]
        cells = [_plain_cell(cell) for cell in body.split("|")]
        meaningful = [cell for cell in cells if cell]
        if meaningful and all(_TABLE_SEP.match(cell) for cell in meaningful):
            continue  # |---|:--:| — разделитель шапки
        rows.append(cells)
    return rows


def format_table(rows) -> list[str]:
    """Выравнивает ячейки по ширине столбцов и собирает строки для моноширинного вывода."""
    table = [[str(cell) for cell in row] for row in (rows or []) if row]
    if not table:
        return []
    columns = max(len(row) for row in table)
    widths = [0] * columns
    for row in table:
        for index in range(columns):
            cell = row[index] if index < len(row) else ""
            widths[index] = max(widths[index], len(cell))
    lines: list[str] = []
    for row in table:
        cells = []
        for index in range(columns):
            cell = row[index] if index < len(row) else ""
            cells.append(cell.ljust(widths[index]))
        lines.append(_CELL_JOIN.join(cells).rstrip())
    return lines


def list_item(line) -> str | None:
    """Строка списка → «• текст»; номера сохраняются («1. текст»). None — это не пункт."""
    match = _LIST.match(str(line or ""))
    if match is None:
        return None
    marker = match.group("marker")
    text = match.group("text").strip()
    if marker in "-*+":
        return f"• {text}" if text else "•"
    number = marker[:-1] if marker.endswith((".", ")")) else marker
    return f"{number}. {text}" if text else f"{number}."


def split_blocks(text) -> list[tuple[str, object]]:
    """Делит текст сообщения на блоки: «para», «code», «table», «list», «heading».

    Пустые строки не попадают в результат: они лишь разделяют абзацы, а отступы
    между блоками задаются тегами при отрисовке.
    """
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not source.strip():
        return []
    lines = source.split("\n")
    blocks: list[tuple[str, object]] = []
    index, count = 0, len(lines)
    while index < count:
        line = lines[index]
        probe = line.strip()
        if not probe:
            index += 1
            continue
        if probe.startswith(_FENCE):
            index += 1
            buffer: list[str] = []
            while index < count and not lines[index].strip().startswith(_FENCE):
                buffer.append(lines[index])
                index += 1
            index += 1  # закрывающий забор, если он есть
            blocks.append(("code", "\n".join(buffer)))
            continue
        if probe.startswith("|"):
            buffer = []
            while index < count and lines[index].strip().startswith("|"):
                buffer.append(lines[index])
                index += 1
            blocks.append(("table", buffer))
            continue
        heading = _HEADING.match(probe)
        if heading is not None:
            blocks.append(("heading", (len(heading.group(1)), heading.group(2).strip())))
            index += 1
            continue
        item = list_item(line)
        if item is not None:
            blocks.append(("list", item))
            index += 1
            continue
        buffer = [probe]
        index += 1
        while index < count:
            candidate = lines[index]
            next_probe = candidate.strip()
            if (not next_probe or next_probe.startswith(_FENCE) or next_probe.startswith("|")
                    or _HEADING.match(next_probe) is not None
                    or _LIST.match(candidate) is not None):
                break
            buffer.append(next_probe)
            index += 1
        blocks.append(("para", " ".join(part for part in buffer if part)))
    return blocks


def message_parts(message) -> tuple[str, list]:
    """Текст сообщения и картинки (внутренний вид сообщений `mkga.ai.messages`)."""
    texts: list[str] = []
    images: list[dict] = []
    if not isinstance(message, dict):
        return "", images
    for block in message.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            texts.append(str(block.get("text") or ""))
        elif kind == "image":
            images.append(block)
    return "\n".join(texts).strip(), images


class _Writable:
    """Временный перевод Text в режим записи (в конце снова только чтение)."""

    def __init__(self, text: tk.Text):
        self.text = text

    def __enter__(self) -> tk.Text:
        self.text.configure(state="normal")
        return self.text

    def __exit__(self, *exc) -> bool:
        try:
            self.text.configure(state="disabled")
        except tk.TclError:
            pass
        return False


class ActionCard:
    """Карточка с кнопками в переписке: решение принимается один раз."""

    def __init__(self, frame, label, on_press=None):
        self.frame = frame
        self.label = label
        self.buttons: list = []
        self.done = False
        self.on_press = on_press
        self.mark: str | None = None     # позиция карточки в Text, для прокрутки по уведомлению (A21)

    def press(self, command, caption: str) -> None:
        if self.done:
            return
        self.finish(f"Выбрано: {caption}")
        if self.on_press is not None:
            self.on_press()          # человек ответил: дальше смотрим продолжение ответа
        command()

    def finish(self, note: str = "") -> None:
        """Погасить кнопки и дописать итог (повторный вызов ничего не делает)."""
        if self.done:
            return
        self.done = True
        for button in self.buttons:
            try:
                button.state(["disabled"])
            except tk.TclError:
                pass
        if note:
            try:
                self.label.configure(text=f"{self.label.cget('text')}\n{note}")
            except tk.TclError:
                pass


class TranscriptRenderer:
    """Переносит сообщения агента в виджет переписки.

    :param text:  tk.Text только для чтения;
    :param theme: тема окна (`mkga.ui.theme.Theme`), из неё берутся шрифты, цвета и масштаб.
    """

    MAX_CONTENT = 760
    MAX_IMAGE_W = 360
    MAX_IMAGE_H = 240
    MAX_DETAILS = 4000

    def __init__(self, text: tk.Text, theme):
        self.text = text
        self.theme = theme
        self._content = theme.px(self.MAX_CONTENT)
        self._base = 0
        self._images: list = []
        self._image_viewers: list = []       # окна просмотра: держим ссылки, пока их не закрыли
        self._result_cards: list = []       # карточки созданных моделей (A23)
        self._result_dirs: list = []          # папки созданных моделей: пути в ответе кликабельны
        self._tool: dict[str, dict] = {}
        self._tag_calls: dict[str, str] = {}
        self._counter = 0
        self._stream_mark: str | None = None
        self._stream_text = ""
        self._plan_key: tuple | None = None       # содержимое текущего плана (для сброса сворачивания)
        self._plan_collapsed: bool | None = None  # None: свернуть сам (когда всё выполнено)
        self._gap_tags: set[str] = set()
        self._fonts: list = []
        self._card_labels: list = []      # надписи карточек: перенос по ширине переписки
        self.attachment_loader = None     # file -> bytes копии вложения (A17); None: только подписи
        # A23: пути в ответе агента кликабельны; окно задаёт разрешённые папки и открытие в рабочем потоке.
        self.path_dirs = None             # список папок или callable -> список папок
        self.open_path_callback = None    # Path -> None, открытие в КОМПАС через рабочий поток окна
        self.show_path_callback = None    # Path -> None, «Показать в папке» (None: системное)
        self.copy_path_callback = None    # str -> None, «Копировать путь» (None: буфер обмена)
        # A38: действия над сообщением (Копировать / Повторить / Изменить и отправить) и время.
        self.message_actions_callback = None  # callable(message: dict, action: str) -> None
        self._configure_tags()
        text.bind("<Button-1>", self._on_click, add="+")
        text.bind("<Configure>", self._on_configure, add="+")

    # ------------------------------------------------------------------ теги

    def _configure_tags(self) -> None:
        t, p, text = self.theme, self.theme.palette, self.text
        # «assistant» создаём первым: у него самый низкий приоритет, шрифта он не задаёт
        text.tag_configure("assistant")
        text.tag_configure("bold", font=t.font_heading)
        text.tag_configure("code", font=t.font_mono, background=p.bg)
        text.tag_configure("codeblock", font=t.font_mono, background=p.bg)
        text.tag_configure("table", font=t.font_mono, background=p.bg)
        text.tag_configure("table_head", font=self._mono_bold(), background=p.bg)
        text.tag_configure("list")
        text.tag_configure("h1", font=t.font_heading)
        text.tag_configure("h2", font=t.font_heading)
        text.tag_configure("user_label", font=t.font_small, foreground=p.muted)
        text.tag_configure("user", background=p.accent_soft)
        text.tag_configure("tool", font=t.font_small, foreground=p.muted,
                           spacing1=t.px(TOOL_GAP))
        text.tag_configure("tool_ok", foreground=p.ok)
        text.tag_configure("tool_err", foreground=p.error)
        text.tag_configure("details", font=t.font_mono, foreground=p.muted,
                           spacing1=t.px(2), spacing3=t.px(2))
        text.tag_configure("error", foreground=p.error)
        text.tag_configure("hint", font=t.font_small, foreground=p.muted)
        text.tag_configure("system", font=t.font_small, foreground=p.muted)
        text.tag_configure("welcome", foreground=p.muted, spacing1=t.px(16), spacing3=t.px(4), justify="center")
        text.tag_configure("image")
        text.tag_configure("plan_title", font=t.font_small, foreground=p.text,
                           spacing1=t.px(GAP_MESSAGE))
        text.tag_configure("plan_steps")
        text.tag_configure("plan_ok", foreground=p.ok)
        text.tag_configure("plan_active", foreground=p.accent)
        text.tag_configure("plan_muted", foreground=p.muted)
        text.tag_configure("plan_done", font=self._overstrike_font(), foreground=p.muted)
        text.tag_configure("meta", font=t.font_small, foreground=p.muted, spacing1=t.px(6))
        text.tag_bind("plan_title", "<Enter>", lambda _e: text.configure(cursor="hand2"))
        text.tag_bind("plan_title", "<Leave>", lambda _e: text.configure(cursor=""))
        self._update_margins(self._content + 2 * t.px(8))

    def _mono_bold(self):
        """Жирный моноширинный шрифт для шапки таблицы."""
        t = self.theme
        ready = getattr(t, "font_mono_bold", None)
        if ready is not None:
            return ready
        base = getattr(t, "font_mono", None)
        try:
            source = base if isinstance(base, tkfont.Font) else tkfont.nametofont(str(base))
            bold = source.copy()
            bold.configure(weight="bold")
            self._fonts.append(bold)  # держим ссылку: tkinter удаляет шрифт вместе с объектом
            return bold
        except Exception:  # noqa: BLE001 - без жирного шрифта таблица тоже читается
            return base

    def _overstrike_font(self):
        """Шрифт с зачёркиванием для выполненных шагов плана (A24)."""
        ready = getattr(self, "_overstrike_font_obj", None)
        if ready is not None:
            return ready
        try:
            strike = tkfont.nametofont("TkTextFont").copy()
            strike.configure(overstrike=True)
        except tk.TclError:
            return tkfont.nametofont("TkTextFont")
        self._fonts.append(strike)
        self._overstrike_font_obj = strike
        return strike

    def _update_margins(self, width: int) -> None:
        """Поля так, чтобы колонка текста была по центру и не шире ~760 px."""
        t = self.theme
        text = self.text
        content = max(t.px(120), min(self._content, max(1, width - 2 * t.px(8))))
        base = max(0, (width - content) // 2)
        self._base = base
        right = base
        pad = t.px(12)
        try:
            for tag in ("assistant", "h1", "h2", "error", "hint", "system",
                        "table", "table_head", "plan_title"):
                text.tag_configure(tag, lmargin1=base, lmargin2=base, rmargin=right)
            text.tag_configure("list", lmargin1=base, lmargin2=base + t.px(18),
                               rmargin=right)
            text.tag_configure("plan_steps", lmargin1=base, lmargin2=base + t.px(8),
                               rmargin=right)
            text.tag_configure("codeblock", lmargin1=base + pad, lmargin2=base + pad,
                               rmargin=right)
            text.tag_configure("tool", lmargin1=base, lmargin2=base, rmargin=right)
            text.tag_configure("details", lmargin1=base + t.px(24),
                               lmargin2=base + t.px(24), rmargin=right)
            # «пузырь» пользователя: те же поля, что у модели, плюс поле внутри
            text.tag_configure("user", lmargin1=base + pad, lmargin2=base + pad,
                               rmargin=right + pad)
            text.tag_configure("user_label", lmargin1=base + pad, lmargin2=base + pad,
                               rmargin=right)
        except tk.TclError:
            pass
        self._configure_margin_colors()

    def _configure_margin_colors(self) -> None:
        """Фон блока начинается с отступа, а не от края Text (Tk 8.6.6+)."""
        surface = self.theme.palette.surface
        try:
            for tag in ("user", "codeblock", "table", "table_head"):
                self.text.tag_configure(tag, lmargincolor=surface, rmargincolor=surface)
        except tk.TclError:
            pass  # старый Tk: фон просто будет шире, текст читается

    def _on_configure(self, event=None) -> None:
        if event is not None and event.widget is not self.text:
            return
        try:
            width = self.text.winfo_width()
        except tk.TclError:
            return
        if width > 1:
            self._update_margins(width)
            wrap = self._card_wrap()
            alive = []
            for label in self._card_labels:
                try:
                    label.configure(wraplength=wrap)
                    alive.append(label)
                except tk.TclError:
                    pass
            self._card_labels = alive

    def _card_wrap(self) -> int:
        """Ширина переноса текста карточки: не шире переписки и не шире колонки текста."""
        t = self.theme
        try:
            width = self.text.winfo_width()
        except tk.TclError:
            width = 0
        if width <= 1:
            width = self._content
        return max(t.px(200), min(self._content, width) - t.px(64))

    def _space_tag(self, gap: int) -> str | None:
        """Тег с одним отступом сверху (spacing1 у первого символа строки)."""
        gap = int(gap)
        if gap <= 0:
            return None
        name = f"gap{gap}"
        if name in self._gap_tags:
            return name
        try:
            self.text.tag_configure(name, spacing1=gap)
        except tk.TclError:
            return None
        self._gap_tags.add(name)
        return name

    def _apply_gap(self, start, gap: int) -> None:
        """Отступ сверху только для первой строки блока (пустые строки не вставляем)."""
        if gap <= 0:
            return
        tag = self._space_tag(gap)
        if tag is None:
            return
        try:
            self.text.tag_add(tag, start, f"{start} + 1 char")
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ служебное

    def _end(self) -> str:
        return self.text.index("end-1c")

    def _ensure_newline(self) -> None:
        """Переписка должна заканчиваться переводом строки — но без пустых строк."""
        try:
            last = self.text.get("end-2c", "end-1c")
        except tk.TclError:
            return
        if last and last != "\n":
            self.text.insert(self._end(), "\n")

    def _at_bottom(self) -> bool:
        try:
            _first, last = self.text.yview()
            return last >= 0.98       # карточки-окна в переписке меняют высоту после раскладки: допуск
        except tk.TclError:
            return True

    def _follow(self, at_bottom: bool) -> None:
        if at_bottom:
            self.scroll_to_end()

    def scroll_to_end(self) -> None:
        """Показать конец переписки; ещё раз после раскладки (высота карточек известна только тогда)."""
        def see() -> None:
            try:
                self.text.see("end")
                self.text.yview_moveto(1.0)
            except tk.TclError:
                pass
        see()
        try:
            self.text.after_idle(see)
            self.text.after(120, see)
        except tk.TclError:
            pass

    def scroll_to_card(self, card) -> None:
        """Показать карточку действий в переписке (A21: щелчок по уведомлению о разрешении)."""
        mark = getattr(card, "mark", None)
        if not mark:
            self.scroll_to_end()
            return

        def see() -> None:
            try:
                if mark in self.text.mark_names():
                    self.text.see(mark)
                    return
            except tk.TclError:
                pass
            self.scroll_to_end()

        see()
        try:
            self.text.after_idle(see)
        except tk.TclError:
            pass

    def _has_text(self) -> bool:
        try:
            return bool(self.text.get("1.0", "end-1c").strip())
        except tk.TclError:
            return False

    # ------------------------------------------------------------------ открытые методы

    def clear(self) -> None:
        """Очистить переписку и отпустить картинки."""
        with _Writable(self.text):
            self.text.delete("1.0", "end")
        self._images.clear()
        self._image_viewers = [viewer for viewer in self._image_viewers
                               if self._alive(viewer)]
        self._result_cards = []
        self._result_dirs = []
        self._tool.clear()
        self._tag_calls.clear()
        self._stream_mark = None
        self._stream_text = ""
        self._plan_key = None
        self._plan_collapsed = None
        self._card_labels = []

    def append_delta(self, delta: str) -> None:
        """Дописать кусок потокового ответа модели (как есть, без разметки)."""
        if not delta:
            return
        self._stream_text += delta
        at = self._at_bottom()
        with _Writable(self.text):
            first = self._stream_mark is None
            if first:
                self._ensure_newline()
                self._stream_mark = "stream_mark"
                self.text.mark_set(self._stream_mark, self._end())
                self.text.mark_gravity(self._stream_mark, "left")
            start = self.text.index(self._end())
            self.text.insert(self._end(), delta, ("assistant",))
            if first:
                self._apply_gap(start, GAP_MESSAGE)
        self._follow(at)

    def finish_assistant(self, message) -> None:
        """Заменить потоковый текст готовым ответом с разметкой."""
        at = self._at_bottom()
        text, _images = message_parts(message)
        self._stream_text = ""
        with _Writable(self.text):
            if self._stream_mark is not None:
                try:
                    self.text.delete(self._stream_mark, "end-1c")
                    self.text.mark_unset(self._stream_mark)
                except tk.TclError:
                    pass
                self._stream_mark = None
            if text.strip():
                self._insert_blocks(text, ("assistant",), gap=GAP_MESSAGE)
        self._follow(at)
        self._add_message_meta("assistant", message)

    def flush_stream(self) -> None:
        """Оформить уже пришедший кусок потокового ответа (агент ACP перемежает текст с инструментами и планом:
        следующая строка инструмента встаёт после этого куска, а не стирается в конце хода)."""
        if self._stream_mark is None:
            return
        self.finish_assistant({"role": "assistant", "content": [{"type": "text", "text": self._stream_text}]})

    def add_assistant(self, text: str, *, message=None) -> None:
        """Готовый ответ модели (например, из сохранённого разговора)."""
        if not str(text or "").strip():
            return
        at = self._at_bottom()
        with _Writable(self.text):
            self._insert_blocks(text, ("assistant",), gap=GAP_MESSAGE)
        self._follow(at)
        self._add_message_meta("assistant", message)

    def _drop_welcome(self) -> None:
        ranges = self.text.tag_ranges("welcome")
        if ranges:
            self.text.delete(ranges[0], ranges[-1])

    def add_images(self, images) -> None:
        """Добавить картинки в конец переписки: список `{"mime", "data", "name"}` из `extract_images`.

        Размер ограничен так же, как у картинок в ответах; щелчок открывает картинку в окне мода.
        """
        at = self._at_bottom()
        with _Writable(self.text):
            for image in images or []:
                self._insert_image(image)
        self._follow(at)

    def add_result_card(self, model, *, open_callback=None, show_callback=None,
                        copy_callback=None):
        """Карточка созданной модели (A23): имя, картинка, путь и действия.

        `open_callback` обязан увести открытие в рабочий поток окна: сам виджет COM не вызывает.
        """
        from .result_ui import ResultCard

        at = self._at_bottom()
        with _Writable(self.text):
            self._ensure_newline()
            start = self.text.index(self._end())
            card = ResultCard(self.text, model, self.theme,
                              open_callback=open_callback,
                              show_callback=show_callback,
                              copy_callback=copy_callback)
            self.text.window_create(self._end(), window=card, padx=0, pady=self.theme.px(4))
            self._apply_gap(start, GAP_MESSAGE)
            self.text.insert(self._end(), "\n")
        self._result_cards.append(card)
        try:
            self._result_dirs.append(Path(model.path).parent)
        except TypeError:
            pass
        self._follow(at)
        return card

    def add_user(self, text: str, images=None, attachments=None, *, message=None) -> None:
        """Сообщение пользователя: подпись «Вы» и мягкий «пузырь»; вложения строкой «Вложение: …» и картинкой PNG."""
        at = self._at_bottom()
        with _Writable(self.text):
            self._drop_welcome()
        body = str(text or "").strip("\n")
        with _Writable(self.text):
            self._ensure_newline()
            start = self.text.index(self._end())
            self.text.insert(self._end(), "Вы\n", ("user_label",))
            self._apply_gap(start, GAP_MESSAGE)
            if body.strip():
                self._insert_blocks(body, ("user",), gap=GAP_BODY)
            self._ensure_newline()
            for block in images or []:
                self._insert_image(block)
            for block in attachments or []:
                self._insert_attachment(block)
        self._follow(at)
        self._add_message_meta("user", message)

    def _add_message_meta(self, role: str, message) -> None:
        """Строка времени и действий под сообщением (A38): «12:03 · Копировать · Повторить · Изменить и отправить».

        Действия — кликабельные теги; они зовут `message_actions_callback(message, action)`. Без callback и без текста
        в сообщении строки нет (картинки и вызовы инструментов действий не имеют).
        """
        if self.message_actions_callback is None or not isinstance(message, dict):
            return
        body = message_parts(message)[0].strip()
        if not body:
            return
        actions = ("copy", "repeat") if role == "assistant" else ("copy", "repeat", "edit")
        labels = {"copy": "Копировать", "repeat": "Повторить", "edit": "Изменить и отправить"}
        time_text = message.get("time")
        if not time_text:
            time_text = self._stamp(message)
        at = self._at_bottom()
        with _Writable(self.text):
            self._ensure_newline()
            self.text.insert(self._end(), str(time_text), ("meta",))
            self.text.insert(self._end(), " · ", ("meta",))
            for index, action in enumerate(actions):
                if index:
                    self.text.insert(self._end(), " · ", ("meta",))
                self.text.insert(self._end(), labels[action], ("meta", self._action_link(message, action)))
            self.text.insert(self._end(), "\n", ("meta",))
        self._follow(at)

    def _stamp(self, message) -> str:
        """Записать текущее время в сообщение и вернуть его (для показа и сохранения в истории)."""
        now = datetime.datetime.now().strftime("%H:%M")
        try:
            message["time"] = now
        except (TypeError, AttributeError):  # сообщение не словарь: время только на экране
            pass
        return now

    def _action_link(self, message, action: str) -> str:
        """Кликабельный тег действия над сообщением (Копировать / Повторить / Изменить и отправить)."""
        self._counter += 1
        tag = f"msg_action_{self._counter}"
        try:
            self.text.tag_configure(tag, foreground=self.theme.palette.accent)
        except tk.TclError:
            pass
        callback = self.message_actions_callback
        self.text.tag_bind(tag, "<Button-1>", lambda _e, m=message, a=action: callback(m, a))
        self.text.tag_bind(tag, "<Enter>", lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind(tag, "<Leave>", lambda _e: self.text.configure(cursor=""))
        return tag

    def add_error(self, text: str, kind: str = "other") -> None:
        at = self._at_bottom()
        with _Writable(self.text):
            self._insert_line(f"Ошибка: {text}", ("error",), GAP_MESSAGE)
            if kind == "auth":
                self._insert_line("Проверьте ключ: Провайдеры…", ("hint",), GAP_BODY)
        self._follow(at)

    def add_system(self, text: str) -> None:
        at = self._at_bottom()
        with _Writable(self.text):
            self._insert_line(str(text or ""), ("system",), GAP_MESSAGE)
        self._follow(at)

    def add_actions(self, text: str, actions, *, note: str = "") -> "ActionCard":
        """Карточка с кнопками прямо в переписке (запрос разрешения агента, вход, установка).

        actions: [(подпись, функция, главная ли кнопка)]. Нажатие вызывает функцию и гасит все кнопки карточки
        (решение принимается один раз); `ActionCard.finish(текст)` гасит их извне (отмена, конец хода).
        """
        at = self._at_bottom()
        t = self.theme
        frame = tk.Frame(self.text, background=t.palette.surface, highlightthickness=1,
                         highlightbackground=t.palette.border, padx=t.px(10), pady=t.px(8))
        label = tk.Label(frame, text=str(text or ""), background=t.palette.surface, foreground=t.palette.text,
                         font=tkfont.nametofont("TkTextFont"), justify="left", anchor="w",
                         wraplength=self._card_wrap())
        label.pack(fill="x", anchor="w")
        self._card_labels.append(label)
        if note:
            note_label = tk.Label(frame, text=note, background=t.palette.surface, foreground=t.palette.muted,
                     font=t.font_small, justify="left", anchor="w",
                     wraplength=self._card_wrap())
            note_label.pack(fill="x", anchor="w", pady=(t.px(2), 0))
            self._card_labels.append(note_label)
        row = tk.Frame(frame, background=t.palette.surface)
        row.pack(fill="x", anchor="w", pady=(t.px(6), 0))
        card = ActionCard(frame, label, on_press=self.scroll_to_end)
        from tkinter import ttk
        # кнопки в строку, а что не влезает по ширине переписки — на следующую строку
        limit = self._card_wrap() + t.px(20)
        x, line = 0, 0
        for caption, command, primary in actions:
            button = ttk.Button(row, text=caption, style="Card.Primary.TButton" if primary else "Card.TButton",
                                command=lambda fn=command, c=caption: card.press(fn, c))
            width = button.winfo_reqwidth() + t.px(6)
            if x and x + width > limit:
                x, line = 0, line + 1
            button.grid(row=line, column=len([b for b in card.buttons if int(b.grid_info().get("row", 0)) == line]),
                        sticky="w", padx=(0, t.px(6)), pady=(0, t.px(4)))
            x += width
            card.buttons.append(button)
        with _Writable(self.text):
            self._ensure_newline()
            start = self.text.index(self._end())
            self._counter += 1
            card.mark = f"card_mark_{self._counter}"
            self.text.mark_set(card.mark, start)
            self.text.mark_gravity(card.mark, "left")
            self.text.window_create(self._end(), window=frame, padx=0, pady=t.px(4))
            self._apply_gap(start, GAP_MESSAGE)
            self.text.insert(self._end(), "\n")
        self._follow(at)
        return card

    def add_plan(self, entries) -> None:
        """План агента одним блоком (A24): заголовок «План (N из M)», шаги кружком/точкой/галочкой.

        Блок обновляется на месте (не добавляется новый на каждое обновление); когда всё выполнено, шаги
        сворачиваются, заголовок щёлкается и раскрывает их снова.
        """
        entries = [entry for entry in (entries or []) if isinstance(entry, dict)
                   and str(entry.get("content") or "").strip()]
        if not entries:
            self._remove_plan()
            return
        completed = sum(1 for entry in entries if entry.get("status") == "completed")
        title = f"План ({completed} из {len(entries)})"
        key = tuple(str(entry.get("content") or "") for entry in entries)
        if key != self._plan_key:
            self._plan_collapsed = None          # новый план: снова решаем, сворачивать ли, сами
            self._plan_key = key
        collapsed = self._plan_collapsed if self._plan_collapsed is not None else completed == len(entries)
        self._plan_collapsed = collapsed
        at = self._at_bottom()
        with _Writable(self.text):
            self._replace_plan(entries, title)
            try:
                self.text.tag_configure("plan_steps", elide=collapsed)
            except tk.TclError:
                pass
        self._follow(at)

    def _remove_plan(self) -> None:
        ranges = self.text.tag_ranges("plan")
        if ranges:
            self.text.delete(ranges[0], ranges[-1])
        self._plan_key = None
        self._plan_collapsed = None

    def _replace_plan(self, entries, title: str) -> None:
        ranges = self.text.tag_ranges("plan")
        if ranges:
            start = ranges[0]
            self.text.delete(ranges[0], ranges[-1])
        else:
            self._ensure_newline()
            start = self.text.index(self._end())
        self._insert_plan_block(start, entries, title)

    def _insert_plan_block(self, start: str, entries, title: str) -> None:
        """Вставить блок плана в позиции `start` (заголовок и по строке на шаг)."""
        self.text.mark_set("_plan_cursor", start)
        self.text.mark_gravity("_plan_cursor", "right")
        self.text.insert("_plan_cursor", title + "\n", ("plan", "plan_title"))
        for entry in entries:
            status = str(entry.get("status") or "pending")
            glyph = _PLAN_GLYPH.get(status, "○")
            content = " ".join(str(entry.get("content") or "").split())
            color = _PLAN_COLOR.get(status, "plan_muted")
            self.text.insert("_plan_cursor", glyph + " ", ("plan", "plan_steps", color))
            self.text.insert("_plan_cursor", content,
                             ("plan", "plan_steps", "plan_done" if status == "completed" else color))
            self.text.insert("_plan_cursor", "\n", ("plan", "plan_steps"))
        self.text.mark_unset("_plan_cursor")

    def _toggle_plan(self) -> None:
        try:
            current = self.text.tag_cget("plan_steps", "elide")
        except tk.TclError:
            return
        elided = str(current) in ("1", "true", "True")
        self._plan_collapsed = not elided
        try:
            self.text.tag_configure("plan_steps", elide=not elided)
        except tk.TclError:
            pass

    def add_tool_start(self, call_id: str, name: str, arguments: dict) -> None:
        at = self._at_bottom()
        with _Writable(self.text):
            if call_id in self._tool:
                return
            self._create_tool_line(call_id, name, arguments, pending=True)
        self._follow(at)

    def add_tool_result(self, call_id: str, name: str, is_error: bool, message) -> None:
        """Обновить строку инструмента и добавить свёрнутые подробности с картинками."""
        at = self._at_bottom()
        text, images = message_parts(message)
        model = None if is_error else self._find_created(name, message)
        with _Writable(self.text):
            info = self._tool.get(call_id)
            if info is None:
                info = self._create_tool_line(call_id, name, {}, pending=True)
            if info.get("done"):
                return
            info["done"] = True

            first = text.splitlines()[0].strip() if text else ""
            if is_error:
                line = f"✗ {tool_label(name)}: {first[:120]}" if first else f"✗ {tool_label(name)}"
            else:
                line = f"✓ {tool_label(name)}"
            line_tag = info["line_tag"]
            details_tag = info["details_tag"]
            mark = info["mark"]

            try:
                start = self.text.index(mark)
                end = self.text.index(f"{mark} lineend")
                self.text.delete(start, end)
                self.text.insert(start, line,
                                 ("tool", "tool_err" if is_error else "tool_ok", line_tag))
            except tk.TclError:
                return

            # Строка инструмента всегда кончается видимым переводом строки; подробности это целые строки после
            # неё (вместе со своим последним переводом строки), поэтому скрытые подробности не склеивают
            # строку инструмента со следующей.
            details = self._details_text(info.get("args") or {}, text)
            self.text.tag_configure(details_tag, elide=True)
            pos = self.text.index(f"{mark} lineend + 1 char")
            self.text.insert(pos, details + "\n", ("details", details_tag))
        # Картинка созданной модели показывается в карточке A23, поэтому отдельно не дублируем её.
        if model is not None and model.image:
            rest = []
            skipped = False
            for block in images:
                if not skipped and self._image_data(block) == model.image:
                    skipped = True
                    continue
                rest.append(block)
            images = rest
        if images:
            self.add_images(images)
        if model is not None:
            self.add_result_card(model,
                                 open_callback=self.open_path_callback,
                                 show_callback=self.show_path_callback,
                                 copy_callback=self.copy_path_callback)
        self._follow(at)

    def render_conversation(self, messages) -> None:
        """Показать сохранённый разговор (вызовы инструментов свёрнуты)."""
        self.clear()
        for message in messages or []:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "user":
                text, images = message_parts(message)
                attachments = [b for b in message.get("content") or []
                               if isinstance(b, dict) and b.get("type") == "attachment"]
                self.add_user(text, images, attachments, message=message)
            elif role == "assistant":
                text, _images = message_parts(message)
                if text.strip():
                    self.add_assistant(text, message=message)
                for block in message.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_call":
                        self.add_tool_start(str(block.get("id") or ""),
                                            str(block.get("name") or ""),
                                            block.get("arguments") or {})
            elif role == "tool":
                self.add_tool_result(str(message.get("tool_call_id") or ""),
                                     str(message.get("name") or ""),
                                     bool(message.get("is_error")), message)

    # ------------------------------------------------------------------ внутреннее

    def _find_created(self, tool_name: str, message):
        """Созданная модель из результата инструмента (A23), либо None."""
        try:
            return result_card_mod.find_created(tool_name, message)
        except Exception:  # noqa: BLE001 - разбор результата не должен ломать переписку
            return None

    def _insert_line(self, content: str, tags: tuple, gap: int = GAP_MESSAGE) -> None:
        """Одна служебная строка (ошибка, подсказка, системное сообщение)."""
        content = str(content or "")
        if not content.strip():
            return
        self._ensure_newline()
        start = self.text.index(self._end())
        self.text.insert(self._end(), content, tags)
        self._apply_gap(start, gap)
        self.text.insert(self._end(), "\n", tags)

    def _insert_block(self, content: str, tags: tuple, gap: int, *, inline: bool) -> None:
        """Один блок текста: отступ сверху через тег, без пустых строк-разделителей."""
        if not content:
            return
        self._ensure_newline()
        start = self.text.index(self._end())
        if inline:
            self._insert_inline(content, tags)
        else:
            self.text.insert(self._end(), content, tags)
        self._apply_gap(start, gap)
        self.text.insert(self._end(), "\n", tags)

    def _insert_table(self, lines, tags: tuple, gap: int) -> None:
        """Таблица Markdown: моноширинный блок, шапка жирным."""
        formatted = format_table(parse_table(lines))
        if not formatted:
            return
        self._ensure_newline()
        start = self.text.index(self._end())
        block_tags = tags + ("table",)
        self.text.insert(self._end(), "\n".join(formatted), block_tags)
        head_end = f"{start} + {len(formatted[0])} chars"
        try:
            self.text.tag_add("table_head", start, head_end)
        except tk.TclError:
            pass
        self._apply_gap(start, gap)
        self.text.insert(self._end(), "\n", block_tags)

    def _insert_blocks(self, text: str, tags: tuple, *, gap: int) -> None:
        """Вставить текст сообщения блоками: абзацы, списки, код, таблицы, заголовки."""
        blocks = split_blocks(text)
        for number, (kind, payload) in enumerate(blocks):
            block_gap = gap if number == 0 else self._gap_for(kind)
            if kind == "heading":
                level, title = payload  # type: ignore[misc]
                style = "h1" if int(level) <= 1 else "h2"
                self._insert_block(str(title), tags + (style,), block_gap, inline=True)
            elif kind == "list":
                self._insert_block(str(payload), tags + ("list",), block_gap, inline=True)
            elif kind == "code":
                self._insert_block(str(payload), tags + ("codeblock",), block_gap,
                                   inline=False)
            elif kind == "table":
                self._insert_table(payload, tags, block_gap)
            else:
                self._insert_block(str(payload), tags, block_gap, inline=True)

    @staticmethod
    def _gap_for(kind: str) -> int:
        """Отступ сверху для блока внутри сообщения."""
        if kind == "heading":
            return GAP_HEADING
        if kind == "list":
            return GAP_LIST
        if kind == "code":
            return GAP_CODE
        if kind == "table":
            return GAP_TABLE
        return GAP_PARAGRAPH

    def _insert_markdown(self, text: str, tags: tuple) -> None:
        """Совместимость: разметка сообщения теми же блоками."""
        self._insert_blocks(text, tags, gap=GAP_MESSAGE)

    def _create_tool_line(self, call_id: str, name: str, arguments: dict, *, pending: bool) -> dict:
        self._counter += 1
        n = self._counter
        info = {
            "name": name,
            "args": arguments or {},
            "line_tag": f"tool_line_{n}",
            "details_tag": f"tool_det_{n}",
            "mark": f"tool_mark_{n}",
            "done": False,
        }
        self._tool[call_id] = info
        self._tag_calls[info["line_tag"]] = call_id
        self._ensure_newline()
        self.text.mark_set(info["mark"], self._end())
        self.text.mark_gravity(info["mark"], "left")
        label = f"⚙ {tool_label(name)} — выполняется…" if pending else f"⚙ {tool_label(name)}"
        self.text.insert(self._end(), label, ("tool", info["line_tag"]))
        self.text.insert(self._end(), "\n", ("tool",))
        return info

    def _details_text(self, arguments: dict, result: str) -> str:
        try:
            args = json.dumps(arguments, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            args = str(arguments)
        parts = ["Аргументы:", args]
        if result:
            parts += ["", "Результат:", result]
        return "\n".join(parts)[: self.MAX_DETAILS]

    def _insert_inline(self, line: str, tags: tuple) -> None:
        pos = 0
        for match in _INLINE.finditer(line):
            if match.start() > pos:
                self._insert_with_paths(line[pos:match.start()], tags)
            if match.group(1) is not None:
                self._insert_with_paths(match.group(1), tags + ("bold",))
            else:
                self._insert_with_paths(match.group(2), tags + ("code",))
            pos = match.end()
        if pos < len(line):
            self._insert_with_paths(line[pos:], tags)

    # ------------------------------------------------------------------ ссылки на документы (A23)

    def _path_dirs(self) -> list:
        source = self.path_dirs
        if callable(source):
            try:
                source = source()
            except Exception:  # noqa: BLE001 - папки ссылок не должны ронять переписку
                return []
        if isinstance(source, (str, bytes)) or source is None:
            return [] if source is None else [source]
        try:
            return list(source)
        except TypeError:
            return []

    def _insert_with_paths(self, text: str, tags: tuple) -> None:
        """Вставить текст, превратив существующие пути к документам КОМПАС в ссылки."""
        if not text:
            return
        allowed = self._path_dirs() + list(self._result_dirs)
        if not allowed:
            self.text.insert(self._end(), text, tags)
            return
        try:
            found = result_card_mod.find_paths(text, allowed)
        except Exception:  # noqa: BLE001 - проверка путей не должна ронять переписку
            found = []
        if not found:
            self.text.insert(self._end(), text, tags)
            return
        pos = 0
        for start, end, path in found:
            if start > pos:
                self.text.insert(self._end(), text[pos:start], tags)
            self.text.insert(self._end(), text[start:end], tags + (self._path_link(path),))
            pos = end
        if pos < len(text):
            self.text.insert(self._end(), text[pos:], tags)

    def _path_link(self, path) -> str:
        self._counter += 1
        tag = f"path_link_{self._counter}"
        try:
            self.text.tag_configure(tag, foreground=self.theme.palette.accent, underline=True)
        except tk.TclError:
            pass
        self.text.tag_bind(tag, "<Button-1>", lambda _e, p=path: self._open_path(p))
        self.text.tag_bind(tag, "<Enter>", lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind(tag, "<Leave>", lambda _e: self.text.configure(cursor=""))
        return tag

    def _open_path(self, path) -> None:
        callback = self.open_path_callback
        if callback is not None:
            callback(path)

    def _insert_attachment(self, block) -> None:
        """Вложение человека: подпись с видом и размером, у PNG и GIF ещё и картинка из копии в папке диалога."""
        try:
            size = int(block.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        label = describe(str(block.get("kind") or ""), str(block.get("mime") or ""), size,
                         block.get("width"), block.get("height"))
        self.text.insert(self._end(), f"Вложение: {block.get('name') or 'файл'} ({label})\n", ("user", "hint"))
        loader = self.attachment_loader
        if loader is None or block.get("mime") not in ("image/png", "image/gif"):
            return
        try:
            data = loader(str(block.get("file") or ""))
        except Exception:  # noqa: BLE001 - копию могли удалить: остаётся подпись
            return
        self._insert_image({"mime": block.get("mime") or "image/png", "data": data,
                            "name": block.get("name") or "вложение"})

    def _insert_image(self, block) -> None:
        """Картинка в переписке; щелчок по ней открывает `image_view.ImageViewer`."""
        if not isinstance(block, dict) or not self._image_data(block):
            return
        self._ensure_newline()
        start = self.text.index(self._end())
        photo = self._photo(block)
        if photo is None:
            # JPEG и редкие форматы без Pillow: остаётся подпись, по ней открывается просмотр.
            name = str(block.get("name") or "картинка")
            mime = str(block.get("mime") or block.get("mimeType") or "")
            kind = {"image/jpeg": "JPEG", "image/jpg": "JPEG", "image/png": "PNG",
                    "image/gif": "GIF"}.get(mime.lower(), mime)
            label = f"Картинка: {name}" + (f" ({kind})" if kind else "")
            tag = self._image_link(block)
            self.text.insert(self._end(), label, ("hint", tag))
            self.text.insert(self._end(), "\n")
            try:
                self.text.tag_add(tag, start, f"{start} + {len(label)} chars")
            except tk.TclError:
                pass
            return
        self.text.image_create(self._end(), image=photo, padx=self.theme.px(4),
                               pady=self.theme.px(4))
        self.text.insert(self._end(), "\n")
        tag = self._image_link(block)
        try:
            self.text.tag_add(tag, start, f"{start} + 1 char")
        except tk.TclError:
            pass

    def _image_link(self, block) -> str:
        """Тег картинки: открытие в окне мода, курсор-рука; внешний просмотрщик не запускается."""
        self._counter += 1
        tag = f"image_link_{self._counter}"
        self.text.tag_configure(tag)
        self.text.tag_bind(tag, "<Button-1>", lambda _e, b=block: self._open_image(b))
        self.text.tag_bind(tag, "<Enter>", lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind(tag, "<Leave>", lambda _e: self.text.configure(cursor=""))
        return tag

    def _open_image(self, block) -> None:
        try:
            from .image_view import show_image

            viewer = show_image(self.text, block, self.theme)
        except Exception:  # noqa: BLE001 - битая картинка не должна ронять переписку
            return
        self._image_viewers = [item for item in self._image_viewers if self._alive(item)]
        self._image_viewers.append(viewer)

    @staticmethod
    def _alive(widget) -> bool:
        try:
            return bool(widget.winfo_exists())
        except tk.TclError:
            return False

    @staticmethod
    def _image_data(block) -> bytes:
        """`data` картинки: байты (`extract_images`) или base64 (внутренние сообщения и data: URL)."""
        data = block.get("data")
        if isinstance(data, (bytes, bytearray, memoryview)):
            return bytes(data)
        if not isinstance(data, str) or not data:
            return b""
        if data.startswith("data:"):
            _prefix, sep, data = data.partition(",")
            if not sep:
                return b""
        try:
            return base64.b64decode("".join(data.split()), validate=True)
        except (binascii.Error, ValueError):
            return b""

    def _photo(self, block):
        data = self._image_data(block)
        if not data:
            return None
        try:
            photo = tk.PhotoImage(master=self.text,
                                  data=base64.b64encode(data).decode("ascii"))
        except tk.TclError:
            return None
        max_w = self.theme.px(self.MAX_IMAGE_W)
        max_h = self.theme.px(self.MAX_IMAGE_H)
        width, height = photo.width(), photo.height()
        if width > max_w or height > max_h:
            factor = max(1, math.ceil(max(width / max_w, height / max_h)))
            try:
                photo = photo.subsample(factor, factor)
            except tk.TclError:
                return None
        self._images.append(photo)
        return photo

    def _on_click(self, event):
        try:
            index = self.text.index(f"@{event.x},{event.y}")
            tags = self.text.tag_names(index)
        except tk.TclError:
            return None
        if "plan_title" in tags:
            self._toggle_plan()
            return None
        for tag in tags:
            call_id = self._tag_calls.get(tag)
            if call_id is None:
                continue
            info = self._tool.get(call_id)
            if info is not None and tag == info["line_tag"]:
                self._toggle_details(info)
            return None
        return None

    def _toggle_details(self, info: dict) -> None:
        details = info["details_tag"]
        try:
            current = self.text.tag_cget(details, "elide")
        except tk.TclError:
            return
        elided = str(current) in ("1", "true", "True")
        try:
            self.text.tag_configure(details, elide=not elided)
        except tk.TclError:
            pass

