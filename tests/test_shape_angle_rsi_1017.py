"""Литые уголки профиля: таблицы, построение и чертёж."""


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
DATA_FILES = ("rsi-1017-cast-angle.json",)

def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def make_catalog(tmp: Path):
    from mkga_components.catalog import load_catalog
    builtin = tmp / "builtin"
    (builtin / "standards").mkdir(parents=True)
    shutil.copyfile(MOD_DIR / "data" / "categories.json", builtin / "categories.json")
    for name in DATA_FILES:
        shutil.copyfile(DATA_DIR / name, builtin / "standards" / name)
    return load_catalog(builtin)


class CastAngleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.catalog = make_catalog(Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def standards(self):
        return [self.catalog.standards[name[:-5]] for name in DATA_FILES]

    def test_tables_load_and_every_row_passes_the_shape_check(self):
        self.assertFalse(getattr(self.catalog, "problems", []))
        for std in self.standards():
            self.assertFalse(std.verified)
            self.assertTrue(std.source)
            for size in std.size_labels:
                with self.subTest(standard=std.id, size=size):
                    std.shape_obj.check(std.dims(size), None)
                    self.assertGreater(std.shape_obj.volume(std.dims(size), None), 0.0)

    def test_invalid_coupling_dimensions(self):
        from mkga_components.shapes import ShapeError
        std = self.standards()[0]
        dims = std.dims(std.size_labels[0])
        for change in ({"t": dims["L"]}, {"d": dims["B"]}, {"travel": dims["L"]}):
            with self.subTest(change=change), self.assertRaisesRegex(ShapeError, "[а-яА-Я]"):
                std.shape_obj.check({**dims, **change}, None)

    def test_volume_matches_monte_carlo_of_the_recorded_build(self):
        from tests.csg_eval import record
        for std in self.standards():
            for size in std.size_labels:
                dims = std.dims(size)
                with self.subTest(standard=std.id, size=size):
                    expected = std.shape_obj.volume(dims, None)
                    got = record(std.shape_obj, dims).volume(300_000, seed=11)
                    self.assertAlmostEqual(got, expected, delta=expected * 0.012)

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std in self.standards():
            for size in std.size_labels:
                dims = std.dims(size)
                with self.subTest(standard=std.id, size=size):
                    d = drawing.draw(std.shape, dims, None)
                    self.assertTrue(d.prims)
                    self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                    ET.fromstring(drawing.to_svg(d))
                    rows = drawing.legend(std.shape, dims, None)
                    letters = {letter for letter, _meaning, _value in rows}
                    self.assertTrue(all(len(meaning) <= 28 for _letter, meaning, _value in rows))
                    for letter in std.shape_obj.required:
                        self.assertIn("ℓ" if letter == "hub" else letter, letters)


    def test_1017_uses_step_slot_centers_and_mounting_lugs(self):
        from tests.csg_eval import record

        std = self.catalog.standards["rsi-1017-cast-angle"]
        dims = std.dims("1017")
        self.assertAlmostEqual(dims["d"] + dims["travel"], 20.7)
        body = record(std.shape_obj, dims)
        lo, hi = body.bbox()
        self.assertEqual(tuple(lo), (-2, -29.25, -2))
        self.assertEqual(tuple(hi), (58, 29.25, 58))
        for side in (-1, 1):
            with self.subTest(side=side):
                y = side * 15
                self.assertTrue(body.inside(4.75, y, -1.99))
                self.assertTrue(body.inside(-1.99, y, 51.25))
                self.assertFalse(body.inside(10.41, y, 4))
                self.assertTrue(body.inside(10.30, y, 4))
                self.assertFalse(body.inside(26.4, y + side * 4.69, 4))
                self.assertTrue(body.inside(26.4, y + side * 4.71, 4))
                self.assertFalse(body.inside(35, y, 3.09))
                self.assertTrue(body.inside(35, y, 3.11))


class CastAngleBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.fake import make_fake_kompas
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        kompas = make_fake_kompas()
        self.ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                              backups=BackupStore(tmp / "store"))
        self.catalog = make_catalog(tmp)
        self.folder = tmp / "parts"
        self.folder.mkdir()
        patcher = mock.patch.object(Part, "verify_volume", lambda self_, expected, tol=1e-6: expected)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_row_of_every_table_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        for name in DATA_FILES:
            std = self.catalog.standards[name[:-5]]
            size = std.size_labels[0]
            folder = self.folder / std.id
            folder.mkdir()
            with self.subTest(standard=std.id, size=size):
                r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                self.assertTrue(r.path.is_file())
                names = std.names(size, variant=None)
                self.assertEqual(r.path.name, names.file_stem + ".m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))


if __name__ == "__main__":
    unittest.main()
