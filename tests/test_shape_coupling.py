"""Проверки форм C04 «муфты Elesa-Ganter» без КОМПАС: таблицы, размеры, объём, чертёж, сборка на фейке и сверка массы.

Формы `coupling_rigid` и `coupling_jaw` лежат в `shape_coupling.py`. Пока оркестратор не добавил модуль в
`shapes.EXTRA_MODULES`, тест регистрирует его сам. Объём сверяется независимым расчётом через цилиндры, а масса
каталога сравнивается с объёмом × плотность только печатью отношения (без проверки: модель упрощена).
"""

import json
import math
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA_DIR = MOD_DIR / "data" / "standards"
DATA_FILES = ("elesa-gn2264-coupling-rigid.json", "elesa-gn2243-coupling-jaw.json")
STANDARD_IDS = ("elesa-gn2264-coupling-rigid", "elesa-gn2243-coupling-jaw")
DENSITY = {"elesa-gn2264-coupling-rigid": 7.85, "elesa-gn2243-coupling-jaw": 2.7}


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def register_extra():
    """Подключить формы модуля так же, как shapes._load_extra (пока его нет в EXTRA_MODULES)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_coupling")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


def make_catalog(tmp: Path):
    """Каталог из настоящих файлов задания: временная встроенная папка, чтобы чужие таблицы не влияли."""
    from mkga_components.catalog import load_catalog
    register_extra()
    builtin = tmp / "builtin"
    (builtin / "standards").mkdir(parents=True)
    categories = [{"id": "transmission", "name": "Подшипники и передачи",
                   "subcategories": [{"id": "couplings", "name": "Муфты"}]}]
    (builtin / "categories.json").write_text(json.dumps(categories, ensure_ascii=False), encoding="utf-8")
    for name in DATA_FILES:
        shutil.copyfile(DATA_DIR / name, builtin / "standards" / name)
    return load_catalog(builtin)


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


def independent_rigid_volume(dims) -> float:
    return math.pi * (dims["d1"] / 2.0) ** 2 * dims["l1"] - math.pi * (dims["d2"] / 2.0) ** 2 * dims["l1"]


def independent_jaw_volume(dims) -> float:
    """Два участка по l1/2: каждый это наружный цилиндр минус цилиндр своего отверстия."""
    half = dims["l1"] / 2.0
    top = math.pi * (dims["d1"] / 2.0) ** 2 * half - math.pi * (dims["d2"] / 2.0) ** 2 * half
    bottom = math.pi * (dims["d1"] / 2.0) ** 2 * half - math.pi * (dims["d3"] / 2.0) ** 2 * half
    return top + bottom


CASES = (("elesa-gn2264-coupling-rigid", "18 x 6"), ("elesa-gn2264-coupling-rigid", "85 x 50"),
         ("elesa-gn2243-coupling-jaw", "8 x 2-2"), ("elesa-gn2243-coupling-jaw", "38 x 20-20"))


class CouplingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_tables_load_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        expected = {"elesa-gn2264-coupling-rigid": (13, "coupling_rigid"),
                    "elesa-gn2243-coupling-jaw": (30, "coupling_jaw")}
        for std_id, (count, shape_id) in expected.items():
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual(len(std.sizes), count)
                self.assertEqual(std.category, "transmission")
                self.assertEqual(std.subcategory, "couplings")
                self.assertEqual(std.section, "other")
                self.assertEqual(std.shape, shape_id)
                self.assertFalse(std.verified)
                self.assertTrue(std.source)

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "coupling_rigid": ("", ("d1", "d2", "l1")),
            "coupling_jaw": ("", ("d1", "d2", "d3", "l1")),
        }
        for shape_id, (threaded, required) in expected.items():
            shape = SHAPES[shape_id]
            self.assertFalse(shape.has_length, shape_id)
            self.assertEqual(shape.threaded, threaded, shape_id)
            self.assertEqual(shape.required, required, shape_id)

    def test_checks_accept_every_row(self):
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                with self.subTest(standard=std_id, size=size):
                    std.shape_obj.check(std.dims(size), None)

    def test_cpjc_uses_catalogue_depth_from_either_end(self):
        from mkga_components.catalog import load_catalog
        from tests.csg_eval import record

        std = load_catalog(MOD_DIR / "data").standards["misumi-cpjc-jaw"]
        self.assertEqual(len(std.sizes), 498)
        for size in std.size_labels:
            std.shape_obj.check(std.dims(size), None)
        dims = std.dims("30 x 10-11")
        self.assertEqual(dims["hub"], 11)
        body = record(std.shape_obj, dims)
        self.assertTrue(body.inside(5.25, -10.99, 0))
        self.assertFalse(body.inside(5.25, -11.01, 0))
        reversed_body = record(std.shape_obj, dict(dims, d2=dims["d3"], d3=dims["d2"]))
        self.assertTrue(reversed_body.inside(5.25, -24.01, 0))
        self.assertFalse(reversed_body.inside(5.25, -23.99, 0))

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        rigid = dict(d1=18, d2=6, l1=30)
        jaw = dict(d1=20, d2=6, d3=8, l1=21.6)
        bad = [
            ("coupling_rigid", dict(rigid, d2=18)),
            ("coupling_rigid", dict(rigid, d2=20)),
            ("coupling_rigid", dict(rigid, l1=0)),
            ("coupling_rigid", {"d1": 18, "d2": 6}),
            ("coupling_jaw", dict(jaw, d2=20)),
            ("coupling_jaw", dict(jaw, d3=20)),
            ("coupling_jaw", dict(jaw, l1=0)),
            ("coupling_jaw", {"d1": 20, "d2": 6, "d3": 8}),
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volumes_match_independent_cylinder_calculation(self):
        cases = (("elesa-gn2264-coupling-rigid", "18 x 6", independent_rigid_volume),
                 ("elesa-gn2264-coupling-rigid", "85 x 50", independent_rigid_volume),
                 ("elesa-gn2243-coupling-jaw", "8 x 2-2", independent_jaw_volume),
                 ("elesa-gn2243-coupling-jaw", "20 x 6-8", independent_jaw_volume),
                 ("elesa-gn2243-coupling-jaw", "38 x 20-20", independent_jaw_volume))
        for std_id, size, counter in cases:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = counter(dims)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-12)

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                with self.subTest(standard=std_id, size=size):
                    d = drawing.draw(std.shape, dims, None)
                    self.assertTrue(d.prims)
                    self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                    ET.fromstring(drawing.to_svg(d))
                    rows = drawing.legend(std.shape, dims, None)
                    self.assertTrue(rows)
                    self.assertTrue(all(_value for _letter, _meaning, _value in rows))
                    self.assertTrue(all(len(meaning) <= 28 for _letter, meaning, _value in rows))
                    letters = {letter for letter, _meaning, _value in rows}
                    for letter in std.shape_obj.required:
                        self.assertIn(letter, letters)

    def test_catalog_mass_ratio_is_printed(self):
        """Масса каталога / (объём × плотность): только печать, без проверки (модель упрощена)."""
        for std_id, density in DENSITY.items():
            std = self.catalog.standards[std_id]
            ratios = []
            for size, row in std.sizes.items():
                self.assertIn("mass_g", row, size)
                volume = std.shape_obj.volume(std.dims(size), None)
                ratio = row["mass_g"] / (volume * density / 1000.0)
                ratios.append(ratio)
                print(f"масса/расчёт {std_id} {size}: {ratio:.3f}")
            print(f"масса/расчёт {std_id}: от {min(ratios):.3f} до {max(ratios):.3f}")


class CouplingBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.catalog = make_catalog(self.tmp)
        patcher = mock.patch.object(Part, "verify_volume", lambda self_, expected, tol=1e-6: expected)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_every_case_builds_on_the_fake_with_expected_names(self):
        from mkga_components.builder import Request, create_part
        for std_id, size in CASES:
            std = self.catalog.standards[std_id]
            folder = self.folder / std_id
            folder.mkdir(exist_ok=True)
            with self.subTest(standard=std_id, size=size):
                r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                names = std.names(size, None)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))


if __name__ == "__main__":
    unittest.main()
