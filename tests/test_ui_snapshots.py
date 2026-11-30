"""Тесты проверки графики по снимкам (T05, tools/check_ui_snapshots.py).

Сравнение картинок проверяется на искусственных снимках всегда, когда есть Pillow. Полный прогон с настоящими окнами снимает
экран: ему нужен свободный рабочий стол (мышь не трогать, поверх окон ничего), поэтому он включается переменной
`MKGA_UI_SNAPSHOTS=1`; на CI (раннер без дисплея) и по умолчанию пропускается.
"""

import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests.test_ui import display_available

try:
    from PIL import Image, ImageDraw
except ImportError:                      # Pillow не входит в зависимости проекта (инструмент разработки)
    Image = None

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "check_ui_snapshots.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("check_ui_snapshots", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipIf(Image is None, "нет Pillow (pip install pillow)")
class CompareTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()

    def image(self, size=(400, 300), color=(240, 240, 245)):
        return Image.new("RGB", size, color)

    def test_identical_images_match(self):
        a = self.image()
        self.assertIsNone(self.tool.compare(a, a.copy(), 100)[0])

    def test_font_smoothing_noise_is_tolerated(self):
        a, b = self.image(), self.image()
        draw = ImageDraw.Draw(b)
        for x in range(0, 400, 7):                         # редкие слабые отличия (сглаживание шрифта)
            draw.point((x, 100), fill=(228, 228, 235))
        self.assertIsNone(self.tool.compare(a, b, 100)[0])

    def test_a_missing_chunk_is_reported_with_its_position(self):
        a, b = self.image(), self.image()
        ImageDraw.Draw(b).rectangle((200, 120, 300, 200), fill=(0, 0, 0))   # пропал/появился большой кусок
        problem, diff = self.tool.compare(a, b, 100)
        self.assertIn("пятно отличия", problem)
        self.assertIsNotNone(diff)

    def test_different_size_is_reported(self):
        problem, diff = self.tool.compare(self.image((400, 300)), self.image((420, 300)), 100)
        self.assertIn("размер снимка", problem)
        self.assertIsNone(diff)

    def test_scenarios_cover_both_themes_and_all_windows(self):
        names = set(self.tool.scenarios())
        for theme in ("light", "dark"):
            for part in ("components-din912", "components-longest", "hub-catalog", "hub-installed", "hub-history", "demo"):
                self.assertIn(f"{part}_{theme}", names)

    def test_baselines_are_present_and_named_with_scale_and_theme(self):
        files = sorted(p.name for p in (ROOT / "tests" / "snapshots").glob("*.png"))
        self.assertTrue(files)
        for name in files:
            stem = name[:-4]
            _, scale, theme = stem.rsplit("_", 2)
            self.assertTrue(scale.startswith("s") and scale[1:].isdigit(), name)
            self.assertIn(theme, ("light", "dark"), name)


@unittest.skipUnless(os.environ.get("MKGA_UI_SNAPSHOTS") == "1" and display_available() and Image is not None,
                     "полный прогон снимает экран: включите MKGA_UI_SNAPSHOTS=1 на свободном рабочем столе (нужен Pillow)")
class FullRunTests(unittest.TestCase):
    def test_windows_match_the_approved_snapshots(self):
        run = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=600)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
