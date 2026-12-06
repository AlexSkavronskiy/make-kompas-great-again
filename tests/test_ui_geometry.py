"""`theme.geometry_over`: окна-диалоги открываются над окном-владельцем, а не в углу экрана. Без дисплея пропускаются."""

from __future__ import annotations

import re
import tkinter as tk
import unittest

from mkga.ui.theme import geometry_over


class GeometryOverTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - нет дисплея
            self.skipTest(f"нет дисплея: {exc}")
        self.addCleanup(self.root.destroy)

    def parse(self, text: str) -> tuple[int, int, int, int]:
        w, h, x, y = map(int, re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", text).groups())
        return w, h, x, y

    def test_centered_over_owner_and_inside_screen(self) -> None:
        self.root.geometry("600x500+400+200")
        self.root.update()
        w, h, x, y = self.parse(geometry_over(self.root, 300, 200))
        self.assertEqual((w, h), (300, 200))
        owner_x, owner_y = self.root.winfo_rootx(), self.root.winfo_rooty()
        self.assertEqual(x, owner_x + (self.root.winfo_width() - 300) // 2)
        self.assertGreaterEqual(y, owner_y)
        self.assertNotEqual((x, y), (0, 0))

    def test_never_off_screen(self) -> None:
        self.root.geometry("200x200+0+0")
        self.root.update()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h, x, y = self.parse(geometry_over(self.root, sw + 500, 400))
        self.assertEqual((w, x), (sw, 0))
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(y + h, sh)


if __name__ == "__main__":
    unittest.main()
