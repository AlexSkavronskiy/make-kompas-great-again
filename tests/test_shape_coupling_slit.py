"""Щелевые муфты: таблицы, построение и чертёж."""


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
DATA_FILES = ('misumi-slit-long.json',)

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


class SlitCouplingTests(unittest.TestCase):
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
        for change in ({"d2": dims["D"]}, {"hub": dims["L"]}, {"d1": dims["D"]}):
            with self.subTest(change=change), self.assertRaisesRegex(ShapeError, "[а-яА-Я]"):
                std.shape_obj.check({**dims, **change}, None)

    def test_volume_matches_monte_carlo_of_the_recorded_build(self):
        from tests.csg_eval import record
        for std in self.standards():
            for size in (std.size_labels[0], std.size_labels[-1]):
                dims = std.dims(size)
                with self.subTest(standard=std.id, size=size):
                    expected = std.shape_obj.volume(dims, None)
                    got = record(std.shape_obj, dims).volume(300_000, seed=11)
                    self.assertAlmostEqual(got, expected, delta=expected * 0.012)

    def test_middle_bore_uses_misumi_drawing_for_equal_and_unequal_shafts(self):
        from tests.csg_eval import record

        std = self.standards()[0]
        for size, diameter in (("16 x 4-4", 4.5), ("32 x 10-14", 14)):
            dims = std.dims(size)
            body = record(std.shape_obj, dims)
            radius = diameter / 2
            # В средней прорези срезана сторона −X, проверяем стенку на стороне +X.
            with self.subTest(size=size):
                self.assertFalse(body.inside(radius - 0.01, -dims["L"] / 2, 0))
                self.assertTrue(body.inside(radius + 0.01, -dims["L"] / 2, 0))
                # Стенка ступицы есть на стороне −X (на +X её срезает зажимная прорезь).
                self.assertTrue(body.inside(-(dims["d1"] / 2 + 0.01), -dims["hub"] + 0.01, 0))

    def test_clamp_slit_and_screw_cut_each_hub(self):
        from tests.csg_eval import record

        std = self.standards()[0]
        for size in ("16 x 4-4", "32 x 10-14"):
            dims = std.dims(size)
            body = record(std.shape_obj, dims)
            R = dims["D"] / 2.0
            w = max(1.0, dims["D"] / 20.0)
            x_top = (dims["d1"] / 2.0 + R) / 2.0
            x_bot = (dims["d2"] / 2.0 + R) / 2.0
            with self.subTest(size=size):
                # зажимная прорезь: тонкая радиальная щель от посадки до наружной поверхности
                self.assertFalse(body.inside(dims["d1"] / 2 + 1.0, -dims["hub"] / 2, 0))
                self.assertFalse(body.inside(dims["d2"] / 2 + 1.0, -dims["L"] + dims["hub"] / 2, 0))
                # зажимной винт: касательное отверстие у каждой ступицы (вне прорези по z)
                self.assertFalse(body.inside(x_top, -dims["hub"] / 2, w))
                self.assertFalse(body.inside(x_bot, -dims["L"] + dims["hub"] / 2, w))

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


class SlitCouplingBuilderTests(unittest.TestCase):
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
