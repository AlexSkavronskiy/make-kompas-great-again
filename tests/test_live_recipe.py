"""ЖИВАЯ проверка исполнителя рецептов A02: шесть образцов строятся и совпадают с формулой.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_recipe -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Каждый образец строится в СВОЁМ скрытом
документе, который закрывается без сохранения; число открытых документов до и после одинаково. Документы
пользователя не трогаются, на диск ничего не пишется. Ожидания считаются из формул в `name` образцов
(`docs/recipes/*.mkga.json`), а не переписываются из их `expect`.
"""

import math
import os
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
ROOT = Path(__file__).resolve().parent.parent
RECIPES_DIR = ROOT / "docs" / "recipes"

#: Образец -> (объём по формуле, габарит по формуле); параметры уже вычислены `evaluate`.
FORMULAS = {
    "01-bushing.mkga.json": (
        lambda p: math.pi / 4 * (p["D"] ** 2 - p["d"] ** 2) * p["L"],
        lambda p: (-p["D"] / 2, -p["D"] / 2, 0, p["D"] / 2, p["D"] / 2, p["L"]),
    ),
    "02-washer.mkga.json": (
        lambda p: math.pi / 4 * (p["D"] ** 2 - p["d"] ** 2) * p["s"],
        lambda p: (-p["D"] / 2, -p["D"] / 2, 0, p["D"] / 2, p["D"] / 2, p["s"]),
    ),
    "03-plate.mkga.json": (
        lambda p: p["W"] * p["H"] * p["T"] - 4 * math.pi * (p["d"] / 2) ** 2 * p["T"],
        lambda p: (-p["W"] / 2, -p["H"] / 2, 0, p["W"] / 2, p["H"] / 2, p["T"]),
    ),
    "04-hex-nut.mkga.json": (
        lambda p: (math.sqrt(3) / 2 * p["s"] ** 2 - math.pi * (p["d"] / 2) ** 2) * p["m"],
        lambda p: (-p["s"] / math.sqrt(3), -p["s"] / 2, 0, p["s"] / math.sqrt(3), p["s"] / 2, p["m"]),
    ),
    "05-stepped-shaft.mkga.json": (
        lambda p: math.pi / 4 * (p["d1"] ** 2 * p["l1"] + p["d2"] ** 2 * p["l2"] + p["d3"] ** 2 * p["l3"]),
        lambda p: (-p["d1"] / 2, 0, -p["d1"] / 2, p["d1"] / 2, p["l1"] + p["l2"] + p["l3"], p["d1"] / 2),
    ),
    "06-angle.mkga.json": (
        lambda p: (p["A"] * p["t"] + (p["B"] - p["t"]) * p["t"]) * p["L"],
        lambda p: (0, 0, 0, p["A"], p["B"], p["L"]),
    ),
}


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveRecipeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        cls.k = connect()

    def setUp(self):
        self.count = self.k.app7.Documents.Count

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)   # тест не оставил документов

    def _build(self, recipe):
        from mkga.core.recipe import build
        return build(recipe, self.k)

    def _formula(self, path, params):
        volume, bbox = FORMULAS[path.name]
        return float(volume(params)), tuple(float(v) for v in bbox(params))

    def test_six_examples_build_and_match_the_formula(self):
        from mkga.core.recipe import evaluate, parse_file

        files = sorted(RECIPES_DIR.glob("*.mkga.json"))
        self.assertEqual({path.name for path in files}, set(FORMULAS))
        for path in files:
            with self.subTest(recipe=path.name):
                recipe = evaluate(parse_file(path))
                expect = recipe["expect"]
                expected_volume, expected_bbox = self._formula(path, recipe["params"])
                volume_tol = float(expect.get("volume_tol", 1e-6))
                bbox_tol = float(expect.get("bbox_tol_mm", 1e-3))

                self.assertAlmostEqual(float(expect["volume_mm3"]), expected_volume,
                                       delta=abs(expected_volume) * volume_tol)
                with self._build(recipe) as result:
                    self.assertGreater(result.volume_mm3, 0)
                    error = abs(result.volume_mm3 - expected_volume) / expected_volume
                    self.assertLessEqual(error, volume_tol,
                                         f"{path.name}: объём {result.volume_mm3} вместо {expected_volume}")
                    self.assertIsNotNone(result.bbox_mm)
                    self.assertEqual(len(result.bbox_mm), 6)
                    differences = [abs(got - want) for got, want in zip(result.bbox_mm, expected_bbox)]
                    self.assertLessEqual(max(differences), bbox_tol,
                                         f"{path.name}: габарит {result.bbox_mm} вместо {expected_bbox}")
                    self.assertIsInstance(result.tree, list)
                    self.assertTrue(result.tree, f"{path.name}: пустое дерево построения")
                self.assertEqual(self.k.app7.Documents.Count, self.count)

    def test_rebuilding_gives_the_same_volume(self):
        from mkga.core.recipe import evaluate, parse_file

        for path in sorted(RECIPES_DIR.glob("*.mkga.json")):
            with self.subTest(recipe=path.name):
                recipe = evaluate(parse_file(path))
                with self._build(recipe) as first:
                    volume = first.volume_mm3
                self.assertEqual(self.k.app7.Documents.Count, self.count)
                with self._build(recipe) as second:
                    self.assertAlmostEqual(second.volume_mm3, volume, delta=abs(volume) * 1e-6)
                self.assertEqual(self.k.app7.Documents.Count, self.count)

    def test_failed_build_closes_the_document(self):
        from mkga.core.recipe import RecipeError, evaluate, parse_file

        path = sorted(RECIPES_DIR.glob("*.mkga.json"))[0]
        recipe = evaluate(parse_file(path))
        expected_volume, _ = self._formula(path, recipe["params"])
        recipe["expect"]["volume_mm3"] = expected_volume * 2.0
        recipe["expect"]["volume_tol"] = 1e-6
        with self.assertRaises(RecipeError):
            self._build(recipe)
        self.assertEqual(self.k.app7.Documents.Count, self.count)


if __name__ == "__main__":
    unittest.main()
