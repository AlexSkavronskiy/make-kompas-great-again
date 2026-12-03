"""Подсказки «?» и надписи-ссылки (mkga/ui/tooltip.py). Без дисплея пропускаются."""

from __future__ import annotations

import tkinter as tk
import unittest

from mkga.ui.theme import LIGHT, apply_theme
from mkga.ui.tooltip import Tooltip, help_icon, link_label


class TooltipTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - нет дисплея
            self.skipTest(f"нет дисплея: {exc}")
        self.root.withdraw()
        self.root._mkga_theme = apply_theme(self.root, LIGHT)

    def tearDown(self) -> None:
        self.root.destroy()

    def test_help_icon_shows_and_hides(self) -> None:
        icon = help_icon(self.root, "Пояснение")
        icon.pack()
        tip: Tooltip = icon.tooltip
        tip.show()
        self.assertIsNotNone(tip._tip)
        tip.hide()
        self.assertIsNone(tip._tip)

    def test_link_opens_url(self) -> None:
        opened = []
        link = link_label(self.root, "Ключ API", "https://example.org/keys", opener=opened.append)
        link.pack()
        link.event_generate("<Button-1>")
        self.assertEqual(opened, ["https://example.org/keys"])

    def test_link_without_url_is_plain_label(self) -> None:
        label = link_label(self.root, "Ключ API", None)
        self.assertFalse(hasattr(label, "url"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
