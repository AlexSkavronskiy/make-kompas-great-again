"""Рецепт детали (A02): формат, выражения, `to_text` и сборка на фейковом КОМПАСе.

Живая геометрия проверяется в `tests/test_live_recipe.py` (`MKGA_LIVE_KOMPAS=1`). Вычислитель
выражений подробно проверяется в `tests/test_recipe_expr.py`; здесь только связка «рецепт -> build».
"""

import json
import math
import tempfile
import unittest
from pathlib import Path

from mkga.core.fake import FakeDocument, make_fake_kompas
from mkga.core.recipe import (
    MAX_OPS, MAX_PARAMS, MAX_SHAPES, RecipeError, build, evaluate, fix_hint, parse, parse_file, to_text,
)

ROOT = Path(__file__).resolve().parent.parent
RECIPES_DIR = ROOT / "docs" / "recipes"
SCHEMA_PATH = ROOT / "docs" / "recipe.schema.json"
DENSITY = 7.85  # плотность стали в образцах рецептов (г/см3)


# --- образцы рецепта ------------------------------------------------------------------------------

def sample_recipe():
    """Втулка 20x6x20: выдавливание и сквозное отверстие, все числа через выражения."""
    return {
        "schema": 1,
        "name": "Втулка 20x6x20",
        "params": {"D": 20, "d": 6, "L": 20},
        "ops": [
            {"op": "sketch", "id": "outer", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": "D/2"}}]},
            {"op": "extrude", "sketch": "outer", "depth": "L"},
            {"op": "sketch", "id": "bore", "plane": "XOY",
             "shapes": [{"circle": {"x": 0, "y": 0, "r": "d/2"}}]},
            {"op": "cut_extrude", "sketch": "bore", "direction": "both"},
        ],
        "props": {
            "title": "Втулка 20x6x20",
            "marking": "СБ-01",
            "material": {"name": "Сталь 45", "density_g_cm3": DENSITY},
            "spec_section": 30,
            "color": [180, 180, 190],
        },
        "expect": {"volume_mm3": math.pi * (10 ** 2 - 3 ** 2) * 20, "volume_tol": 1e-6},
    }


def revolved_recipe():
    """Цилиндр вращением профиля и условная резьба (объём резьба не меняет)."""
    return {
        "schema": 1,
        "name": "Цилиндр R4x30 с резьбой",
        "params": {"r": 4, "L": 30},
        "ops": [
            {"op": "sketch", "id": "profile", "plane": "XOY",
             "shapes": [{"polyline": {"points": [[0, 0], ["r", 0], ["r", "L"], [0, "L"]], "closed": True}}]},
            {"op": "revolve", "sketch": "profile", "axis": "OY"},
            {"op": "thread", "radius": "r"},
        ],
        "props": {
            "object_type": "Стандартное изделие",
            "material": {"name": "Сталь 45", "density_g_cm3": DENSITY},
        },
    }


def recipe_text(recipe):
    return json.dumps(recipe, ensure_ascii=False)


def rounded_plate_recipe():
    """Пластина 60x40x10: скругление 4 вертикальных рёбер и фаска верхних рёбер (собирается на фейке)."""
    return {
        "schema": 1,
        "name": "Пластина со скруглениями и фаской",
        "params": {"W": 60, "H": 40, "T": 10, "r": 5, "d": 1},
        "ops": [
            {"op": "sketch", "id": "plate", "plane": "XOY",
             "shapes": [{"rect": {"x": "-W/2", "y": "-H/2", "w": "W", "h": "H"}}]},
            {"op": "extrude", "sketch": "plate", "depth": "T"},
            {"op": "fillet", "edges": {"parallel": "z"}, "radius": "r"},
            {"op": "chamfer", "edges": {"max": "z"}, "distance": "d"},
        ],
        # фаска четырёх верхних рёбер одной операцией: снято d²/2·(2W+2H) − 4·d³/3 (углы один раз).
        "expect": {"volume_mm3": "W*H*T - 4*(1-pi/4)*r**2*T - d**2*(W+H) + 4*d**3/3",
                   "volume_tol": 2e-4},
    }


def sketch_recipe(shape):
    return {"schema": 1, "ops": [{"op": "sketch", "id": "s1", "plane": "XOY", "shapes": [shape]}]}


# --- разбор и проверка схемы ----------------------------------------------------------------------

class ParseTests(unittest.TestCase):
    def test_parse_keeps_expressions(self):
        recipe = parse(recipe_text(sample_recipe()))
        self.assertEqual(recipe["schema"], 1)
        self.assertEqual(recipe["ops"][1]["depth"], "L")        # parse не вычисляет выражения
        self.assertEqual(recipe["params"]["D"], 20)

    def test_root_and_schema_negative_cases(self):
        bad = sample_recipe()
        bad["schema"] = 2
        for text in (
            recipe_text(bad),
            recipe_text({"ops": sample_recipe()["ops"]}),
            recipe_text({"schema": 1}),
            recipe_text({"schema": 1, "ops": []}),
            recipe_text([1, 2]),
            "не JSON",
            None,
        ):
            with self.subTest(text=text), self.assertRaises(RecipeError):
                parse(text)

    def test_unknown_keys_and_kinds_are_rejected(self):
        cases = [
            lambda r: r.update({"extra": 1}),
            lambda r: r["ops"][1].update({"bogus": 1}),
            lambda r: r["ops"][1].update({"op": "chamfer"}),
            lambda r: r["ops"][0]["shapes"][0]["circle"].update({"bogus": 1}),
            lambda r: r["ops"][0].update({"shapes": [{"square": {"x": 0, "y": 0, "w": 2}}]}),
            lambda r: r["ops"][0]["shapes"][0].update({"line": {"x1": 0, "y1": 0, "x2": 1, "y2": 1}}),
            lambda r: r["props"].update({"bogus": 1}),
            lambda r: r["expect"].update({"bogus": 1}),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                recipe = sample_recipe()
                mutate(recipe)
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

    def test_sketch_ids_and_references(self):
        bad = sample_recipe()
        bad["ops"][2]["id"] = "outer"                            # повтор id
        with self.assertRaises(RecipeError):
            parse(recipe_text(bad))

        bad = sample_recipe()
        bad["ops"][1]["sketch"] = "later"                        # ссылка вперёд
        bad["ops"].insert(2, {"op": "sketch", "id": "later", "plane": "XOY",
                              "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]})
        with self.assertRaises(RecipeError):
            parse(recipe_text(bad))

        bad = sample_recipe()
        bad["ops"][1]["sketch"] = "missing"
        with self.assertRaises(RecipeError):
            parse(recipe_text(bad))

    def test_operation_values_are_checked(self):
        def use_thread(recipe):
            recipe["ops"][3] = {"op": "thread", "radius": 0}

        cases = [
            lambda r: r["ops"][0].update({"plane": "ABC"}),
            lambda r: r["ops"][1].update({"direction": "sideways"}),
            lambda r: r["ops"][1].update({"depth": 0}),
            lambda r: r["ops"][1].update({"depth": -5}),
            use_thread,
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                recipe = sample_recipe()
                mutate(recipe)
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

    def test_cut_and_thread_need_a_body_before_them(self):
        base = {
            "schema": 1,
            "ops": [
                {"op": "sketch", "id": "s1", "plane": "XOY",
                 "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]},
            ],
        }
        for op in (
            {"op": "cut_extrude", "sketch": "s1"},
            {"op": "thread", "radius": 1},
            {"op": "revolve", "sketch": "s1", "cut": True},
        ):
            with self.subTest(op=op["op"]):
                recipe = json.loads(json.dumps(base))
                recipe["ops"].append(op)
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

    def test_all_shape_kinds_are_accepted(self):
        for shape in (
            {"circle": {"x": 0, "y": 0, "r": 1}},
            {"line": {"x1": 0, "y1": 0, "x2": 1, "y2": 1}},
            {"arc": {"cx": 0, "cy": 0, "r": 1, "start_deg": 0, "end_deg": 90}},
            {"polyline": {"points": [[0, 0], [1, 1]], "closed": False}},
            {"polyline": {"points": [[0, 0], [1, 0], [1, 1]], "closed": True}},
            {"rect": {"x": 0, "y": 0, "w": 2, "h": 3}},
            {"polygon": {"sides": 6, "across_flats": 10}},
            {"polygon": {"sides": 6, "circumradius": 5, "cx": 1, "cy": 2, "angle_deg": 30}},
        ):
            with self.subTest(shape=shape):
                parse(recipe_text(sketch_recipe(shape)))

    def test_bad_shapes_are_rejected(self):
        for shape in (
            {},
            {"circle": {"x": 0, "y": 0, "r": 0}},
            {"line": {"x1": 1, "y1": 1, "x2": 1, "y2": 1}},
            {"arc": {"cx": 0, "cy": 0, "r": 1, "start_deg": 0, "end_deg": 0}},
            {"polyline": {"points": [[0, 0]], "closed": True}},
            {"polyline": {"points": [[0, 0], [1, 1]], "closed": "yes"}},
            {"rect": {"x": 0, "y": 0, "w": 0, "h": 1}},
            {"polygon": {"sides": 2, "across_flats": 10}},
            {"polygon": {"sides": 6}},
            {"polygon": {"sides": 6, "across_flats": 10, "circumradius": 5}},
            {"polygon": {"sides": 6, "across_flats": 10, "bogus": 1}},
        ):
            with self.subTest(shape=shape), self.assertRaises(RecipeError):
                parse(recipe_text(sketch_recipe(shape)))

    def test_props_and_expect_are_checked(self):
        cases = [
            lambda r: r["props"].update({"spec_section": 20}),
            lambda r: r["props"].update({"color": [0, 0, 256]}),
            lambda r: r["props"].update({"material": {"name": "Сталь 45"}}),
            lambda r: r["expect"].update({"volume_tol": 2}),
            lambda r: r["expect"].update({"bbox_mm": [0, 0, 0]}),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                recipe = sample_recipe()
                mutate(recipe)
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

        recipe = sample_recipe()
        recipe["expect"]["bbox_mm"] = [10, 0, 0, -10, 1, 1]      # начало больше конца
        with self.assertRaises(RecipeError):
            evaluate(parse(recipe_text(recipe)))

    def test_integer_fields_accept_integer_expressions(self):
        recipe = {
            "schema": 1,
            "params": {"N": 6, "section": 20, "component": 90},
            "ops": [
                {"op": "sketch", "id": "s1", "plane": "XOY",
                 "shapes": [{"polygon": {"sides": "N", "across_flats": 10}}]},
                {"op": "extrude", "sketch": "s1", "depth": 5},
                {"op": "thread", "radius": 3, "face_index": "N/3"},
            ],
            "props": {"spec_section": "section+10", "color": ["component*2", "component+90", 255]},
        }
        evaluated = evaluate(parse(recipe_text(recipe)))

        sides = evaluated["ops"][0]["shapes"][0]["polygon"]["sides"]
        self.assertEqual(sides, 6)
        self.assertIsInstance(sides, int)
        self.assertEqual(evaluated["ops"][2]["face_index"], 2)
        self.assertEqual(evaluated["props"]["spec_section"], 30)
        self.assertEqual(evaluated["props"]["color"], [180, 180, 255])

    def test_integer_literal_must_be_integer_as_in_schema(self):
        # JSON Schema type: integer (литерал), поэтому дробный литерал отвергается и парсером.
        for value in (6.5, 6.0000000001):
            with self.subTest(value=value), self.assertRaises(RecipeError):
                parse(recipe_text(sketch_recipe({"polygon": {"sides": value, "across_flats": 10}})))
        recipe = parse(recipe_text(sketch_recipe({"polygon": {"sides": 6.0, "across_flats": 10}})))
        self.assertEqual(evaluate(recipe)["ops"][0]["shapes"][0]["polygon"]["sides"], 6)

    def test_integer_expression_must_evaluate_to_integer(self):
        base = {
            "schema": 1,
            "ops": [
                {"op": "sketch", "id": "s1", "plane": "XOY",
                 "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]},
                {"op": "extrude", "sketch": "s1", "depth": 1},
            ],
        }
        cases = [
            ("sides", {**base, "ops": [{"op": "sketch", "id": "s1", "plane": "XOY",
                                        "shapes": [{"polygon": {"sides": "13/2", "across_flats": 10}}]}]}),
            ("face_index", {**base, "ops": base["ops"] + [{"op": "thread", "radius": 1,
                                                           "face_index": "1/2"}]}),
            ("spec_section", {**base, "props": {"spec_section": "25.5"}}),
            ("color", {**base, "props": {"color": ["127.5", 0, 0]}}),
        ]
        for field, recipe in cases:
            with self.subTest(field=field):
                with self.assertRaises(RecipeError) as cm:
                    evaluate(parse(recipe_text(recipe)))
                self.assertIn(field, str(cm.exception))
                self.assertIn("целое", str(cm.exception))

    def test_integer_expression_tolerates_float_noise(self):
        for expression in ("sqrt(36)", "0.1*60", "round(5.5)"):
            with self.subTest(expression=expression):
                recipe = parse(recipe_text(sketch_recipe(
                    {"polygon": {"sides": expression, "across_flats": 10}})))
                self.assertEqual(evaluate(recipe)["ops"][0]["shapes"][0]["polygon"]["sides"], 6)

    def test_schema_integer_fields_allow_literal_or_expression(self):
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        for name in ("sides", "face_index", "spec_section", "color_component"):
            with self.subTest(name=name):
                branches = schema["$defs"][name]["anyOf"]
                self.assertTrue(any(branch.get("type") == "integer" for branch in branches))
                self.assertIn({"$ref": "#/$defs/expression"}, branches)
                self.assertIn("цел", schema["$defs"][name]["description"])
        self.assertIn("целым", schema["description"])

    def test_numeric_and_count_limits(self):
        ops = [{"op": "sketch", "id": f"s{i}", "plane": "XOY",
                "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]} for i in range(MAX_OPS)]
        parse(recipe_text({"schema": 1, "ops": ops}))
        ops.append({"op": "sketch", "id": "extra", "plane": "XOY",
                    "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]})
        with self.assertRaises(RecipeError):
            parse(recipe_text({"schema": 1, "ops": ops}))

        params = {f"p{i}": i for i in range(MAX_PARAMS)}
        sketch = [{"op": "sketch", "id": "s1", "plane": "XOY",
                   "shapes": [{"circle": {"x": 0, "y": 0, "r": 1}}]}]
        parse(recipe_text({"schema": 1, "params": params, "ops": sketch}))
        params[f"p{MAX_PARAMS}"] = 1
        with self.assertRaises(RecipeError):
            parse(recipe_text({"schema": 1, "params": params, "ops": sketch}))

        shapes = [{"circle": {"x": 0, "y": 0, "r": 1}}] * MAX_SHAPES
        parse(recipe_text({"schema": 1, "ops": [{"op": "sketch", "id": "s1", "plane": "XOY",
                                                 "shapes": shapes}]}))
        shapes.append({"circle": {"x": 0, "y": 0, "r": 1}})
        with self.assertRaises(RecipeError):
            parse(recipe_text({"schema": 1, "ops": [{"op": "sketch", "id": "s1", "plane": "XOY",
                                                     "shapes": shapes}]}))

        recipe = sample_recipe()
        recipe["params"]["BIG"] = 10001
        with self.assertRaises(RecipeError):
            parse(recipe_text(recipe))
        recipe = sample_recipe()
        recipe["params"]["BIG"] = "10000 + 1"                    # предел проверяется после вычисления
        with self.assertRaises(RecipeError):
            evaluate(parse(recipe_text(recipe)))
        recipe = sample_recipe()
        recipe["ops"][1]["depth"] = "1" * 201                    # выражение длиннее 200 символов
        with self.assertRaises(RecipeError):
            parse(recipe_text(recipe))

    def test_duplicate_json_keys_nan_and_files(self):
        text = recipe_text(sample_recipe())
        with self.assertRaises(RecipeError):
            parse(text[:-1] + ', "schema": 1}')
        with self.assertRaises(RecipeError):
            parse(text.replace('"D": 20', '"D": NaN'))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "деталь.mkga.json"
            path.write_text(text, encoding="utf-8")
            self.assertEqual(parse_file(path)["name"], "Втулка 20x6x20")
            with self.assertRaises(RecipeError):
                parse_file(Path(tmp) / "нет-такого.json")


# --- вычисление и стабильная запись ----------------------------------------------------------------

class EvaluateAndTextTests(unittest.TestCase):
    def test_evaluate_replaces_expressions_and_fills_defaults(self):
        recipe = parse(recipe_text(sample_recipe()))
        evaluated = evaluate(recipe)
        self.assertEqual(evaluated["ops"][1]["depth"], 20.0)
        self.assertEqual(evaluated["ops"][0]["shapes"][0]["circle"]["r"], 10.0)
        self.assertEqual(evaluated["params"], {"D": 20.0, "d": 6.0, "L": 20.0})
        self.assertEqual(evaluated["ops"][1]["direction"], "normal")
        self.assertEqual(recipe["ops"][1]["depth"], "L")         # исходный рецепт не изменён

    def test_parameters_may_reference_each_other_and_cycles_are_errors(self):
        recipe = {
            "schema": 1,
            "params": {"D": 20, "R": "D/2", "L": "R*4"},
            "ops": [{"op": "sketch", "id": "s1", "plane": "XOY",
                     "shapes": [{"circle": {"x": 0, "y": 0, "r": "R"}}]},
                    {"op": "extrude", "sketch": "s1", "depth": "L"}],
        }
        evaluated = evaluate(parse(recipe_text(recipe)))
        self.assertEqual(evaluated["params"]["R"], 10.0)
        self.assertEqual(evaluated["ops"][1]["depth"], 40.0)

        recipe["params"] = {"A": "B", "B": "A"}
        with self.assertRaises(RecipeError):
            evaluate(parse(recipe_text(recipe)))

    def test_to_text_is_stable_and_canonical(self):
        recipe = sample_recipe()
        other = {key: recipe[key] for key in ("expect", "props", "ops", "params", "schema", "name")}
        other["params"] = {key: recipe["params"][key] for key in ("L", "D", "d")}
        first = to_text(parse(recipe_text(recipe)))
        second = to_text(parse(recipe_text(other)))
        self.assertEqual(first, second)                          # порядок ключей JSON не важен
        self.assertEqual(first, to_text(parse(first)))            # разбор записанного даёт тот же текст

        self.assertEqual(first.splitlines()[0], "{")
        self.assertTrue(first.splitlines()[1].startswith('  "schema"'))
        self.assertIn('"name": "Втулка 20x6x20"', first)         # UTF-8 без \u-
        self.assertTrue(first.endswith("\n"))                     # отступ 2 и перевод строки
        self.assertLess(first.index('"params"'), first.index('"ops"'))
        self.assertLess(first.index('"ops"'), first.index('"props"'))

        evaluated = evaluate(parse(recipe_text(recipe)))
        self.assertEqual(json.loads(to_text(evaluated))["ops"][1]["depth"], 20)
        self.assertEqual(to_text(evaluated), to_text(evaluate(parse(to_text(evaluated)))))

        recipe["bogus"] = 1
        with self.assertRaises(RecipeError):
            to_text(recipe)


# --- сборка на фейковом КОМПАСе --------------------------------------------------------------------

def fake_for_build(volume_mm3=None, *, bbox=None, update_result=True):
    """Фейковый КОМПАС с заданными объёмом, габаритом и результатом пересчёта.

    Используются готовые настройки `FakePart7` (`fake_volume_mm3`, `fake_bbox_mm`, `update_result`),
    а не подмена внутренних COM-интерфейсов фейка.
    """
    k = make_fake_kompas()
    documents = []
    create = k.new_document

    def new_document(doc_type, visible=True):
        doc = create(doc_type, visible)
        top = doc.TopPart
        top.update_result = update_result
        if volume_mm3 is not None:
            top.fake_volume_mm3 = float(volume_mm3)
        if bbox is not None:
            top.fake_bbox_mm = tuple(float(v) for v in bbox)
        documents.append(doc)
        return doc

    k.new_document = new_document
    return k, documents


class NoTopPartDocument(FakeDocument):
    @property
    def TopPart(self):
        raise RuntimeError("TopPart недоступна: деталь не создалась")


def fake_without_top_part():
    k = make_fake_kompas()
    documents = []
    create = k.new_document

    def new_document(doc_type, visible=True):
        doc = create(doc_type, visible)
        doc.__class__ = NoTopPartDocument
        documents.append(doc)
        return doc

    k.new_document = new_document
    return k, documents


class BuildOnFakeTests(unittest.TestCase):
    def test_build_measures_and_closes_without_saving(self):
        recipe = sample_recipe()
        bbox = (-10.0, -10.0, 0.0, 10.0, 10.0, 20.0)
        recipe["expect"]["bbox_mm"] = list(bbox)
        volume = recipe["expect"]["volume_mm3"]
        k, documents = fake_for_build(volume, bbox=bbox)
        with build(parse(recipe_text(recipe)), k) as result:
            self.assertAlmostEqual(result.volume_mm3, volume, places=6)
            self.assertEqual(tuple(result.bbox_mm), bbox)
            self.assertIsInstance(result.tree, list)
            self.assertTrue(result.tree)
            self.assertEqual(documents[0].saved_to, [])          # build ничего не пишет на диск
        self.assertEqual(k.app7.Documents.Count, 0)
        self.assertEqual(documents[0].closed_with, 0)             # закрыт без сохранения

    def test_revolve_and_thread_build(self):
        recipe = revolved_recipe()
        volume = math.pi * 4 ** 2 * 30
        k, documents = fake_for_build(volume)
        with build(parse(recipe_text(recipe)), k) as result:
            self.assertAlmostEqual(result.volume_mm3, volume, places=6)
        self.assertEqual(k.app7.Documents.Count, 0)
        self.assertEqual(documents[0].saved_to, [])

    def test_all_sketch_shapes_build(self):
        recipe = {
            "schema": 1,
            "name": "Все фигуры",
            "ops": [
                {"op": "sketch", "id": "s1", "plane": "XOZ", "shapes": [
                    {"circle": {"x": 0, "y": 0, "r": 5}},
                    {"line": {"x1": 0, "y1": 0, "x2": 5, "y2": 0}},
                    {"arc": {"cx": 0, "cy": 0, "r": 5, "start_deg": 0, "end_deg": 90}},
                    {"polyline": {"points": [[10, 0], [20, 0]], "closed": False}},
                    {"rect": {"x": 20, "y": 20, "w": 5, "h": 5}},
                    {"polygon": {"sides": 6, "circumradius": 10}},
                ]},
                {"op": "extrude", "sketch": "s1", "depth": 5},
            ],
        }
        k, documents = fake_for_build(100.0)
        with build(parse(recipe_text(recipe)), k) as result:
            self.assertAlmostEqual(result.volume_mm3, 100.0)
        self.assertEqual(k.app7.Documents.Count, 0)
        self.assertEqual(documents[0].saved_to, [])

    def test_error_names_the_operation_and_closes_the_document(self):
        k, documents = fake_for_build(update_result=False)
        with self.assertRaises(RecipeError) as cm:
            build(parse(recipe_text(sample_recipe())), k)
        message = str(cm.exception)
        self.assertIn("операция 2", message)
        self.assertIn("extrude", message)
        self.assertEqual(k.app7.Documents.Count, 0)
        self.assertEqual(documents[0].closed_with, 0)
        self.assertEqual(documents[0].saved_to, [])

    def test_expect_mismatch_closes_the_document(self):
        volume = math.pi * (10 ** 2 - 3 ** 2) * 20
        cases = [
            ("объём", lambda r: r["expect"].update({"volume_mm3": volume * 1.01})),
            ("габарит", lambda r: r["expect"].update({"bbox_mm": [0, 0, 0, 1, 1, 1]})),
        ]
        for word, mutate in cases:
            with self.subTest(expect=word):
                recipe = sample_recipe()
                mutate(recipe)
                k, documents = fake_for_build(volume, bbox=(-10, -10, 0, 10, 10, 20))
                with self.assertRaises(RecipeError) as cm:
                    build(parse(recipe_text(recipe)), k)
                self.assertIn(word, str(cm.exception))
                self.assertEqual(k.app7.Documents.Count, 0)
                self.assertEqual(documents[0].closed_with, 0)

    def test_invalid_recipe_is_rejected_before_kompas(self):
        k = make_fake_kompas()
        with self.assertRaises(RecipeError):
            build({"schema": 1, "ops": []}, k)
        self.assertEqual(k.app7.Documents.Count, 0)

    def test_failed_part_new_closes_the_document(self):
        k, documents = fake_without_top_part()
        with self.assertRaises(Exception):
            build(parse(recipe_text(sample_recipe())), k)
        self.assertEqual(k.app7.Documents.Count, 0)
        self.assertEqual(documents[0].closed_with, 0)
        self.assertEqual(documents[0].saved_to, [])


class FilletChamferTests(unittest.TestCase):
    def test_parse_and_evaluate(self):
        recipe = parse(recipe_text(rounded_plate_recipe()))
        evaluated = evaluate(recipe)
        self.assertEqual(evaluated["ops"][2], {"op": "fillet", "edges": {"parallel": "z"}, "radius": 5.0})
        self.assertEqual(evaluated["ops"][3], {"op": "chamfer", "edges": {"max": "z"}, "distance": 1.0})
        self.assertEqual(recipe["ops"][2]["radius"], "r")       # исходный рецепт не изменён

    def test_bad_selector_is_rejected(self):
        base = {
            "schema": 1,
            "ops": [
                {"op": "sketch", "id": "s", "plane": "XOY",
                 "shapes": [{"rect": {"x": 0, "y": 0, "w": 10, "h": 10}}]},
                {"op": "extrude", "sketch": "s", "depth": 5},
                {"op": "fillet", "edges": {"parallel": "z"}, "radius": 1},
            ],
        }
        for selector in (
            {"colour": "red"},
            {"kind": "square"},
            {"parallel": "w"},
            {"max": "q"},
            {"index": [0, -1]},
            {"index": [1.5]},
            {"index": []},
            {"at": {"w": 20}},
            {"at": {}},
            {"radius": 0},
        ):
            with self.subTest(selector=selector):
                recipe = json.loads(json.dumps(base))
                recipe["ops"][2]["edges"] = selector
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

    def test_fillet_and_chamfer_need_a_body(self):
        for op in (
            {"op": "fillet", "edges": {"parallel": "z"}, "radius": 1},
            {"op": "chamfer", "edges": {"max": "z"}, "distance": 1},
        ):
            with self.subTest(op=op["op"]):
                recipe = {
                    "schema": 1,
                    "ops": [
                        {"op": "sketch", "id": "s", "plane": "XOY",
                         "shapes": [{"rect": {"x": 0, "y": 0, "w": 10, "h": 10}}]},
                        op,
                    ],
                }
                with self.assertRaises(RecipeError):
                    parse(recipe_text(recipe))

    def test_build_on_fake_and_empty_selection_hint(self):
        recipe = rounded_plate_recipe()
        evaluated = evaluate(parse(recipe_text(recipe)))
        expected = evaluated["expect"]["volume_mm3"]
        tol = evaluated["expect"]["volume_tol"]
        with build(parse(recipe_text(recipe)), make_fake_kompas()) as result:
            # фейк считает скругление точно, а фаску верхних рёбер без поправки углов (−4·d³/3).
            self.assertAlmostEqual(result.volume_mm3, 24000 - 4 * (1 - math.pi / 4) * 25 * 10 - 100 + 4 / 3, places=6)   # фейк: углы фаски, дуг нет
            self.assertAlmostEqual(result.volume_mm3, expected, delta=expected * tol)

        recipe = rounded_plate_recipe()
        recipe["ops"][2] = {"op": "fillet", "edges": {"kind": "circle", "radius": 4}, "radius": 1}
        with self.assertRaises(RecipeError) as cm:
            build(parse(recipe_text(recipe)), make_fake_kompas())
        self.assertIn("Как исправить:", str(cm.exception))
        self.assertIn("уточните селектор", str(cm.exception))

    def test_edge_fix_hints(self):
        self.assertIn("уточните селектор", fix_hint("по селектору пусто", "edge_selection"))
        self.assertIn("уменьшите радиус", fix_hint("не построилось", "edge_size", what="радиус"))
        self.assertIn("уменьшите катет фаски", fix_hint("не построилось", "edge_size", what="катет фаски"))


# --- образцы и схема -------------------------------------------------------------------------------

def _properties(schema, definition):
    return set(schema["$defs"][definition]["properties"])


def _shape_properties(schema, kind):
    wrapper = schema["$defs"][f"shape_{kind}"]["properties"]
    return set(next(iter(wrapper.values()))["properties"])


class FakePlanesMatchLiveKompasTests(unittest.TestCase):
    """Регресс 01.12.2026: на XOZ и YOZ фейк клал эскиз не так, как живой v25 (габарит другой, объём тот же).

    Числа ниже сняты на живом КОМПАС v25.0.5.0: прямоугольник x 1..11, y 2..22 и выдавливание на 3 мм;
    трапеция (0,0)-(8,0)-(5,12)-(0,12) и полный оборот.
    """

    def setUp(self):
        from mkga.core.model3d import Part
        self.Part, self.k = Part, make_fake_kompas()

    def bounds(self, plane, build):
        from mkga.core.inspect3d import read_bounds
        with self.Part.new(self.k) as part:
            with part.sketch(plane) as sketch:
                build(sketch)
            return part, read_bounds(part.top)

    def test_extrusion_on_each_plane(self):
        live = {"XOY": (1, 2, 0, 11, 22, 3), "XOZ": (1, 0, -22, 11, 3, -2), "YOZ": (-3, -22, -11, 0, -2, -1)}
        for plane, want in live.items():
            with self.subTest(plane=plane), self.Part.new(self.k) as part:
                from mkga.core.inspect3d import read_bounds
                with part.sketch(plane) as sketch:
                    sketch.rect(1, 2, 10, 20)
                part.extrude(sketch, 3)
                self.assertEqual(read_bounds(part.top), tuple(float(v) for v in want))

    def test_revolve_on_each_plane(self):
        from mkga.core.inspect3d import read_bounds
        live = {("XOY", "OY"): ((-8, 0, -8, 8, 12, 8), 1621.062),
                ("XOZ", "OZ"): ((-8, -8, -12, 8, 8, 0), 1621.062),
                ("YOZ", "OZ"): ((-12, -12, -8, 12, 12, 0), 2714.336),
                ("YOZ", "OY"): ((-8, -12, -8, 8, 0, 8), 1621.062)}
        for (plane, axis), (box, volume) in live.items():
            with self.subTest(plane=plane, axis=axis), self.Part.new(self.k) as part:
                with part.sketch(plane) as sketch:
                    sketch.polyline([(0, 0), (8, 0), (5, 12), (0, 12)], closed=True)
                part.revolve(sketch, axis=axis, angle=360, cut=False)
                self.assertEqual(read_bounds(part.top), tuple(float(v) for v in box))
                self.assertAlmostEqual(float(part.volume_mm3), volume, places=2)


class ExamplesTests(unittest.TestCase):
    def setUp(self):
        self.files = sorted(RECIPES_DIR.glob("*.mkga.json"))

    def test_examples_exist_parse_and_have_formulas(self):
        self.assertGreaterEqual(len(self.files), 6)
        for path in self.files:
            with self.subTest(path=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                evaluated = evaluate(parse_file(path))
                self.assertEqual(evaluated["schema"], 1)
                self.assertTrue(evaluated["ops"])
                self.assertGreater(evaluated["expect"]["volume_mm3"], 0)
                self.assertIn("V =", data["name"])
                self.assertIn("volume_mm3", data["expect"])
                self.assertIn("bbox_mm", data["expect"])
                self.assertIn("bbox_tol_mm", data["expect"])

    def test_examples_use_only_schema_keys(self):
        """Ручная сверка ключей: без пересказа JSON Schema и без пакета jsonschema."""
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        top = set(schema["properties"])
        ops = {kind: _properties(schema, f"op_{kind}")
               for kind in ("sketch", "extrude", "cut_extrude", "revolve", "thread", "fillet", "chamfer")}
        shapes = {kind: _shape_properties(schema, kind)
                  for kind in ("circle", "line", "arc", "polyline", "rect", "polygon")}
        props = _properties(schema, "props")
        material = set(schema["$defs"]["props"]["properties"]["material"]["properties"])
        expect = _properties(schema, "expect")

        for path in self.files:
            with self.subTest(path=path.name):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertLessEqual(set(data), top)
                for op in data["ops"]:
                    self.assertLessEqual(set(op), ops[op["op"]])
                    for shape in op.get("shapes", []):
                        (kind, body), = shape.items()
                        self.assertLessEqual(set(body), shapes[kind])
                if "props" in data:
                    self.assertLessEqual(set(data["props"]), props)
                    if "material" in data["props"]:
                        self.assertLessEqual(set(data["props"]["material"]), material)
                if "expect" in data:
                    self.assertLessEqual(set(data["expect"]), expect)


if __name__ == "__main__":
    unittest.main()
