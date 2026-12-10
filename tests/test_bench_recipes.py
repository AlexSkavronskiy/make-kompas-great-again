"""Оценка точности ИИ по рецептам (A10): нормативные задания и прогон на фейковом КОМПАСе.

Проверяется то, что можно проверить без КОМПАСа: задания и формулы объёма, тексты запросов,
разбор ответов моделей, сверка объёма/габарита и сводная таблица. Живой прогон (`--fake-kompas` не
задан) остаётся за человеком с КОМПАСом: тест его не заменяет.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mkga.core.fake import make_fake_kompas  # noqa: E402

TOOL_PATH = ROOT / "tools" / "bench_recipes.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("bench_recipes", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: Независимо записанные ожидания из таблицы задания A10: текст, объём, отсортированные габариты.
EXPECTED = {
    1: ("Втулка: наружный Ø20, отверстие Ø6 сквозное, длина 20",
        math.pi * (10 ** 2 - 3 ** 2) * 20, [20, 20, 20]),
    2: ("Шайба: наружный Ø16, отверстие Ø8,4, толщина 1,6",
        math.pi * (8 ** 2 - 4.2 ** 2) * 1.6, [1.6, 16, 16]),
    3: ("Пластина 60×40×5 с четырьмя сквозными отверстиями Ø5, центры в 6 мм от краёв",
        60 * 40 * 5 - 4 * math.pi * 2.5 ** 2 * 5, [5, 40, 60]),
    4: ("Шестигранная гайка: размер «под ключ» 13, высота 6,5, отверстие Ø8 сквозное",
        (math.sqrt(3) / 2 * 13 ** 2 - math.pi * 4 ** 2) * 6.5, [6.5, 13, 26 / math.sqrt(3)]),
    5: ("Ступенчатый вал вращением: Ø20 длиной 30, Ø14 длиной 20, Ø10 длиной 15 (соосно, подряд)",
        math.pi * (10 ** 2 * 30 + 7 ** 2 * 20 + 5 ** 2 * 15), [20, 20, 65]),
    6: ("Уголок: профиль L 30×30, толщина полки 3, длина 50",
        (30 * 3 + 27 * 3) * 50, [30, 30, 50]),
    7: ("Фланец: Ø60, толщина 8, центральное отверстие Ø20, шесть отверстий Ø6 на окружности Ø45 равномерно",
        math.pi * (30 ** 2 - 10 ** 2) * 8 - 6 * math.pi * 3 ** 2 * 8, [8, 60, 60]),
    8: ("Колпачок вращением: наружный Ø30, высота 20, стенка 2, дно 3",
        math.pi * 15 ** 2 * 20 - math.pi * 13 ** 2 * 17, [20, 30, 30]),
    9: ("Пластина 50×20×4 с прямоугольным сквозным пазом 30×6 по центру",
        50 * 20 * 4 - 30 * 6 * 4, [4, 20, 50]),
    10: ("Усечённый конус вращением: радиусы 10 и 5, высота 20, осевое отверстие Ø4 сквозное",
         math.pi / 3 * 20 * (10 ** 2 + 10 * 5 + 5 ** 2) - math.pi * 2 ** 2 * 20, [20, 20, 20]),
    11: ("Фланец: Ø60, толщина 8, четыре отверстия Ø6 на окружности Ø45 равномерно, фаска 1×1 мм на верхней наружной кромке",
         math.pi * 30 ** 2 * 8 - 4 * math.pi * 3 ** 2 * 8 - math.pi * (30 - 1 / 3), [8, 60, 60]),
    12: ("Пластина 60×40×10, четыре вертикальных ребра скруглены радиусом 5 мм",
         60 * 40 * 10 - 4 * (1 - math.pi / 4) * 5 ** 2 * 10, [10, 40, 60]),
}


def bushing_recipe() -> dict:
    """Правильный рецепт задания 1 (втулка 20x6x20), написанный в тесте руками."""
    return {
        "schema": 1,
        "name": "Втулка 20x6x20",
        "ops": [
            {"op": "sketch", "id": "outer", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 10}}]},
            {"op": "extrude", "sketch": "outer", "depth": 20},
            {"op": "sketch", "id": "bore", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 3}}]},
            {"op": "cut_extrude", "sketch": "bore", "direction": "both"},
        ],
    }


def washer_recipe() -> dict:
    """Правильный рецепт задания 2 (шайба 16x8,4x1,6), написанный в тесте руками."""
    return {
        "schema": 1,
        "name": "Шайба 16x8,4x1,6",
        "ops": [
            {"op": "sketch", "id": "outer", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 8}}]},
            {"op": "extrude", "sketch": "outer", "depth": 1.6},
            {"op": "sketch", "id": "bore", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 4.2}}]},
            {"op": "cut_extrude", "sketch": "bore", "direction": "both"},
        ],
    }


class TasksTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()
        self.tasks = self.tool.load_tasks()

    def test_tasks_and_formulas_match_the_normative_table(self):
        self.assertEqual(len(self.tasks), 12)
        for task in self.tasks:
            number = task["id"]
            with self.subTest(task=number):
                prompt, volume, extents = EXPECTED[number]
                self.assertEqual(task["prompt"], prompt)
                self.assertAlmostEqual(self.tool.expected_volume(task), volume, places=9)
                self.assertIsNone(task["bbox_mm"])          # ориентацию выбирает модель
                self.assertEqual(len(task["extents_mm"]), 3)
                self.assertEqual(task["extents_mm"], sorted(task["extents_mm"]))
                for got, want in zip(task["extents_mm"], extents):
                    self.assertAlmostEqual(got, want, places=5)

    def test_formula_namespace_is_limited(self):
        self.assertAlmostEqual(self.tool.evaluate_formula("pi*2**2"), 4 * math.pi)
        with self.assertRaises(ValueError):
            self.tool.evaluate_formula("__import__('os')")

    def test_every_prompt_has_the_format_section_task_text_and_json_only_request(self):
        section = self.tool.recipe_format_section()
        self.assertTrue(section.startswith("### 4.1."))
        self.assertIn("```json", section)
        self.assertIn("`expect`", section)
        example = self.tool.example_recipe_text()
        for task in self.tasks:
            with self.subTest(task=task["id"]):
                prompt = self.tool.format_prompt(task, section, example)
                self.assertIn(task["prompt"], prompt)
                self.assertIn(section, prompt)
                self.assertIn(example, prompt)
                self.assertIn("ТОЛЬКО JSON", prompt)

    def test_commands_prompts_and_prompt_print_ready_text(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.tool.main(["prompts"]), 0)
        text = out.getvalue()
        for task in self.tasks:
            self.assertIn(task["prompt"], text)

        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.tool.main(["prompt", "7"]), 0)
        self.assertIn(self.tasks[6]["prompt"], out.getvalue())
        self.assertNotIn(self.tasks[0]["prompt"], out.getvalue())


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path

    def write_recipe(self, name: str, recipe: dict) -> Path:
        return self.write(name, json.dumps(recipe, ensure_ascii=False))

    def test_correct_recipes_for_tasks_one_and_two_are_ok_and_documents_are_closed(self):
        self.write_recipe("01-model-a.mkga.json", bushing_recipe())
        self.write_recipe("02-model-a.mkga.json", washer_recipe())
        kompas = make_fake_kompas()
        report = self.tool.score(self.folder, kompas=kompas, fake_kompas=True)

        self.assertEqual([row["task"] for row in report["results"]], [1, 2])
        self.assertEqual({row["status"] for row in report["results"]}, {"ok"})
        self.assertEqual({row["model"] for row in report["results"]}, {"model-a"})
        for row in report["results"]:
            self.assertLess(row["volume_rel_error"], self.tool.VOLUME_TOL)
            self.assertTrue(row["extents_ok"])
        self.assertEqual(kompas.app7.Documents.Count, 0)     # ни одного открытого документа
        self.assertEqual(kompas._created, [])
        self.assertEqual(report["note"], self.tool.FAKE_NOTE)
        self.assertTrue(report["fake_kompas"])

    def test_missing_hole_is_a_volume_mismatch_not_a_build_error(self):
        wrong = bushing_recipe()
        wrong["ops"] = wrong["ops"][:2]                     # только наружный цилиндр, без отверстия
        self.write_recipe("01-model-a.mkga.json", wrong)
        kompas = make_fake_kompas()
        report = self.tool.score(self.folder, kompas=kompas, fake_kompas=True)

        row = report["results"][0]
        self.assertEqual(row["status"], "volume_mismatch")
        self.assertGreater(row["volume_rel_error"], self.tool.VOLUME_TOL)
        self.assertIsNotNone(row["volume_mm3"])
        self.assertEqual(kompas.app7.Documents.Count, 0)

    def test_invalid_json_is_a_recipe_error(self):
        self.write("01-model-a.mkga.json", "{ это не JSON")
        kompas = make_fake_kompas()
        report = self.tool.score(self.folder, kompas=kompas, fake_kompas=True)

        row = report["results"][0]
        self.assertEqual(row["status"], "recipe_error")
        self.assertTrue(row["error"])
        self.assertEqual(kompas.app7.Documents.Count, 0)

    def test_fenced_json_is_accepted(self):
        text = "```json\n" + json.dumps(bushing_recipe(), ensure_ascii=False) + "\n```\n"
        self.write("01-model-a.mkga.json", text)
        kompas = make_fake_kompas()
        report = self.tool.score(self.folder, kompas=kompas, fake_kompas=True)
        self.assertEqual(report["results"][0]["status"], "ok")

    def test_score_command_writes_only_the_optional_report(self):
        self.write_recipe("01-model-a.mkga.json", bushing_recipe())
        out = self.folder / "run.json"
        before = sorted(path.name for path in self.folder.iterdir())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(self.tool.main(
                ["score", str(self.folder), "--fake-kompas", "--json", str(out)]), 0)
        self.assertTrue(out.is_file())
        after = sorted(path.name for path in self.folder.iterdir())
        self.assertEqual([name for name in after if name != out.name], before)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["note"], self.tool.FAKE_NOTE)
        self.assertEqual(report["results"][0]["status"], "ok")

    def test_invalid_file_name_is_skipped(self):
        self.write_recipe("model-a.mkga.json", bushing_recipe())
        kompas = make_fake_kompas()
        with redirect_stderr(io.StringIO()):
            report = self.tool.score(self.folder, kompas=kompas, fake_kompas=True)
        self.assertEqual(report["results"], [])
        self.assertEqual(kompas.app7.Documents.Count, 0)


class TableTests(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()

    @staticmethod
    def row(model: str, task: int, status: str) -> dict:
        return {"model": model, "task": task, "status": status}

    def report(self, *rows: dict, fake: bool = True) -> dict:
        return {"schema": 1, "fake_kompas": fake,
                "note": self.tool.FAKE_NOTE if fake else "", "results": list(rows)}

    def test_table_shows_models_tasks_and_mean_success_share(self):
        first = self.report(self.row("alpha", 1, "ok"), self.row("alpha", 2, "ok"))
        second = self.report(self.row("alpha", 1, "ok"), self.row("alpha", 2, "volume_mismatch"))
        beta = self.report(self.row("beta", 1, "ok"))
        table = self.tool.render_table([first, second, beta])

        self.assertIn(self.tool.FAKE_NOTE, table)
        self.assertIn("| Модель | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | Успешных |", table)
        self.assertIn("| alpha |", table)
        self.assertIn("| beta |", table)
        self.assertIn("| ок 1/2 ", table)          # задание 2 у alpha: 1 удача из 2 прогонов
        self.assertIn("| 75.0% |", table)          # среднее по прогонам alpha: (100 + 50) / 2
        self.assertIn("| 100.0% |", table)         # beta: один прогон, всё удачно
        self.assertIn("| — ", table)               # задание 10 никто не решал

    def test_table_command_reads_reports(self):
        report = self.report(self.row("alpha", 1, "ok"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.json"
            path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(self.tool.main(["table", str(path)]), 0)
        self.assertIn("| alpha |", out.getvalue())
        self.assertIn(self.tool.FAKE_NOTE, out.getvalue())

    def test_live_report_is_not_marked_as_fake(self):
        table = self.tool.render_table([self.report(self.row("alpha", 1, "ok"), fake=False)])
        self.assertNotIn(self.tool.FAKE_NOTE, table)


if __name__ == "__main__":
    unittest.main()
