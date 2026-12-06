"""Формы C07 0.16.0 без КОМПАС: PCF, PLF (внутренняя резьба), гребёнка PKG и новые таблицы PISCO/Festo.

Объём сверяется с Монте-Карло по записанным операциям построения (tests/csg_eval.py), а не формулой модуля.
Все строки новых таблиц проходят проверку формы, дают чертёж и легенду; по одной строке каждой таблицы строится
деталь на фейковом КОМПАС через builder.create_part.
"""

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
DATA_FILES = ("pisco-pcf-female.json", "festo-qsf-female.json", "pisco-plf-female-elbow.json",
              "pisco-pkg-manifold.json", "pisco-pu-union.json", "pisco-pe-union-tee.json", "pisco-py-union-y.json",
              "pisco-px-male-y.json", "pisco-pv-union-elbow.json", "pisco-pza-cross.json")
NEW_SHAPES = ("fit_female_straight", "fit_elbow_female", "fit_manifold_union")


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


class FitFemaleTests(unittest.TestCase):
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

    def test_new_shapes_declare_contract_properties(self):
        from mkga_components.shapes import SHAPES
        self.assertEqual(SHAPES["fit_female_straight"].threaded, "internal")
        self.assertEqual(SHAPES["fit_elbow_female"].threaded, "internal")
        self.assertEqual(SHAPES["fit_manifold_union"].threaded, "")
        for shape_id in NEW_SHAPES:
            self.assertFalse(SHAPES[shape_id].has_length)

    def test_checks_reject_impossible_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        pcf = dict(t=6, D=11.8, ins=17, L=26, s=14, hk=10, dh=8.566, fl=7, c=4.1)
        plf = dict(t=6, D=12.5, L1=20.3, L2=20.5, s=14, hk=11.4, dh=8.566, fl=7)
        pkg = dict(t=8, t2=6, D=15, D2=13, L=34.7, h=21.3, p=12, w=40.2, ins2=17)
        bad = [
            ("fit_female_straight", dict(pcf, ins=20)),       # гнездо встречает отверстие
            ("fit_female_straight", dict(pcf, c=7)),          # канал шире гнезда
            ("fit_elbow_female", dict(plf, hk=16)),           # шестигранник заходит в плечо
            ("fit_elbow_female", dict(plf, L1=7)),            # нет места на кольцо
            ("fit_manifold_union", dict(pkg, w=30)),          # отводы не помещаются на блоке
            ("fit_manifold_union", dict(pkg, ins2=18)),       # гнездо отвода доходит до канала прогона
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volume_matches_monte_carlo_of_the_recorded_build(self):
        from tests.csg_eval import record
        for std in self.standards():
            if std.shape not in NEW_SHAPES:
                continue
            for size in (std.size_labels[0], std.size_labels[-1]):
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
                        self.assertIn(letter, letters)


class FitFemaleBuilderTests(unittest.TestCase):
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
                self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))


if __name__ == "__main__":
    unittest.main()
