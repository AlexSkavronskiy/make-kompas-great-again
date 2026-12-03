"""Тесты горячих клавиш MKGA (mkga/ui/keys.py): любая раскладка и удаление по словам.

Tk на Windows не умеет `event_generate` с кириллическим keysym («no keycode for keysym»), а клавишные события в
скрытое окно не доходят. Поэтому здесь обработчики, которые `keys.install` вешает на классы виджетов, вызываются
напрямую с событием, как его присылает Tk при русской раскладке (keysym кириллический, keycode тот же). Настоящие
нажатия клавиш через Windows проверены отдельно (03.12.2026, `keybd_event`, русская и английская раскладки).
"""

from __future__ import annotations

import tkinter as tk
import unittest
from tkinter import ttk
from types import SimpleNamespace

from mkga.ui import keys
from mkga.ui.theme import apply_theme
from tests.test_ui import display_available


class WordBoundsTest(unittest.TestCase):
    """Расчёт границ слова: чистые функции, без Tk."""

    def test_prev_word_start(self):
        """Начало слова слева: пробелы пропускаются, затем слово."""
        self.assertEqual(keys.prev_word_start("Втулка диаметр двадцать", 23), 15)
        self.assertEqual(keys.prev_word_start("ab  cd", 4), 0)
        self.assertEqual(keys.prev_word_start("abc", 0), 0)

    def test_next_word_end(self):
        """Конец слова справа: пробелы пропускаются, затем слово."""
        self.assertEqual(keys.next_word_end("Втулка диаметр", 0), 6)
        self.assertEqual(keys.next_word_end("ab  cd", 2), 6)
        self.assertEqual(keys.next_word_end("ab", 2), 2)


@unittest.skipUnless(display_available(), "нужен дисплей")
class HotkeysTest(unittest.TestCase):
    """Русские Ctrl+C/V/X/A и Ctrl+BackSpace/Delete на настоящих виджетах."""

    TEXT = "Втулка диаметр двадцать"

    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        apply_theme(self.root)
        self.entry = self._field(self.TEXT)

    def tearDown(self):
        self.root.destroy()

    def _field(self, text: str = "") -> ttk.Entry:
        widget = ttk.Entry(self.root)
        widget.pack()
        if text:
            widget.insert(0, text)
        self.root.update()
        return widget

    def _ctrl(self, widget, keysym: str, keycode: int):
        result = keys._on_control_key(SimpleNamespace(widget=widget, keysym=keysym, keycode=keycode))
        self.root.update()
        return result

    def test_install_binds_all_text_classes_once(self):
        for cls in keys.TEXT_CLASSES:
            for seq in ("<Control-Key>", "<Control-Key-BackSpace>", "<Control-Key-Delete>"):
                self.assertIn(seq, self.root.bind_class(cls), (cls, seq))
        before = self.root.bind_class("TEntry", "<Control-Key>")
        keys.install(self.root)                       # повторный вызов не дублирует
        self.assertEqual(self.root.bind_class("TEntry", "<Control-Key>"), before)

    def test_russian_copy_paste_cut_select_all(self):
        self.entry.selection_range(0, 6)
        self.root.clipboard_clear()
        self.root.clipboard_append("пусто")
        self.assertEqual(self._ctrl(self.entry, "Cyrillic_es", 67), "break")
        self.assertEqual(self.root.clipboard_get(), "Втулка")
        other = self._field()
        other.focus_set()
        self._ctrl(other, "Cyrillic_em", 86)
        self.assertEqual(other.get(), "Втулка")
        self.entry.selection_clear()
        self._ctrl(self.entry, "Cyrillic_ef", 65)
        self.assertTrue(self.entry.selection_present())
        self._ctrl(self.entry, "Cyrillic_che", 88)
        self.assertEqual(self.entry.get(), "")
        self.assertEqual(self.root.clipboard_get(), self.TEXT)

    def test_latin_letters_left_to_tk(self):
        self.assertIsNone(self._ctrl(self.entry, "v", 86))   # иначе была бы двойная вставка
        self.assertIsNone(self._ctrl(self.entry, "C", 67))   # Caps Lock

    def test_readonly_field_does_not_paste_or_cut(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("лишнее")
        field = self._field("текст")
        field.state(["disabled"])
        self._ctrl(field, "Cyrillic_em", 86)
        field.selection_range(0, "end")
        self._ctrl(field, "Cyrillic_che", 88)
        self.assertEqual(field.get(), "текст")
        combo = ttk.Combobox(self.root, values=["а"], state="readonly")
        combo.current(0)
        self._ctrl(combo, "Cyrillic_em", 86)
        self.assertEqual(combo.get(), "а")

    def test_ctrl_backspace_and_delete_in_entry(self):
        self.entry.icursor("end")
        keys._on_control_backspace(SimpleNamespace(widget=self.entry))
        self.assertEqual(self.entry.get(), "Втулка диаметр ")
        self.entry.icursor(0)
        keys._on_control_delete(SimpleNamespace(widget=self.entry))
        self.assertEqual(self.entry.get(), " диаметр ")
        self.entry.selection_range(1, 4)
        keys._on_control_backspace(SimpleNamespace(widget=self.entry))
        self.assertEqual(self.entry.get(), " метр ")

    def test_ctrl_backspace_in_text(self):
        text = tk.Text(self.root, height=2)
        text.pack()
        text.insert("1.0", "один\nдва три")
        text.mark_set("insert", "end-1c")
        keys._on_control_backspace(SimpleNamespace(widget=text))
        self.assertEqual(text.get("1.0", "end-1c"), "один\nдва ")
        text.mark_set("insert", "2.0")
        keys._on_control_backspace(SimpleNamespace(widget=text))      # начало строки: склеить строки
        self.assertEqual(text.get("1.0", "end-1c"), "одиндва ")
        text.configure(state="disabled")
        keys._on_control_backspace(SimpleNamespace(widget=text))
        self.assertEqual(text.get("1.0", "end-1c"), "одиндва ")


if __name__ == "__main__":
    unittest.main()
