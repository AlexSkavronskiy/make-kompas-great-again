"""Тесты разбора Markdown в окне агента (без Tk и без дисплея)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from mkga_agent.render import (  # noqa: E402
    format_table,
    list_item,
    parse_table,
    split_blocks,
)


class ParseTableTests(unittest.TestCase):
    def test_separator_row_dropped(self) -> None:
        lines = ["| Деталь | Ø |", "|---|:--:|", "| Втулка | 20 |"]
        self.assertEqual(parse_table(lines), [["Деталь", "Ø"], ["Втулка", "20"]])

    def test_inline_markup_stripped(self) -> None:
        rows = parse_table(["| **Имя** | `код` |"])
        self.assertEqual(rows, [["Имя", "код"]])

    def test_aligned_separator(self) -> None:
        rows = parse_table(["| a | b | c |", "|:--|:--:|--:|", "| 1 | 2 | 3 |"])
        self.assertEqual(rows, [["a", "b", "c"], ["1", "2", "3"]])

    def test_foreign_lines_ignored(self) -> None:
        self.assertEqual(parse_table(["текст", "| a |"]), [["a"]])

    def test_empty(self) -> None:
        self.assertEqual(parse_table([]), [])
        self.assertEqual(parse_table(None), [])


class FormatTableTests(unittest.TestCase):
    def test_columns_padded(self) -> None:
        rows = [["a", "b"], ["ccc", "d"]]
        self.assertEqual(format_table(rows), ["a    │ b", "ccc  │ d"])

    def test_ragged_rows(self) -> None:
        self.assertEqual(format_table([["a", "b"], ["ccc"]]), ["a    │ b", "ccc  │"])   # недостающая ячейка пустая, столбцы сохраняются

    def test_empty(self) -> None:
        self.assertEqual(format_table([]), [])
        self.assertEqual(format_table([[]]), [])

    def test_single_row(self) -> None:
        self.assertEqual(format_table([["Деталь", "Ø"]]), ["Деталь  │ Ø"])


class ListItemTests(unittest.TestCase):
    def test_bullets(self) -> None:
        self.assertEqual(list_item("- раз"), "• раз")
        self.assertEqual(list_item("* раз"), "• раз")
        self.assertEqual(list_item("+ раз"), "• раз")

    def test_numbers_kept(self) -> None:
        self.assertEqual(list_item("1. раз"), "1. раз")
        self.assertEqual(list_item("12) раз"), "12. раз")

    def test_not_a_list(self) -> None:
        self.assertIsNone(list_item("просто текст"))
        self.assertIsNone(list_item("-1 градус"))
        self.assertIsNone(list_item(""))


class SplitBlocksTests(unittest.TestCase):
    def test_blank_lines_collapse(self) -> None:
        blocks = split_blocks("Первый\n\n\n\nВторой")
        self.assertEqual(blocks, [("para", "Первый"), ("para", "Второй")])

    def test_soft_wrap_joined(self) -> None:
        self.assertEqual(split_blocks("раз\nдва"), [("para", "раз два")])

    def test_code_block(self) -> None:
        blocks = split_blocks("```\na = 1\nb = 2\n```")
        self.assertEqual(blocks, [("code", "a = 1\nb = 2")])

    def test_heading_and_list(self) -> None:
        blocks = split_blocks("## Итог\n- раз\n* два\n1. три")
        self.assertEqual(blocks, [("heading", (2, "Итог")), ("list", "• раз"),
                                  ("list", "• два"), ("list", "1. три")])

    def test_table_block(self) -> None:
        blocks = split_blocks("| a | b |\n|---|---|\n| 1 | 2 |")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0][0], "table")
        self.assertEqual(len(blocks[0][1]), 3)  # type: ignore[arg-type]

    def test_paragraph_between_blocks(self) -> None:
        blocks = split_blocks("Текст\n- пункт\nЕщё текст")
        self.assertEqual(blocks, [("para", "Текст"), ("list", "• пункт"),
                                  ("para", "Ещё текст")])

    def test_trailing_newlines_stripped(self) -> None:
        self.assertEqual(split_blocks("текст\n\n\n"), [("para", "текст")])

    def test_empty(self) -> None:
        self.assertEqual(split_blocks(""), [])
        self.assertEqual(split_blocks("   \n\n"), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

