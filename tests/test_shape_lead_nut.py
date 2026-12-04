"""Тесты формы «lead_nut_flange» (гайка ходовая фланцевая Tr8x8(P2)) без КОМПАС.

Проверяются таблица, формула объёма независимым расчётом по цилиндрам, чертёж и сборка на фейковом КОМПАСе.
Живая проверка: tests/test_live_shape_lead_nut.py.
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
DATA_FILE = "lead-nut-t8-flange.json"
STANDARD_ID = "lead-nut-t8-flange"
SIZE = "Tr8x8(P2)"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def register_extra():
    """Подключить форму так же, как shapes._load_extra (пока модуля нет в EXTRA_MODULES)."""
    import importlib
    from mkga_components import drawing, shapes
    module = importlib.import_module("mkga_components.shape_lead_nut")
    for shape_id, shape in module.SHAPES.items():
        if shape_id not in shapes.SHAPES:
            shapes.SHAPES[shape_id] = shape
    drawing.DRAWERS.update(module.DRAWERS)
    drawing.LEGENDS.update(module.LEGENDS)


def make_catalog(tmp: Path):
    """Каталог из одного файла задания и минимального дерева категорий."""
    from mkga_components.catalog import load_catalog
    register_extra()
    builtin = tmp / "builtin"
    (builtin / "standards").mkdir(parents=True)
    categories = [{"id": "transmission", "name": "Подшипники и передачи",
                   "subcategories": [{"id": "nuts", "name": "Гайки ходовые"}]}]
    (builtin / "categories.json").write_text(json.dumps(categories, ensure_ascii=False), encoding="utf-8")
    shutil.copyfile(DATA_DIR / DATA_FILE, builtin / "standards" / DATA_FILE)
    return load_catalog(builtin)


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


def good_dims():
    return dict(Dfl=22, Tfl=3.5, Dhub=10.2, Hhub=10, d=8, Dbc=16, dh=3.5, n=4)


class LeadNutCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_table_loads_without_problems_and_has_the_expected_fields(self):
        self.assertEqual(self.catalog.problems, [])
        std = self.catalog.standards[STANDARD_ID]
        self.assertEqual((std.category, std.subcategory, std.number, std.kind_name, std.full_name, std.section, std.shape),
                         ("transmission", "nuts", "Tr8x8 (P2)", "Гайка", "Гайка ходовая фланцевая латунная",
                          "other", "lead_nut_flange"))
        self.assertFalse(std.verified)
        self.assertTrue(std.source.strip())
        self.assertEqual(std.size_labels, [SIZE])
        self.assertEqual(std.shape_obj.required, ("Dfl", "Tfl", "Dhub", "Hhub", "d", "Dbc", "dh", "n"))
        self.assertFalse(std.has_length)
        self.assertEqual(std.variant_names, ["латунь"])
        variant = std.variant("латунь")
        self.assertEqual(variant.material, ("Латунь", 8.5))
        self.assertEqual(variant.color, (0xB0, 0x8D, 0x57))

    def test_checks_accept_the_row(self):
        std = self.catalog.standards[STANDARD_ID]
        for size in std.size_labels:
            with self.subTest(size=size):
                std.shape_obj.check(std.dims(size), None)
                self.assertGreater(std.shape_obj.volume(std.dims(size), None), 0.0)

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        shape = SHAPES["lead_nut_flange"]
        good = good_dims()
        missing = dict(good)
        missing.pop("dh")
        bad = [
            dict(good, Dfl=10.0),                    # фланец не больше ступицы
            dict(good, Dhub=8.0),                    # ступица не больше отверстия
            dict(good, Tfl=0.0),
            dict(good, Hhub=-1.0),
            dict(good, d=0.0),
            dict(good, Dbc=0.0),
            dict(good, dh=0.0),
            dict(good, n=0),
            dict(good, n=2.5),
            dict(good, Dbc=20.0),                    # отверстия не помещаются на фланце
            dict(good, Dbc=10.0),                    # отверстия пересекают центральное
            missing,
        ]
        for dims in bad:
            with self.subTest(dims=dims), self.assertRaises(ShapeError) as ctx:
                shape.check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volume_matches_independent_ring_and_cylinder_calculation(self):
        from mkga_components.shapes import SHAPES
        dims = good_dims()
        r_fl, r_hub, r_bore = dims["Dfl"] / 2.0, dims["Dhub"] / 2.0, dims["d"] / 2.0
        expected = (math.pi * (r_fl ** 2 - r_bore ** 2) * dims["Tfl"]
                    + math.pi * (r_hub ** 2 - r_bore ** 2) * dims["Hhub"]
                    - dims["n"] * math.pi * (dims["dh"] / 2.0) ** 2 * dims["Tfl"])
        self.assertAlmostEqual(SHAPES["lead_nut_flange"].volume(dims, None), expected, places=9)

    def test_drawing_and_legend_work_for_every_size(self):
        from mkga_components import drawing
        std = self.catalog.standards[STANDARD_ID]
        for size in std.size_labels:
            dims = std.dims(size)
            with self.subTest(size=size):
                d = drawing.draw(std.shape, dims, None)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(std.shape, dims, None)
                self.assertEqual({row[0] for row in rows}, set(std.shape_obj.required))
                self.assertTrue(all(value for _letter, _meaning, value in rows))
                self.assertTrue(all(len(meaning) <= 28 for _letter, meaning, _value in rows))

    def test_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        std = self.catalog.standards[STANDARD_ID]
        texts = [p.text for p in drawing.draw(std.shape, std.dims(SIZE), None).prims
                 if isinstance(p, drawing.Text)]
        for label in ("Dfl 22", "Tfl 3,5", "Dhub 10,2", "Hhub 10", "d 8", "Dbc 16", "dh 3,5", "n 4"):
            self.assertIn(label, texts)


class LeadNutBuilderTests(unittest.TestCase):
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

    def test_builds_on_the_fake_with_names_thread_holes_material_and_other_section(self):
        from mkga.core import constants as C
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[STANDARD_ID]
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, Request(std, SIZE, None, self.folder, open_after=False))
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Гайка Tr8x8 (P2).m3d")
        self.assertEqual(r.title, "Гайка ходовая фланцевая латунная Tr8x8 (P2)")
        self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(SIZE), None))

        doc = seen["doc"]
        self.assertEqual(doc.properties[5], r.title)
        self.assertNotIn(14, doc.properties)
        self.assertEqual(doc.spec_sections, [30])
        self.assertIn('id="SPCSection" value="30"', doc.properties_xml)
        self.assertEqual(doc.TopPart.Material, "Латунь")
        self.assertAlmostEqual(doc.TopPart.Density, 8.5)
        self.assertEqual(doc.TopPart.fake_color, 0xB0 | (0x8D << 8) | (0x57 << 16))

        (thread,) = seen["threads"]
        self.assertEqual(thread.BaseObject.Radius, 4.0)
        self.assertTrue(thread.AutoLenght)
        cuts = [s for s in doc.TopPart.created if s.kind == "extrusion" and s.args and s.args[0] == C.o3d_cutExtrusion]
        self.assertEqual(len(cuts), 4)


if __name__ == "__main__":
    unittest.main()
