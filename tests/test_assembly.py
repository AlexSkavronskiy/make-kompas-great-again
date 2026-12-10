"""Сборка как код (задача A16) на фейковом КОМПАС: формат, исполнитель, чтение сборки, MCP `assembly_*`.

КОМПАС не нужен. Фейк (`mkga.core.fake`) не решает сопряжения и считает массу и габарит по упрощённой модели,
поэтому здесь проверяется ЛОГИКА: проверка рецепта без КОМПАС, пути внутри папки проекта, порядок вызовов
(положение применяется только через UpdatePlacement), одна сессия отката на все файлы, сверка числа компонентов,
положений, массы и габарита с расчётом, запрет непроверенных операций на настоящем КОМПАС, окно подтверждения.
Живая проверка: tests/test_live_assembly.py и tools/probe_assembly_api.py (нужен КОМПАС).
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.core import assembly
from mkga.core.assembly import AssemblyError, AssemblyNotVerified, RecipeError
from mkga.core.kompas import KompasError
from mkga.core.fake import FakeAssembly7, make_fake_kompas
from mkga.core.model3d import Part
from mkga.core.safe_io import BackupStore

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "docs" / "recipes" / "assemblies" / "plate-screws.mkga.json"
EXAMPLE_TEXT = EXAMPLE.read_text(encoding="utf-8")

BLOCK = {"schema": 1, "name": "Брусок 40x30x10",
         "ops": [{"op": "sketch", "id": "s", "plane": "XOY", "shapes": [{"rect": {"x": -20, "y": -15, "w": 40, "h": 30}}]},
                 {"op": "extrude", "sketch": "s", "depth": 10}],
         "props": {"material": {"name": "Сталь 45", "density_g_cm3": 7.85}},
         "expect": {"volume_mm3": 12000, "bbox_mm": [-20, -15, 0, 20, 15, 10]}}
PIN = {"schema": 1, "name": "Штифт 10x20",
       "ops": [{"op": "sketch", "id": "s", "plane": "XOY", "shapes": [{"circle": {"x": 0, "y": 0, "r": 5}}]},
               {"op": "extrude", "sketch": "s", "depth": 20}],
       "props": {"material": {"name": "Сталь 45", "density_g_cm3": 7.85}}}
BLOCK_MASS = 12000 * 7.85 / 1000
PIN_MASS = 3.141592653589793 * 25 * 20 * 7.85 / 1000


def small_recipe(**extra) -> dict:
    """Брусок и два штифта: один стоит на бруске, второй повёрнут на 90° вокруг OX."""
    data = {
        "schema": 1, "type": "assembly", "name": "Брусок со штифтами",
        "params": {"h": 10},
        "parts": {"block": {"recipe": BLOCK}, "pin": {"recipe": PIN}},
        "components": [
            {"id": "b", "part": "block", "fixed": True},
            {"id": "p1", "part": "pin", "position": [10, 0, "h"]},
            {"id": "p2", "part": "pin", "position": [-10, 0, "h+5"], "rotate": [{"axis": "OX", "angle": 90}]},
        ],
    }
    data.update(extra)
    return data


class FormatTests(unittest.TestCase):
    def test_example_is_valid_and_evaluates(self):
        data = assembly.parse(EXAMPLE_TEXT)
        evaluated = assembly.evaluate(data)
        self.assertEqual(len(evaluated["components"]), 9)
        self.assertEqual(evaluated["components"][1]["position"], [-30.0, -20.0, 11.6])
        self.assertAlmostEqual(evaluated["expect"]["bbox_mm"][2], -8.4)
        self.assertEqual(evaluated["mates"], [])
        self.assertTrue(assembly.is_assembly(data))
        self.assertEqual(assembly.parse(assembly.to_text(data)), data)

    def test_defaults(self):
        evaluated = assembly.evaluate(small_recipe())
        first = evaluated["components"][0]
        self.assertEqual(first["position"], [0.0, 0.0, 0.0])
        self.assertEqual(first["rotate"], [])

    def bad(self, data, fragment: str):
        with self.assertRaises(RecipeError) as ctx:
            assembly.evaluate(data)
        self.assertIn(fragment, str(ctx.exception))

    def test_errors_are_explained(self):
        cases = [
            (small_recipe(extra=1), "неизвестные ключи"),
            ({**small_recipe(), "type": "part"}, "type"),
            ({**small_recipe(), "schema": 2}, "schema"),
            (small_recipe(parts={"x": {"recipe": BLOCK, "file": "a.m3d"}}), "ровно один источник"),
            (small_recipe(parts={"x": {"file": "C:/детали/a.m3d"}}), "ОТНОСИТЕЛЬНО"),
            (small_recipe(parts={"x": {"file": "\\\\server\\share\\a.m3d"}}), "ОТНОСИТЕЛЬНО"),
            (small_recipe(parts={"x": {"file": "../a.m3d"}}), "'..'"),
            (small_recipe(parts={"x": {"file": "a.cdw"}}), ".m3d"),
            (small_recipe(parts={"x": {"recipe": {"schema": 1, "ops": []}}}), "рецепт детали"),
            (small_recipe(parts={"x": {"standard": {"id": "din-912"}}}), "standard.size"),
            (small_recipe(parts={"x": {"standard": {"id": "din-912", "size": "M6"}, "file_name": "a"}}), "file_name"),
            (small_recipe(components=[{"id": "a", "part": "nope"}]), "не объявлена"),
            (small_recipe(components=[{"id": "a", "part": "pin"}, {"id": "a", "part": "pin"}]), "уже занят"),
            (small_recipe(components=[{"id": "assembly", "part": "pin"}]), "assembly"),
            (small_recipe(components=[{"id": "a", "part": "pin", "position": [0, 0]}]), "[x, y, z]"),
            (small_recipe(components=[{"id": "a", "part": "pin", "rotate": [{"axis": "Z", "angle": 9}]}]), "axis"),
            (small_recipe(components=[{"id": "a", "part": "pin", "position": [0, 0, "q"]}]), "position.z"),
            (small_recipe(components=[{"id": "a", "part": "pin", "position": [0, 0, 20000]}]), "больше"),
            (small_recipe(components=[{"id": "a", "part": "pin", "fixed": "yes"}]), "fixed"),
            (small_recipe(mates=[{"type": "glue", "a": ["b", "XOY"], "b": ["p1", "XOY"]}]), "type"),
            (small_recipe(mates=[{"type": "coaxial", "a": ["b", "XOY"], "b": ["p1", "OZ"]}]), "допустимы OX"),
            (small_recipe(mates=[{"type": "coincident", "a": ["zz", "XOY"], "b": ["p1", "XOY"]}]), "не объявлен"),
            (small_recipe(mates=[{"type": "distance", "a": ["b", "XOY"], "b": ["p1", "XOY"]}]), "нужно value"),
            (small_recipe(mates=[{"type": "coincident", "a": ["b", "XOY"], "b": ["b", "YOZ"]}]), "одному"),
            (small_recipe(mates=[{"type": "coincident", "a": ["b", "XOY"], "b": ["p1", "XOY"], "value": 1}]),
             "только у distance"),
            (small_recipe(expect={"mass_tol": 0.1}), "проверять нечего"),
            (small_recipe(expect={"components": 0}), "expect.components"),
            (small_recipe(params={"pi": 3}), "параметр"),
        ]
        for data, fragment in cases:
            with self.subTest(fragment=fragment):
                self.bad(data, fragment)

    def test_limits(self):
        many = [{"id": f"c{i}", "part": "pin"} for i in range(assembly.MAX_COMPONENTS + 1)]
        self.bad(small_recipe(components=many), "не больше")

    def test_json_traps(self):
        for text in ('{"schema": 1, "schema": 1}', '{"schema": NaN}', "[1"):
            with self.subTest(text=text), self.assertRaises(RecipeError):
                assembly.parse(text)

    def test_rotation_and_bbox(self):
        matrix = assembly.rotation_matrix([{"axis": "OX", "angle": 90}])
        self.assertEqual(matrix, ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0)))
        # винт по оси -Y (головка сверху y = 0) после поворота смотрит вниз по -Z
        self.assertEqual(assembly.transform_bbox((-5, -26, -5, 5, 0, 5), (1, 2, 3), matrix), (-4, -3, -23, 6, 7, 3))
        both = assembly.rotation_matrix([{"axis": "OZ", "angle": 90}, {"axis": "OX", "angle": 90}])
        self.assertEqual(both, assembly._matmul(assembly.rotation_matrix([{"axis": "OX", "angle": 90}]),
                                                assembly.rotation_matrix([{"axis": "OZ", "angle": 90}])))


class _StubStandards:
    """Изделие «каталога» для ядра: штифт из рецепта, путь и запись через переданную сессию."""

    def __init__(self):
        self.created = []

    def path(self, spec, folder):
        return Path(folder) / f"Штифт {spec['size']}.m3d"

    def create(self, spec, folder, session, kompas, overwrite):
        from mkga.core.recipe_build import build
        path = self.path(spec, folder)
        with build(PIN, kompas) as result:
            result.part.save_as(session, path)
        self.created.append(path)
        return path


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "проект"
        self.folder.mkdir()
        self.kompas = make_fake_kompas((25, 0, 5, 0))
        self.store = BackupStore(self.tmp / "backups", trash=lambda p: p.unlink())

    def tearDown(self):
        self._tmp.cleanup()

    def build(self, data, **kwargs):
        with self.store.begin("test", "сборка") as session:
            return assembly.build(data, self.kompas, self.folder, session, kwargs.pop("stem", "Сборка"), **kwargs)

    def open_docs(self) -> int:
        return self.kompas.app7.Documents.Count

    def test_builds_parts_and_assembly_in_one_session(self):
        before = self.open_docs()
        result = self.build(small_recipe())
        names = sorted(p.name for p in self.folder.iterdir())
        self.assertEqual(names, sorted(["Брусок 40x30x10.m3d", "Брусок 40x30x10.mkga.json", "Штифт 10x20.m3d",
                                        "Штифт 10x20.mkga.json", "Сборка.a3d", "Сборка.mkga.json"]))
        self.assertEqual(self.open_docs(), before)                      # все наши документы закрыты
        sessions = self.store.sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(len(sessions[0].operations), 6)
        self.assertEqual(result.components, 3)
        self.assertAlmostEqual(result.mass_g, BLOCK_MASS + 2 * PIN_MASS, places=6)
        self.assertAlmostEqual(result.expected_mass_g, result.mass_g, places=9)
        # штифт p1 стоит на бруске (z 10..30), p2 повёрнут: ось вдоль -Y, z 10..20 (h+5 ± 5)
        self.assertEqual(result.bbox_mm, (-20.0, -20.0, 0.0, 20.0, 15.0, 30.0))
        self.assertEqual(result.expected_bbox_mm, result.bbox_mm)
        self.assertIn("положение каждого компонента", result.checks)
        saved = json.loads((self.folder / "Сборка.mkga.json").read_text("utf-8"))
        self.assertEqual(saved, small_recipe())
        top = self.kompas.app7.saved[next(k for k in self.kompas.app7.saved if k.endswith(".a3d"))]
        self.assertIsInstance(top, FakeAssembly7)
        self.assertTrue(top.Parts.Part(0).Fixed)
        self.assertFalse(top.Parts.Part(1).Fixed)
        self.assertEqual(top.Parts.Part(0).placement_updates, 0)       # без положения UpdatePlacement не нужен
        self.assertEqual(top.Parts.Part(2).placement.axes[2], [0.0, -1.0, 0.0])
        self.assertGreaterEqual(top.rebuilds, 1)
        undo = self.store.undo(sessions[0].id)
        self.assertTrue(undo.ok)
        self.assertEqual(list(self.folder.iterdir()), [])                # откат убирает всё одним действием

    def test_same_part_is_built_once(self):
        result = self.build(small_recipe())
        self.assertEqual(len(result.parts), 2)
        self.assertEqual(len([p for p in result.files if p.suffix == ".m3d"]), 2)

    def test_placement_needs_update_placement(self):
        from mkga.core import fake
        with mock.patch.object(fake.FakeComponent7, "UpdatePlacement", lambda self, redraw=True: True):
            with self.assertRaises(AssemblyError) as ctx:
                self.build(small_recipe())
        self.assertIn("не принял положение", str(ctx.exception))
        self.assertEqual(list(self.folder.iterdir()), [])      # сессия откатилась, детали тоже убраны
        self.assertEqual(self.store.sessions()[0].status, "rolled_back")

    def test_mass_mismatch_is_an_error(self):
        from mkga.core import fake
        with mock.patch.object(fake.FakeAssembly7, "Mass", property(lambda self: 1.0)):
            with self.assertRaises(AssemblyError) as ctx:
                self.build(small_recipe())
        self.assertIn("суммы масс", str(ctx.exception))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_update_placement_false_is_not_an_error(self):
        # Живой v25: UpdatePlacement всегда False, положение при этом применяется (06.12.2026)
        result = self.build(small_recipe())
        self.assertEqual(result.components, 3)

    def test_rotation_is_checked_and_another_setvector_order_is_tried(self):
        from mkga.core import fake
        data = small_recipe()
        data["components"][2]["rotate"] = [{"axis": "OX", "angle": 90}]
        with mock.patch.object(fake.FakePlacement3D, "quirk", "z_as_y"):
            result = self.build(data)
        top = self.kompas.app7.saved[next(k for k in self.kompas.app7.saved if k.endswith(".a3d"))]
        axes = top.Parts.items[2].placement.axes
        self.assertEqual([[round(v, 9) + 0.0 for v in a] for a in axes], [[1, 0, 0], [0, 0, 1], [0, -1, 0]])
        self.assertIsNotNone(result.bbox_mm)

    def test_rotation_never_accepted_is_an_error(self):
        from mkga.core import fake
        data = small_recipe()
        data["components"][2]["rotate"] = [{"axis": "OX", "angle": 90}]
        with mock.patch.object(fake.FakePlacement3D, "SetVector", lambda self, axis, x, y, z: True):
            with self.assertRaises(AssemblyError) as ctx:
                self.build(data)
        self.assertIn("не принял поворот", str(ctx.exception))

    def test_bbox_mismatch_and_expect(self):
        from mkga.core import fake
        with mock.patch.object(fake.FakeAssembly7, "bounds_supported", True), \
                mock.patch.object(fake.FakeAssembly7, "fake_bbox_mm", (0, 0, 0, 1, 1, 1)):
            with self.assertRaises(AssemblyError) as ctx:
                self.build(small_recipe())
        self.assertIn("габарит сборки", str(ctx.exception))
        with self.assertRaises(AssemblyError):
            self.build(small_recipe(expect={"components": 4}))
        with self.assertRaises(AssemblyError) as ctx:
            self.build(small_recipe(expect={"mass_g": 1}))
        self.assertIn("ожидаемой", str(ctx.exception))
        result = self.build(small_recipe(expect={"components": 3, "mass_g": BLOCK_MASS + 2 * PIN_MASS,
                                                 "bbox_mm": [-20, -20, 0, 20, 15, "h+20"]}))
        self.assertIn("ожидание рецепта (expect)", result.checks)

    def test_bbox_unreadable_is_a_warning(self):
        from mkga.core import fake
        with mock.patch.object(assembly, "_component_matrix", side_effect=KompasError("нет GetVector")):
            result = self.build(small_recipe())
        self.assertIsNone(result.bbox_mm)
        self.assertTrue(any("габарит сборки не прочитан" in w for w in result.warnings))

    def test_non_right_angle_skips_bbox_check(self):
        data = small_recipe()
        data["components"][2]["rotate"] = [{"axis": "OZ", "angle": 30}]
        result = self.build(data)
        self.assertTrue(any("не кратный 90" in w for w in result.warnings))

    def test_mates_are_added(self):
        data = small_recipe(mates=[
            {"type": "coincident", "a": ["p1", "XOY"], "b": ["assembly", "XOY"]},
            {"type": "coaxial", "a": ["p1", "OZ"], "b": ["b", "OZ"]},
            {"type": "distance", "a": ["p2", "YOZ"], "b": ["b", "YOZ"], "value": "h"},
        ])
        self.build(data)
        top = self.kompas.app7.saved[next(k for k in self.kompas.app7.saved if k.endswith(".a3d"))]
        mates = top.MateConstraints.items
        consts = self.kompas.app7.MATE_CONSTANTS
        self.assertEqual([m.ConstraintType for m in mates],
                         [consts["mc_Coincidence"], consts["mc_Concentric"], consts["mc_Distance"]])
        self.assertEqual(mates[0].BaseObject2[1], assembly.C.o3d_planeXOY)
        self.assertEqual(mates[1].BaseObject1, ("component-object", "Штифт 10x20", assembly.C.o3d_axisOZ))
        self.assertEqual(mates[2].ParamValue, 10.0)

    def test_failed_mate_rolls_back(self):
        from mkga.core import fake
        with mock.patch.object(fake.FakeMate, "Update", lambda self: False):
            with self.assertRaises(AssemblyError):
                self.build(small_recipe(mates=[{"type": "coincident", "a": ["p1", "XOY"], "b": ["b", "XOY"]}]))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_project_files_and_standards(self):
        # готовая деталь проекта и рецепт из файла лежат в подпапке проекта; изделие «каталога» создаётся
        sub = self.folder / "детали"
        sub.mkdir()
        (sub / "Брусок.mkga.json").write_text(json.dumps(BLOCK, ensure_ascii=False), "utf-8")
        with self.store.begin("test", "готовая деталь") as session:
            from mkga.core.recipe_build import build
            with build(PIN, self.kompas) as result:
                result.part.save_as(session, sub / "Готовый штифт.m3d")
        stub = _StubStandards()
        data = small_recipe(parts={"block": {"recipe_file": "детали/Брусок.mkga.json", "file_name": "Основание"},
                                   "pin": {"file": "детали/Готовый штифт.m3d"},
                                   "std": {"standard": {"id": "x", "size": "M5"}}})
        data["components"].append({"id": "s", "part": "std", "position": [0, 0, 40]})
        the_plan = assembly.plan(data, self.folder, "Сборка", stub)
        self.assertEqual([p.name for p in the_plan.used_files()], ["Готовый штифт.m3d"])
        self.assertEqual([p.name for p in the_plan.created_files()],
                         ["Основание.m3d", "Основание.mkga.json", "Штифт M5.m3d", "Сборка.a3d", "Сборка.mkga.json"])
        result = self.build(data, standards=stub)
        self.assertEqual(result.components, 4)
        self.assertEqual(stub.created, [self.folder / "Штифт M5.m3d"])
        summary = assembly.summarize_assembly(self.kompas, result.path)
        self.assertEqual(summary["component_count"], 4)
        self.assertEqual(summary["outside_folder"], [])
        self.assertEqual(summary["components"][3]["origin"], [0.0, 0.0, 40.0])
        self.assertAlmostEqual(summary["mass_g"], result.mass_g)
        self.assertEqual(summary["bbox_mm"], list(result.bbox_mm))

    def test_subassembly_from_project_file(self):
        first = self.build(small_recipe(), stem="Узел")
        data = {"schema": 1, "type": "assembly", "name": "Изделие",
                "parts": {"unit": {"file": "Узел.a3d"}, "pin": {"file": "Штифт 10x20.m3d"}},
                "components": [{"id": "u", "part": "unit", "fixed": True},
                               {"id": "p", "part": "pin", "position": [0, 0, 30]}],
                "expect": {"components": 2}}
        result = self.build(data, stem="Изделие")
        self.assertAlmostEqual(result.mass_g, first.mass_g + PIN_MASS, places=6)
        self.assertEqual(result.bbox_mm, (-20.0, -20.0, 0.0, 20.0, 15.0, 50.0))
        self.assertEqual(result.parts["unit"].source, "file")

    def test_paths_stay_in_project(self):
        outside = self.tmp / "вне.m3d"
        outside.write_bytes(b"x")
        link = self.folder / "ссылка"
        try:
            link.symlink_to(self.tmp, target_is_directory=True)
        except OSError:
            self.skipTest("символические ссылки недоступны")
        with self.assertRaises(RecipeError) as ctx:
            assembly.plan(small_recipe(parts={"x": {"file": "ссылка/вне.m3d"}}), self.folder, "С")
        self.assertIn("вне папки сборки", str(ctx.exception))
        with self.assertRaises(RecipeError):
            assembly.plan(small_recipe(parts={"x": {"file": "нет.m3d"}}), self.folder, "С")

    def test_duplicate_files_and_existing_results(self):
        with self.assertRaises(RecipeError) as ctx:
            assembly.plan(small_recipe(parts={"a": {"recipe": PIN}, "b": {"recipe": PIN}}), self.folder, "С")
        self.assertIn("один ключ parts", str(ctx.exception))
        with self.assertRaises(RecipeError):
            assembly.plan(small_recipe(), self.folder, "Штифт 10x20")
        (self.folder / "Сборка.a3d").write_bytes(b"old")
        with self.assertRaises(RecipeError) as ctx:
            self.build(small_recipe())
        self.assertIn("уже есть", str(ctx.exception))
        self.assertEqual((self.folder / "Сборка.a3d").read_bytes(), b"old")
        self.build(small_recipe(), replace=True)
        self.assertNotEqual((self.folder / "Сборка.a3d").read_bytes(), b"old")

    def test_unverified_operations_are_refused_on_real_kompas(self):
        mates = [{"type": "coincident", "a": ["p1", "XOY"], "b": ["assembly", "XOY"]}]
        data = assembly.evaluate(small_recipe(mates=mates))
        self.assertIn("placement", assembly.VERIFIED_OPS)                       # живой v25, 06.12.2026
        self.assertIn("mate", assembly.VERIFIED_OPS)                            # живой v25, 10.12.2026
        self.assertEqual(assembly.check_allowed(data, self.kompas), [])          # фейк: логика, не КОМПАС
        # логика запрета на будущих непроверенных операциях: делаем вид, что сопряжения ещё не проверены
        without_mate = {k: v for k, v in assembly.VERIFIED_OPS.items() if k != "mate"}
        with mock.patch.object(assembly, "VERIFIED_OPS", without_mate), \
                mock.patch.object(type(self.kompas.app7), "is_fake", False):
            with mock.patch.dict(os.environ, {assembly.UNVERIFIED_ENV: ""}):
                self.assertEqual(assembly.check_allowed(assembly.evaluate(small_recipe()), self.kompas), [])
                with self.assertRaises(AssemblyNotVerified) as ctx:
                    assembly.check_allowed(data, self.kompas)
                self.assertIn("сопряжения", str(ctx.exception))
                with self.assertRaises(AssemblyNotVerified):
                    self.build(small_recipe(mates=mates))
                self.assertEqual(list(self.folder.iterdir()), [])                 # ни одной детали не построено
                self.assertEqual(assembly.check_allowed(data, self.kompas, allow_unverified=True),
                                 assembly.unverified_ops(data))
            with mock.patch.dict(os.environ, {assembly.UNVERIFIED_ENV: "1"}):
                result = self.build(small_recipe(mates=mates))
        self.assertTrue(any("не проверено на живом КОМПАС" in w for w in result.warnings))

    def test_required_ops(self):
        ops = assembly.required_ops(assembly.evaluate(small_recipe(mates=[
            {"type": "coincident", "a": ["p1", "XOY"], "b": ["b", "XOY"]}], props={"title": "Т"})))
        self.assertEqual(ops, ["new_assembly", "insert", "placement", "fix", "mate", "props", "rebuild", "save"])
        plain = {"schema": 1, "type": "assembly", "parts": {"p": {"recipe": PIN}},
                 "components": [{"id": "a", "part": "p"}]}
        self.assertEqual(assembly.required_ops(assembly.evaluate(plain)), ["new_assembly", "insert", "rebuild", "save"])


# --- MCP ------------------------------------------------------------------------------------------------

_OLD_HOME: str | None = None
_HOME: Path | None = None


def setUpModule():
    global _OLD_HOME, _HOME
    _OLD_HOME = os.environ.get("MKGA_HOME")
    _HOME = Path(tempfile.mkdtemp(prefix="mkga-assembly-"))
    os.environ["MKGA_HOME"] = str(_HOME)


def tearDownModule():
    if _OLD_HOME is None:
        os.environ.pop("MKGA_HOME", None)
    else:
        os.environ["MKGA_HOME"] = _OLD_HOME
    if _HOME is not None:
        shutil.rmtree(_HOME, ignore_errors=True)


def data_of(result) -> dict:
    from mkga.mcp.tools import DATA_MARKER
    text = result.text()
    return json.loads(text.split(DATA_MARKER, 1)[1])


class McpAssemblyTests(unittest.TestCase):
    def setUp(self):
        from mkga.mcp.tools import ToolEnv, all_tools
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "out"
        self.kompas = make_fake_kompas((25, 0, 5, 0))
        self.store = BackupStore(self.tmp / "backups", trash=lambda p: p.unlink())
        self.proposals: list[dict] = []
        self.allow = True

        def confirm(proposal):
            self.proposals.append(proposal)
            return self.allow

        self.env = ToolEnv(kompas=lambda: self.kompas, confirm=confirm, store=self.store,
                           work_dir=self.tmp / "work", output_dir=self.out, log=lambda text: None)
        self.tools = all_tools()
        for name in ("verify_volume", "verify_planar_area"):      # как в tests/test_mcp_create.py
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, name, arguments):
        from mkga.mcp.tools import call_tool
        return call_tool(self.env, self.tools, name, arguments)

    def test_registered(self):
        from mkga.mcp.tools import all_tools
        names = [t.name for t in self.tools]
        self.assertIn("assembly_preview", names)
        self.assertIn("assembly_create", names)
        self.assertNotIn("assembly_create", [t.name for t in all_tools(read_only=True)])
        self.assertIn("assembly_preview", [t.name for t in all_tools(read_only=True)])

    def test_validate_without_kompas(self):
        self.env.kompas = lambda: (_ for _ in ()).throw(AssertionError("КОМПАС не нужен"))
        result = self.call("recipe_validate", {"recipe": EXAMPLE_TEXT})
        self.assertFalse(result.is_error, result.text())
        self.assertEqual(data_of(result)["components"], 9)
        result = self.call("recipe_validate", {"recipe": small_recipe(components=[{"id": "a", "part": "x"}])})
        self.assertTrue(result.is_error)
        self.assertIn("Рецепт сборки не принят", result.text())

    def test_preview_writes_nothing(self):
        before = self.kompas.app7.Documents.Count
        result = self.call("assembly_preview", {"recipe": EXAMPLE_TEXT})
        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        self.assertEqual(data["summary"]["component_count"], 9)
        self.assertAlmostEqual(data["bbox_mm"][2], -8.4)
        self.assertTrue(any(c["type"] == "image" for c in result.content))
        self.assertFalse(self.out.exists())
        self.assertEqual(list((self.tmp / "work" / "tmp").iterdir()), [])
        self.assertEqual(self.kompas.app7.Documents.Count, before)
        self.assertEqual(self.store.sessions(), [])

    def test_create_refused_changes_nothing(self):
        self.allow = False
        result = self.call("assembly_create", {"recipe": EXAMPLE_TEXT})
        self.assertFalse(result.is_error, result.text())
        self.assertIn("отклонил", result.text())
        self.assertFalse(self.out.exists())
        proposal = self.proposals[0]
        self.assertEqual(proposal["tool"], "assembly_create")
        self.assertEqual(len(proposal["changes"]), 6)
        self.assertTrue(all(c["kind"] == "create" for c in proposal["changes"]))

    def test_create_and_undo(self):
        result = self.call("assembly_create", {"recipe": EXAMPLE_TEXT, "open": False})
        self.assertFalse(result.is_error, result.text())
        data = data_of(result)
        self.assertEqual(data["components"], 9)
        self.assertEqual(data["path"], str(self.out / "Плита 80x60 с крепежом M6.a3d"))
        names = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(names, sorted(["Плита 80x60x10.m3d", "Плита 80x60x10.mkga.json", "Шайба DIN 125 A - M6.m3d",
                                        "Винт DIN 912 - M6 x 20.m3d", "Плита 80x60 с крепежом M6.a3d",
                                        "Плита 80x60 с крепежом M6.mkga.json"]))
        sessions = self.store.sessions()
        self.assertEqual(len(sessions), 1)                  # всё одной сессией, включая изделия каталога
        inspect = self.call("part_inspect", {"path": str(self.out / "Плита 80x60 с крепежом M6.a3d")})
        self.assertFalse(inspect.is_error, inspect.text())
        self.assertIn("Компонентов: 9", inspect.text())
        self.assertEqual(data_of(inspect)["outside_folder"], [])
        self.assertTrue(self.store.undo(sessions[0].id).ok)
        self.assertEqual(list(self.out.iterdir()), [])
        # повтор без replace: файлы уже есть -> ошибка до окна
        self.call("assembly_create", {"recipe": EXAMPLE_TEXT, "open": False})
        self.proposals.clear()
        again = self.call("assembly_create", {"recipe": EXAMPLE_TEXT, "open": False})
        self.assertTrue(again.is_error)
        self.assertIn("replace=true", again.text())
        self.assertEqual(self.proposals, [])
        replaced = self.call("assembly_create", {"recipe": EXAMPLE_TEXT, "open": False, "replace": True})
        self.assertFalse(replaced.is_error, replaced.text())
        self.assertTrue(all(c["kind"] == "replace" for c in self.proposals[0]["changes"]))

    def test_errors_do_not_touch_folder(self):
        bad = json.loads(EXAMPLE_TEXT)
        bad["parts"]["screw"]["standard"]["length"] = 21
        result = self.call("assembly_create", {"recipe": bad})
        self.assertTrue(result.is_error)
        self.assertIn("недопустима", result.text())
        self.assertFalse(self.out.exists())
        self.assertEqual(self.proposals, [])

    def test_real_kompas_is_refused_before_anything(self):
        with_mates = json.loads(EXAMPLE_TEXT)
        ids = [c["id"] for c in with_mates["components"]]
        with_mates["mates"] = [{"type": "coincident", "a": [ids[0], "XOY"], "b": ["assembly", "XOY"]}]
        without_mate = {k: v for k, v in assembly.VERIFIED_OPS.items() if k != "mate"}
        with mock.patch.object(assembly, "VERIFIED_OPS", without_mate), \
                mock.patch.object(type(self.kompas.app7), "is_fake", False), \
                mock.patch.dict(os.environ, {assembly.UNVERIFIED_ENV: ""}):
            for name in ("assembly_preview", "assembly_create"):
                result = self.call(name, {"recipe": json.dumps(with_mates, ensure_ascii=False)})
                self.assertTrue(result.is_error, name)
                self.assertIn("пока выключено", result.text())
        self.assertFalse(self.out.exists())
        self.assertEqual(self.proposals, [])


class PromptFormatTests(unittest.TestCase):
    def test_recipe_format_contains_assembly_section(self):
        lines = (ROOT / "docs" / "AI_AND_VERSIONS.md").read_text("utf-8").splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("### 4.4."))
        end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("#"))
        section = "\n".join(lines[start:end]).strip()
        copy = (ROOT / "mkga" / "ai" / "recipe_format.md").read_text("utf-8")
        self.assertIn(section, copy, "раздел 4.4 изменился: обновите mkga/ai/recipe_format.md")

    def test_docs_example_in_mcp_md_is_valid(self):
        text = (ROOT / "docs" / "MCP.md").read_text("utf-8")
        block = text.split("## Сборки", 1)[1].split("```json", 1)[1].split("```", 1)[0]
        assembly.evaluate(assembly.parse(block))


if __name__ == "__main__":
    unittest.main()
