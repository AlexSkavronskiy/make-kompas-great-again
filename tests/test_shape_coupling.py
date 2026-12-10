"""Проверки форм C04 «муфты» без КОМПАС: таблицы, размеры, объём, чертёж, сборка на фейке.

Формы `coupling_rigid` (GN 2264), `coupling_oldham` (GN 2243), `coupling_jaw` (ROTEX GS) и `coupling_jaw_seats`
(CPJC) лежат в `shape_coupling.py` и подключаются сами через `shapes.EXTRA_MODULES`. Объём сверяется независимым
расчётом через CSG-вычисление записи построения (`tests.csg_eval`); масса каталога сравнивается с объёмом × плотность
только печатью отношения (модель упрощена).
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
DATA_FILES = ("elesa-gn2264-coupling-rigid.json", "elesa-gn2243-coupling-jaw.json",
              "ktr-rotex-gs-jaw.json", "misumi-cpjc-jaw.json")
STANDARD_IDS = ("elesa-gn2264-coupling-rigid", "elesa-gn2243-coupling-jaw", "ktr-rotex-gs-jaw",
                "misumi-cpjc-jaw")
EXPECTED_SHAPE = {"elesa-gn2264-coupling-rigid": "coupling_rigid",
                  "elesa-gn2243-coupling-jaw": "coupling_oldham",
                  "ktr-rotex-gs-jaw": "coupling_jaw",
                  "misumi-cpjc-jaw": "coupling_jaw_seats"}
EXPECTED_COUNT = {"elesa-gn2264-coupling-rigid": 13, "elesa-gn2243-coupling-jaw": 30,
                  "ktr-rotex-gs-jaw": 7, "misumi-cpjc-jaw": 498}
DENSITY = {"elesa-gn2264-coupling-rigid": 7.85, "elesa-gn2243-coupling-jaw": 2.7}
# Типоразмеры для независимой сверки объёма через CSG (без Oldham: там частичное вращение, csg_eval его не строит).
CSG_CASES = (("elesa-gn2264-coupling-rigid", "18 x 6"), ("elesa-gn2264-coupling-rigid", "85 x 50"),
             ("ktr-rotex-gs-jaw", "5 (5-5)"), ("ktr-rotex-gs-jaw", "24 (28-28)"),
             ("misumi-cpjc-jaw", "14 x 3-3"), ("misumi-cpjc-jaw", "65 x 15-35"))


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


def make_catalog(tmp: Path):
    """Каталог из настоящих файлов задания: временная встроенная папка, чтобы чужие таблицы не влияли."""
    from mkga_components.catalog import load_catalog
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


def csg_volume(shape_obj, dims, n: int = 200_000) -> float:
    """Независимый объём: CSG-вычисление записи построения методом Монте-Карло."""
    from tests.csg_eval import record
    return record(shape_obj, dims).volume(n)


CASES = (("elesa-gn2264-coupling-rigid", "18 x 6"), ("elesa-gn2264-coupling-rigid", "85 x 50"),
         ("elesa-gn2243-coupling-jaw", "8 x 2-2"), ("elesa-gn2243-coupling-jaw", "38 x 20-20"),
         ("ktr-rotex-gs-jaw", "5 (5-5)"), ("ktr-rotex-gs-jaw", "24 (28-28)"),
         ("misumi-cpjc-jaw", "14 x 3-3"), ("misumi-cpjc-jaw", "65 x 15-35"))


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
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual(len(std.sizes), EXPECTED_COUNT[std_id])
                self.assertEqual(std.category, "transmission")
                self.assertEqual(std.subcategory, "couplings")
                self.assertEqual(std.section, "other")
                self.assertEqual(std.shape, EXPECTED_SHAPE[std_id])
                self.assertFalse(std.verified)
                self.assertTrue(std.source)

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "coupling_rigid": ("", ("d1", "d2", "l1")),
            "coupling_jaw": ("", ("d1", "d2", "d3", "l1", "hub")),
            "coupling_jaw_seats": ("", ("d1", "d2", "d3", "l1", "hub")),
            "coupling_oldham": ("", ("d1", "d2", "d3", "d5", "l1")),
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
        dims = std.dims("30 x 10-11")          # d1=30, d2=10, d3=11, hub=11
        self.assertEqual(dims["hub"], 11)
        body = record(std.shape_obj, dims)
        # посадка сверху длиной hub: на радиусе 5.25 стенка есть при y > -hub и нет в средней зоне (большая посадка 5.5)
        self.assertTrue(body.inside(-5.25, -10.99, 0))
        self.assertFalse(body.inside(-5.25, -11.01, 0))
        reversed_body = record(std.shape_obj, dict(dims, d2=dims["d3"], d3=dims["d2"]))
        self.assertTrue(reversed_body.inside(-5.25, -24.01, 0))
        self.assertFalse(reversed_body.inside(-5.25, -23.99, 0))

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        rigid = dict(d1=18, d2=6, l1=30)
        jaw = dict(d1=30, d2=10, d3=11, l1=35, hub=11)
        oldham = dict(d1=8, d2=2, d3=2, d5=3.1, l1=9.6)
        bad = [
            ("coupling_rigid", dict(rigid, d2=18)),
            ("coupling_rigid", dict(rigid, d2=20)),
            ("coupling_rigid", dict(rigid, l1=0)),
            ("coupling_rigid", {"d1": 18, "d2": 6}),
            ("coupling_jaw", dict(jaw, d2=30)),
            ("coupling_jaw", dict(jaw, d3=30)),
            ("coupling_jaw", dict(jaw, hub=18)),
            ("coupling_jaw", {"d1": 30, "d2": 10, "d3": 11, "l1": 35}),
            ("coupling_jaw_seats", dict(jaw, d1=8)),
            ("coupling_oldham", dict(oldham, d5=8)),
            ("coupling_oldham", {"d1": 8, "d2": 2, "d3": 2, "l1": 9.6}),
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volumes_match_independent_csg_calculation(self):
        for std_id, size in CSG_CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = csg_volume(std.shape_obj, dims)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                # Монте-Карло на 200000 точках: допуск 4 % относительных.
                self.assertAlmostEqual(got, expected, delta=max(expected * 0.04, 1e-6))

    def test_oldham_volume_matches_analytic_decomposition(self):
        """Объём Олдхэма: ступицы + диск + два шипа-полосы в зазорах (независимая раскладка, шип через интеграл)."""
        std = self.catalog.standards["elesa-gn2243-coupling-jaw"]

        def strip(r, a, n=20000):                    # площадь полосы |x|<=a в круге r, численно (средние точки)
            step = 2.0 * min(a, r) / n
            return sum(2.0 * math.sqrt(max(r * r - (-min(a, r) + (i + 0.5) * step) ** 2, 0.0)) * step
                       for i in range(n))

        for size in ("8 x 2-2", "38 x 20-20"):
            d = std.dims(size)
            big_l = d["l1"]
            g, td = max(0.10 * big_l, 0.5), 0.30 * big_l
            h = (big_l - 2.0 * g - td) / 2.0
            big_r = d["d1"] / 2.0
            rg = max(d["d2"], d["d3"], d["d5"]) / 2.0
            a = max(0.36 * d["d1"] / 2.0, rg + 0.06 * d["d1"])
            rib = strip(big_r, a) - math.pi * rg * rg
            parts = (math.pi / 4.0 * ((d["d1"] ** 2 - d["d2"] ** 2) * h
                                       + (d["d1"] ** 2 - d["d3"] ** 2) * h
                                       + (d["d1"] ** 2 - d["d5"] ** 2) * td)
                     + 2.0 * rib * g)
            with self.subTest(size=size):
                self.assertAlmostEqual(std.shape_obj.volume(d, None), parts, delta=parts * 1e-7)

    def test_jaw_teeth_gaps_and_clamp_screws_are_recognisable(self):
        """Раунд 2: 2 кулачка на ступицу по осям, осевые зазоры, видимый зажимной винт (цековка + сквозное отверстие)."""
        from mkga_components.catalog import load_catalog
        from tests.csg_eval import record

        std = load_catalog(MOD_DIR / "data").standards["ktr-rotex-gs-jaw"]
        d = std.dims("24 (28-28)")
        big_r, hub, big_l = d["d1"] / 2.0, d["hub"], d["l1"]
        e = big_l - 2.0 * hub
        g = max(0.06 * big_l, 0.6)
        ymid = -(hub + e / 2.0)
        body = record(std.shape_obj, d)
        # средняя зона: 4 кулачка по осям, по диагонали утоплено до звёздочки
        self.assertTrue(body.inside(big_r - 0.5, ymid, 0), "кулачок +X")
        self.assertTrue(body.inside(-(big_r - 0.5), ymid, 0), "кулачок -X")
        self.assertTrue(body.inside(0, ymid, big_r - 0.5), "кулачок +Z")
        self.assertTrue(body.inside(0, ymid, -(big_r - 0.5)), "кулачок -Z")
        self.assertFalse(body.inside(0.9 * big_r * 0.7071, ymid, 0.9 * big_r * 0.7071), "диагональ утоплена")
        # осевые зазоры отделяют кулачки от противоположной ступицы
        self.assertFalse(body.inside(0.9 * big_r, -(big_l - hub) + g / 2.0, 0), "кулачок +X срезан у ступицы B")
        self.assertTrue(body.inside(0, -(big_l - hub) + g / 2.0, 0.9 * big_r), "кулачок +Z цел у ступицы B")
        self.assertFalse(body.inside(0, -hub - g / 2.0, 0.9 * big_r), "кулачок +Z срезан у ступицы A")
        self.assertTrue(body.inside(0.9 * big_r, -hub - g / 2.0, 0), "кулачок +X цел у ступицы A")

        # жёсткая муфта: цековка шире тела винта, сквозное отверстие видно с −Z стороны
        rigid = load_catalog(MOD_DIR / "data").standards["elesa-gn2264-coupling-rigid"]
        rd = rigid.dims("18 x 6")
        d1, d2, l1 = rd["d1"], rd["d2"], rd["l1"]
        r_s = min(0.045 * d1, 2.0)
        x_s = (d1 + d2) / 4.0
        y_s = -l1 / 6.0
        rbody = record(rigid.shape_obj, rd)
        self.assertFalse(rbody.inside(x_s + r_s * 0.5, y_s, 1.0), "тело винта внутри цековки (+Z)")
        self.assertTrue(rbody.inside(x_s + r_s * 1.2, y_s, -1.0), "цековка шире тела винта (материал с −Z)")

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                with self.subTest(standard=std_id, size=size):
                    dr = drawing.draw(std.shape, dims, None)
                    self.assertTrue(dr.prims)
                    self.assertTrue(dr.width > 0 and dr.height > 0 and all(math.isfinite(v) for v in dr.bounds))
                    ET.fromstring(drawing.to_svg(dr))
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
