"""Горячие клавиши MKGA: работают при любой раскладке и привычно для Windows.

Tk привязывает Ctrl+C / Ctrl+V / Ctrl+X / Ctrl+A к keysym латинских букв, поэтому на русской
раскладке (keysym ``Cyrillic_es``, ``Cyrillic_em``, ``Cyrillic_ef``, ...) они не срабатывают —
хотя Windows присылает тот же виртуальный код клавиши (C=67, V=86, X=88, A=65). Здесь эти
действия навешиваются на классы текстовых виджетов по ``event.keycode``, поэтому раскладка
больше не важна.

Заодно добавляются привычные по Windows Ctrl+Backspace и Ctrl+Delete (удалить слово перед
курсором / после курсора): в Tk они стирают по одному символу. Ctrl+Left/Right не трогаем —
они уже работают штатно.

    from mkga.ui import keys
    keys.install(root)      # вызывается из apply_theme(); повторный вызов безопасен

Модуль не импортирует mkga.ui.theme, поэтому циклического импорта нет.
"""

from __future__ import annotations

import tkinter as tk

# Классы виджетов с текстовым вводом, которым нужны наши привязки.
TEXT_CLASSES = ("TEntry", "Entry", "TCombobox", "Text", "TSpinbox", "Spinbox")

# Виртуальный код клавиши Windows -> виртуальное событие Tk (код одинаков в любой раскладке).
_ACTION_BY_KEYCODE = {67: "<<Copy>>", 86: "<<Paste>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}

# Действия, недопустимые в поле «только для чтения». Копирование и выделение разрешены всегда.
_WRITE_ACTIONS = ("<<Paste>>", "<<Cut>>")


def prev_word_start(text: str, pos: int) -> int:
    """Начало слова слева от позиции ``pos`` — как Ctrl+Backspace в Windows.

    Пробелы левее курсора пропускаются, затем берётся слово целиком:
    ``prev_word_start("ab  cd", 4)`` даёт 0, ``prev_word_start("abc", 0)`` даёт 0.
    """
    i = min(pos, len(text))
    while i > 0 and text[i - 1].isspace():
        i -= 1
    while i > 0 and not text[i - 1].isspace():
        i -= 1
    return i


def next_word_end(text: str, pos: int) -> int:
    """Конец слова справа от позиции ``pos`` — как Ctrl+Delete в Windows.

    Пробелы правее курсора пропускаются, затем берётся слово целиком:
    ``next_word_end("ab  cd", 2)`` даёт 6, ``next_word_end("ab", 2)`` даёт 2.
    """
    i = max(0, min(pos, len(text)))
    while i < len(text) and text[i].isspace():
        i += 1
    while i < len(text) and not text[i].isspace():
        i += 1
    return i


def _is_readonly(widget: tk.Misc) -> bool:
    """Виджет только для чтения: у ttk это состояния disabled/readonly, у tk — опция state."""
    try:
        if widget.instate(("disabled",)) or widget.instate(("readonly",)):
            return True
    except (AttributeError, tk.TclError):
        pass
    try:
        return str(widget.cget("state")) in ("disabled", "readonly")
    except tk.TclError:
        return False


def _on_control_key(event: tk.Event) -> str | None:
    """Ctrl+буква по виртуальному коду клавиши: работает и на русской раскладке."""
    keysym = str(event.keysym)
    if len(keysym) == 1 and keysym.isascii():
        return None      # латинская раскладка: штатные привязки Tk уже всё сделали
    action = _ACTION_BY_KEYCODE.get(event.keycode)
    if action is None:
        return None
    widget = event.widget
    if action in _WRITE_ACTIONS and _is_readonly(widget):
        return "break"
    try:
        widget.event_generate(action)
    except tk.TclError:
        pass
    return "break"


def _on_control_backspace(event: tk.Event) -> str:
    """Ctrl+Backspace: удалить слово перед курсором (или выделение)."""
    _delete_word(event.widget, back=True)
    return "break"


def _on_control_delete(event: tk.Event) -> str:
    """Ctrl+Delete: удалить слово после курсора (или выделение)."""
    _delete_word(event.widget, back=False)
    return "break"


def _delete_word(widget: tk.Misc, back: bool) -> None:
    """Удалить выделение, а без него — слово слева (``back``) или справа от курсора."""
    if _is_readonly(widget):
        return
    try:
        if isinstance(widget, tk.Text):
            _delete_word_text(widget, back)
        else:
            _delete_word_entry(widget, back)
    except tk.TclError:
        pass


def _delete_word_entry(widget: tk.Misc, back: bool) -> None:
    """Удаление слова в однострочном поле (Entry, TEntry, TCombobox, Spinbox, TSpinbox)."""
    if widget.selection_present():
        widget.delete("sel.first", "sel.last")
        return
    pos = int(widget.index("insert"))
    text = str(widget.get())
    if back:
        start = prev_word_start(text, pos)
        if start < pos:
            widget.delete(start, pos)
    else:
        end = next_word_end(text, pos)
        if end > pos:
            widget.delete(pos, end)


def _delete_word_text(widget: tk.Text, back: bool) -> None:
    """Удаление слова в многострочном поле Text (в пределах текущей строки)."""
    if widget.tag_ranges("sel"):
        widget.delete("sel.first", "sel.last")
        return
    if back:
        before = str(widget.get("insert linestart", "insert"))
        if not before:
            widget.delete("insert -1c", "insert")   # начало строки: как в Windows, убираем перевод строки
            return
        count = len(before) - prev_word_start(before, len(before))
        if count > 0:
            widget.delete(f"insert -{count}c", "insert")
    else:
        after = str(widget.get("insert", "insert lineend"))
        if not after:
            widget.delete("insert", "insert +1c")   # конец строки: склеиваем со следующей
            return
        count = next_word_end(after, 0)
        if count > 0:
            widget.delete("insert", f"insert +{count}c")


def install(root: tk.Misc) -> None:
    """Включить горячие клавиши MKGA для окна ``root`` (один раз, повторный вызов безопасен).

    Tk не знает про раскладку: Ctrl+C/V/X/A привязаны к keysym латинских букв, а на русской
    раскладке приходят кириллические. Поэтому действия дублируются по ``event.keycode``
    (виртуальный код Windows) для классов текстовых виджетов, а Ctrl+Backspace/Ctrl+Delete
    получают виндовое поведение «удалить слово».
    """
    if getattr(root, "_mkga_keys_installed", False):
        return
    root._mkga_keys_installed = True  # type: ignore[attr-defined]
    for cls in TEXT_CLASSES:
        # add="+": у TEntry уже есть пустая привязка <Control-Key> (гасит вставку символа),
        # наш обработчик дописывается к ней и срабатывает после неё.
        root.bind_class(cls, "<Control-KeyPress>", _on_control_key, add="+")
        root.bind_class(cls, "<Control-BackSpace>", _on_control_backspace, add="+")
        root.bind_class(cls, "<Control-Delete>", _on_control_delete, add="+")
