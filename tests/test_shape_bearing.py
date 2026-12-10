"""Проверки формы C04 «подшипник шариковый радиальный» без КОМПАС: таблица, размеры, объём, чертёж и сборка на фейке.

Форма `bearing_ball` лежит в `shape_bearing.py`. Пока оркестратор не добавил модуль в `shapes.EXTRA_MODULES`,
тест регистрирует его сам (как это делает `shapes._load_extra`), затем загружает каталог.
Объём сверяется с независимым расчётом через разложение на цилиндры и конусы (кольцо минус выточки под щиток
минус четыре фаски 45°), а не формулой кольца и не `revolved_volume`.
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
DATA_FILES = ("bearing-iso15.json",)
STANDARD_IDS = ("bearing-iso15",)


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def register_extra():
    """Подключить форму модуля так же, как shapes._load_extra (пока его нет в EXTRA_MODULES)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_bearing")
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
                   "subcategories": [{"id": "bearings", "name": "Подшипники"}]}]
    (builtin / "categories.json").write_text(
        json.dumps(categories, ensure_ascii=False), encoding="utf-8")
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


def independent_volume(dims) -> float:
    """Объём через разложение на цилиндры и конусы (независимо от revolved_volume / Паппа по всему профилю).

    Кольцо минус две кольцевые выточки под щиток (глубина 0,4 мм) минус четыре фаски 45° (размер c = 0,075·B).
    Каждая фаска это конус: треугольник площади c²/2 с центроидом на радиусе r ± c/3, объём по теореме Паппа.
    """
    d, big_d, width = dims["d"], dims["D"], dims["B"]
    r_i, r_o = d / 2.0, big_d / 2.0
    tr = (big_d - d) / 6.0
    r_io, r_oi = r_i + tr, r_o - tr
    c, h = 0.075 * width, max(0.3, min(0.06 * width, 1.5))
    ring = math.pi * (r_o ** 2 - r_i ** 2) * width
    grooves = 2.0 * math.pi * (r_oi ** 2 - r_io ** 2) * h
    chamfer = 2.0 * math.pi * c ** 2 * (r_i + c / 3.0) + 2.0 * math.pi * c ** 2 * (r_o - c / 3.0)
    return ring - grooves - chamfer


CASES = ("608", "6204", "6312")


class BearingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_table_loads_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        std = self.catalog.standards["bearing-iso15"]
        self.assertEqual(len(std.sizes), 105)
        self.assertEqual(std.category, "transmission")
        self.assertEqual(std.subcategory, "bearings")
        self.assertEqual(std.section, "standard")
        self.assertEqual(std.number, "ISO 15")
        self.assertEqual(std.kind_name, "Подшипник")
        self.assertEqual(std.full_name, "Подшипник шариковый радиальный однорядный")
        self.assertFalse(std.verified)
        self.assertEqual(std.shape, "bearing_ball")

    def test_shape_declares_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        shape = SHAPES["bearing_ball"]
        self.assertFalse(shape.has_length)
        self.assertEqual(shape.threaded, "")
        self.assertEqual(shape.required, ("d", "D", "B"))

    def test_checks_accept_every_row(self):
        std = self.catalog.standards["bearing-iso15"]
        for size in std.size_labels:
            with self.subTest(size=size):
                std.shape_obj.check(std.dims(size), None)

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        good = dict(d=8, D=22, B=7)
        bad = [dict(good, D=8), dict(good, D=7), dict(good, B=0), dict(good, d=-1), {"d": 8, "D": 22},
               dict(good, B=0.5),            # ширина меньше двух выточек под щиток
               dict(d=8, D=10, B=10)]        # фаска 45° больше радиальной толщины кольца
        for dims in bad:
            with self.subTest(dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES["bearing_ball"].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volumes_match_independent_cylinder_difference(self):
        std = self.catalog.standards["bearing-iso15"]
        for size in CASES:
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = independent_volume(dims)
            with self.subTest(size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-12)

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        std = self.catalog.standards["bearing-iso15"]
        for size in std.size_labels:
            dims = std.dims(size)
            with self.subTest(size=size):
                d = drawing.draw(std.shape, dims, None)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(std.shape, dims, None)
                self.assertTrue(rows)
                self.assertTrue(all(_value for _letter, _meaning, _value in rows))
                self.assertTrue(all(len(meaning) <= 28 for _letter, meaning, _value in rows))
                self.assertEqual({letter for letter, _meaning, _value in rows}, {"d", "D", "B"})


class BearingBuilderTests(unittest.TestCase):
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
        std = self.catalog.standards["bearing-iso15"]
        for size in CASES:
            folder = self.folder / size
            folder.mkdir()
            with self.subTest(size=size):
                r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                variant = std.variant_names[0]
                names = std.names(size, None, variant=variant)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))

    def test_variants_only_change_the_name(self):
        std = self.catalog.standards["bearing-iso15"]
        self.assertEqual(std.variant_names, ["открытый", "2Z", "2RS"])
        base = std.names("608", None, variant="открытый")
        sealed = std.names("608", None, variant="2Z")
        self.assertEqual(base.file_stem, "Подшипник ISO 15 - 608")
        self.assertEqual(sealed.file_stem, "Подшипник ISO 15 - 608 - 2Z")


if __name__ == "__main__":
    unittest.main()
