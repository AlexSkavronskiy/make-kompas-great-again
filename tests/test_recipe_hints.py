"""Подсказки «Как исправить: ...» в ошибках рецепта (A18, п. 3).

На фейковом КОМПАСе проверяются несовпадения `expect` (объём, габарит), ошибки разбора
(поля фигуры, размер шестигранника) и передача подсказки через MCP `recipe_preview` и
`recipe_validate` без переписывания текста.
"""

import json
import math
import tempfile
import unittest
from pathlib import Path

from mkga.core.fake import make_fake_kompas
from mkga.core.recipe import RecipeError, build, fix_hint, parse
from mkga.core.safe_io import BackupStore
from mkga.mcp.create_tools import TOOLS as CREATE_TOOLS
from mkga.mcp.read_tools import TOOLS as READ_TOOLS
from mkga.mcp.tools import ToolEnv, call_tool


def bushing_with_diameters_as_radii() -> dict:
    """Втулка: диаметры D и d ошибочно переданы в поле r, объём ровно в 4 раза больше."""
    return {
        "schema": 1,
        "name": "Втулка 20x6x20",
        "params": {"D": 20, "d": 6, "L": 20},
        "ops": [
            {"op": "sketch", "id": "outer", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": "D"}}]},
            {"op": "extrude", "sketch": "outer", "depth": "L"},
            {"op": "sketch", "id": "bore", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": "d"}}]},
            {"op": "cut_extrude", "sketch": "bore", "direction": "both"},
        ],
        "expect": {"volume_mm3": "pi*(D**2-d**2)*L/4", "volume_tol": 1e-6},
    }


def plate_without_hole_cut() -> dict:
    """Плита 40x20x5 с эскизом отверстия, но без выреза: объём больше расчётного."""
    return {
        "schema": 1,
        "name": "Плита с отверстием",
        "ops": [
            {"op": "sketch", "id": "plate", "plane": "XOY",
             "shapes": [{"rect": {"x": 0, "y": 0, "w": 40, "h": 20}}]},
            {"op": "extrude", "sketch": "plate", "depth": 5},
            {"op": "sketch", "id": "hole", "plane": "XOY",
             "shapes": [{"circle": {"x": 20, "y": 10, "r": 5}}]},
        ],
        "expect": {"volume_mm3": (40 * 20 - math.pi * 5 ** 2) * 5},
    }


def xoz_plate(expected_bbox: list[float]) -> dict:
    """Прямоугольник 10x20 на XOZ, выдавливание 5 мм по +Y."""
    return {
        "schema": 1,
        "ops": [
            {"op": "sketch", "id": "s", "plane": "XOZ",
             "shapes": [{"rect": {"x": 0, "y": 0, "w": 10, "h": 20}}]},
            {"op": "extrude", "sketch": "s", "depth": 5},
        ],
        "expect": {"bbox_mm": expected_bbox, "bbox_tol_mm": 0.001},
    }


class VolumeHintTests(unittest.TestCase):
    def test_diameter_instead_of_radius(self):
        with self.assertRaises(RecipeError) as ctx:
            build(bushing_with_diameters_as_radii(), make_fake_kompas())
        text = str(ctx.exception)
        self.assertIn("Как исправить:", text)
        self.assertIn("отношение фактического к ожидаемому 4", text)
        self.assertIn("диаметр", text)
        self.assertIn("радиус", text)
        self.assertIn("D/2", text)

    def test_double_volume_hints_both_sides_or_double_thickness(self):
        recipe = {
            "schema": 1,
            "ops": [
                {"op": "sketch", "id": "s", "plane": "XOY",
                 "shapes": [{"rect": {"x": 0, "y": 0, "w": 10, "h": 10}}]},
                {"op": "extrude", "sketch": "s", "depth": 5, "direction": "both"},
            ],
            "expect": {"volume_mm3": 500},
        }
        with self.assertRaises(RecipeError) as ctx:
            build(recipe, make_fake_kompas())
        text = str(ctx.exception)
        self.assertIn("в обе стороны", text)
        self.assertIn("двойная толщина", text)
        self.assertIn("direction", text)

    def test_missing_hole_cut_hints_cut(self):
        with self.assertRaises(RecipeError) as ctx:
            build(plate_without_hole_cut(), make_fake_kompas())
        text = str(ctx.exception)
        self.assertIn("Как исправить:", text)
        self.assertIn("не вырезано отверстие или паз", text)
        self.assertIn("cut_extrude", text)

    def test_smaller_volume_hints_extra_cut(self):
        recipe = {
            "schema": 1,
            "ops": [
                {"op": "sketch", "id": "s", "plane": "XOY",
                 "shapes": [{"rect": {"x": 0, "y": 0, "w": 10, "h": 10}}]},
                {"op": "extrude", "sketch": "s", "depth": 5},
            ],
            "expect": {"volume_mm3": 1200},
        }
        with self.assertRaises(RecipeError) as ctx:
            build(recipe, make_fake_kompas())
        self.assertIn("слишком глубокий вырез", str(ctx.exception))


class BboxHintTests(unittest.TestCase):
    def test_xoz_orientation_names_plane_axes(self):
        # Ожидание записано так, будто эскиз на XOY; на XOZ фактический габарит (0,0,-20)-(10,5,0).
        with self.assertRaises(RecipeError) as ctx:
            build(xoz_plate([0, 0, 0, 10, 20, 5]), make_fake_kompas())
        text = str(ctx.exception)
        self.assertIn("Как исправить:", text)
        self.assertIn("ориентация", text)
        self.assertIn("XOZ", text)
        self.assertIn("+X", text)
        self.assertIn("−Z", text)
        self.assertIn("+Y", text)

    def test_same_extents_shifted_hint(self):
        with self.assertRaises(RecipeError) as ctx:
            build(xoz_plate([10, 0, -20, 20, 5, 0]), make_fake_kompas())
        self.assertIn("сдвиг: размеры совпадают", str(ctx.exception))

    def test_different_extent_names_axis(self):
        with self.assertRaises(RecipeError) as ctx:
            build(xoz_plate([0, 0, 0, 10, 6, 20]), make_fake_kompas())
        text = str(ctx.exception)
        self.assertIn("размер отличается", text)
        self.assertIn("Y", text)
        self.assertIn("5 вместо 6", text)


class ParseHintTests(unittest.TestCase):
    def test_unknown_shape_field_lists_allowed_fields(self):
        recipe = {"schema": 1, "ops": [
            {"op": "sketch", "id": "s", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 5, "radius": 10}}]},
        ]}
        with self.assertRaises(RecipeError) as ctx:
            parse(json.dumps(recipe))
        text = str(ctx.exception)
        self.assertIn("неизвестные поля radius", text)
        self.assertIn("Как исправить:", text)
        self.assertIn("допустимые поля фигуры circle", text)
        self.assertIn("x, y, r", text)

    def test_polygon_size_hint_mentions_across_flats(self):
        for polygon in ({"sides": 6}, {"sides": 6, "circumradius": 5, "across_flats": 8}):
            with self.subTest(polygon=polygon):
                recipe = {"schema": 1, "ops": [
                    {"op": "sketch", "id": "s", "plane": "XOY", "shapes": [{"polygon": polygon}]},
                ]}
                with self.assertRaises(RecipeError) as ctx:
                    parse(json.dumps(recipe))
                text = str(ctx.exception)
                self.assertIn("Как исправить:", text)
                self.assertIn("под ключ", text)
                self.assertIn("across_flats", text)


class McpHintTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.env = ToolEnv(
            kompas=make_fake_kompas,
            confirm=lambda proposal: True,
            store=BackupStore(self.tmp / "backups", trash=lambda path: path.unlink()),
            work_dir=self.tmp / "work",
            output_dir=self.tmp / "out",
            log=lambda text: None,
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_recipe_preview_passes_hint_through(self):
        result = call_tool(self.env, CREATE_TOOLS, "recipe_preview",
                           {"recipe": plate_without_hole_cut()})
        self.assertTrue(result.is_error)
        text = result.text()
        self.assertIn("Как исправить:", text)
        self.assertIn("не вырезано отверстие или паз", text)
        self.assertEqual(text.count("Как исправить:"), 1)

    def test_recipe_validate_passes_parse_hint_through(self):
        recipe = {"schema": 1, "ops": [
            {"op": "sketch", "id": "s", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": 5, "r_mm": 10}}]},
        ]}
        result = call_tool(self.env, READ_TOOLS, "recipe_validate", {"recipe": recipe})
        self.assertTrue(result.is_error)
        self.assertIn("Как исправить:", result.text())
        self.assertIn("допустимые поля фигуры circle", result.text())
        self.assertIn("x, y, r", result.text())


class FixHintTests(unittest.TestCase):
    def test_hint_is_added_once(self):
        once = fix_hint("объём 4 мм³ отличается от ожидаемого 1 мм³", "volume",
                        actual=4.0, expected=1.0)
        self.assertIn("Как исправить:", once)
        self.assertEqual(fix_hint(once, "volume", actual=4.0, expected=1.0), once)


if __name__ == "__main__":
    unittest.main()