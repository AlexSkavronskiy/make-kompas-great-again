"""Тесты форм C04 «опора вала SK» и «опора вала SHF» без КОМПАС.

Проверяются таблицы, формулы объёма, чертежи и сборка на фейковом КОМПАСе. Пока оркестратор не добавил модуль в
`shapes.EXTRA_MODULES`, тест регистрирует его сам (как это делает `shapes._load_extra`). Живая проверка:
tests/test_live_shape_shaft_support.py.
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
DATA_FILES = ("shaft-support-sk.json", "shaft-support-shf.json")
STANDARD_IDS = ("shaft-support-sk", "shaft-support-shf")
CATEGORIES = [{"id": "transmission", "name": "Подшипники и передачи",
               "subcategories": [{"id": "supports", "name": "Опоры валов"}]}]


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
    module = importlib.import_module("mkga_components.shape_shaft_support")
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
    (builtin / "categories.json").write_text(json.dumps(CATEGORIES, ensure_ascii=False), encoding="utf-8")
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


# --- независимый объём: сумма призм и цилиндров ---------------------------------------------------------
def independent_volume(shape_id: str, dims) -> float:
    if shape_id == "shaft_support_sk":
        base = dims["W"] * dims["G"] * dims["L"]
        body = dims["P"] * (dims["F"] - dims["G"]) * dims["L"]
        shaft = math.pi * (dims["D"] / 2.0) ** 2 * dims["L"]
        mounts = 2.0 * math.pi * (dims["S"] / 2.0) ** 2 * dims["G"]
        return base + body - shaft - mounts
    if shape_id == "shaft_support_shf":
        flange = dims["W"] * dims["F"] * dims["T"]
        hub = math.pi * (dims["G"] / 2.0) ** 2 * (dims["L"] - dims["T"])
        shaft = math.pi * (dims["D"] / 2.0) ** 2 * dims["L"]
        mounts = 2.0 * math.pi * (dims["S"] / 2.0) ** 2 * dims["T"]
        return flange + hub - shaft - mounts
    raise KeyError(shape_id)


class ShaftSupportCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_both_tables_load_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        expected = {"shaft-support-sk": 9, "shaft-support-shf": 8}
        for std_id, count in expected.items():
            self.assertIn(std_id, self.catalog.standards)
            self.assertEqual(len(self.catalog.standards[std_id].sizes), count)

    def test_metadata_and_sections(self):
        sk = self.catalog.standards["shaft-support-sk"]
        self.assertEqual((sk.category, sk.subcategory, sk.number, sk.kind_name, sk.full_name, sk.section,
                          sk.shape, tuple(sk.aliases)),
                         ("transmission", "supports", "SK", "Опора вала",
                          "Опора вала стальная с зажимом (Т-образная)", "other", "shaft_support_sk", ()))
        self.assertFalse(sk.has_length)
        self.assertFalse(sk.verified)
        self.assertTrue(sk.source.strip())
        shf = self.catalog.standards["shaft-support-shf"]
        self.assertEqual((shf.category, shf.subcategory, shf.number, shf.kind_name, shf.full_name, shf.section,
                          shf.shape, tuple(shf.aliases)),
                         ("transmission", "supports", "SHF", "Опора вала",
                          "Опора вала фланцевая стальная с зажимом", "other", "shaft_support_shf", ()))
        self.assertFalse(shf.has_length)
        self.assertFalse(shf.verified)
        self.assertTrue(shf.source.strip())

    def test_json_passes_validation(self):
        from mkga_components.catalog import validate
        for name in DATA_FILES:
            data = json.loads((DATA_DIR / name).read_text(encoding="utf-8"))
            self.assertEqual(validate(data), [], name)

    def test_names_follow_the_table(self):
        sk = self.catalog.standards["shaft-support-sk"].names("SK8")
        self.assertEqual(sk.file_stem, "Опора вала SK - SK8")
        self.assertEqual(sk.title, "Опора вала стальная с зажимом (Т-образная) SK - SK8")
        shf = self.catalog.standards["shaft-support-shf"].names("SHF10")
        self.assertEqual(shf.file_stem, "Опора вала SHF - SHF10")
        self.assertEqual(shf.title, "Опора вала фланцевая стальная с зажимом SHF - SHF10")

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "shaft_support_sk": ("D", "h", "W", "L", "F", "G", "P", "B", "S"),
            "shaft_support_shf": ("D", "W", "L", "T", "F", "G", "B", "S"),
        }
        for shape_id, required in expected.items():
            shape = SHAPES[shape_id]
            self.assertFalse(shape.has_length, shape_id)
            self.assertEqual(shape.threaded, "", shape_id)
            self.assertEqual(shape.required, required, shape_id)

    def test_checks_accept_every_row_and_volume_is_positive(self):
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                with self.subTest(standard=std_id, size=size):
                    std.shape_obj.check(std.dims(size), None)
                    self.assertGreater(std.volume(size, None), 0.0)

    def test_volume_matches_an_independent_sum_of_solids(self):
        for std_id, size in (("shaft-support-sk", "SK8"), ("shaft-support-sk", "SK40"),
                             ("shaft-support-shf", "SHF10"), ("shaft-support-shf", "SHF40")):
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            got = std.shape_obj.volume(dims, None)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(got, 0.0)
                self.assertAlmostEqual(got, independent_volume(std.shape, dims), places=9)

    def test_check_rejects_impossible_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        sk = dict(D=8, h=20, E=21, W=42, L=14, F=32.8, G=6, P=18, B=32, S=5.5)
        SHAPES["shaft_support_sk"].check(sk, None)
        bad_sk = [dict(sk, D=18),                      # отверстие шире корпуса
                  dict(sk, h=9),                       # отверстие заходит в основание
                  dict(sk, F=24),                      # отверстие выходит за верх
                  dict(sk, B=37),                      # крепёжные отверстия за шириной основания
                  dict(sk, B=22),                      # крепёжные отверстия под корпусом
                  dict(sk, F=6),                       # нет корпуса над подошвой
                  {k: v for k, v in sk.items() if k != "P"}]
        for dims in bad_sk:
            with self.subTest(shape="sk", dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES["shaft_support_sk"].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")
        shf = dict(D=10, W=43, L=10, T=5, F=24, G=20, B=32, S=5.5)
        SHAPES["shaft_support_shf"].check(shf, None)
        bad_shf = [dict(shf, D=20),                    # отверстие не меньше ступицы
                   dict(shf, G=30),                    # ступица больше фланца
                   dict(shf, T=10),                    # фланец по всей длине
                   dict(shf, B=38),                    # отверстия за шириной фланца
                   dict(shf, B=24),                    # отверстия заходят в ступицу
                   dict(shf, S=24),                    # отверстия выше фланца
                   {k: v for k, v in shf.items() if k != "T"}]
        for dims in bad_shf:
            with self.subTest(shape="shf", dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES["shaft_support_shf"].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_drawings_and_legends_work_for_every_size(self):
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

    def test_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        texts = [p.text for p in drawing.draw("shaft_support_sk", self.catalog.standards["shaft-support-sk"].dims("SK8"),
                                               None).prims if isinstance(p, drawing.Text)]
        for label in ("W 42", "P 18", "F 32,8", "G 6", "h 20", "D 8", "B 32", "S 5,5", "L 14"):
            self.assertIn(label, texts)
        texts = [p.text for p in drawing.draw("shaft_support_shf",
                                               self.catalog.standards["shaft-support-shf"].dims("SHF10"),
                                               None).prims if isinstance(p, drawing.Text)]
        for label in ("W 43", "F 24", "G 20", "D 10", "B 32", "S 5,5", "L 10", "T 5"):
            self.assertIn(label, texts)


class ShaftSupportBuilderTests(unittest.TestCase):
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

    def test_every_size_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            folder = self.folder / std_id
            folder.mkdir()
            for size in std.size_labels:
                with self.subTest(standard=std_id, size=size):
                    r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0.0)

    def test_names_titles_and_spec_section(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r_sk = create_part(self.ctx, Request(self.catalog.standards["shaft-support-sk"], "SK8", None,
                                                 self.folder, open_after=False))
        self.assertEqual(r_sk.path.name, "Опора вала SK - SK8.m3d")
        self.assertEqual(r_sk.title, "Опора вала стальная с зажимом (Т-образная) SK - SK8")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r_sk.title)
        self.assertEqual(doc.spec_sections, [30])
        self.assertIn('id="SPCSection" value="30"', doc.properties_xml)
        self.assertEqual(seen["threads"], [])
        with mock.patch.object(Part, "close", spy):
            r_shf = create_part(self.ctx, Request(self.catalog.standards["shaft-support-shf"], "SHF10", None,
                                                  self.folder, open_after=False))
        self.assertEqual(r_shf.path.name, "Опора вала SHF - SHF10.m3d")
        self.assertEqual(r_shf.title, "Опора вала фланцевая стальная с зажимом SHF - SHF10")
        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r_shf.title)
        self.assertEqual(doc.spec_sections, [30])
        self.assertIn('id="SPCSection" value="30"', doc.properties_xml)
        self.assertEqual(seen["threads"], [])


if __name__ == "__main__":
    unittest.main()
