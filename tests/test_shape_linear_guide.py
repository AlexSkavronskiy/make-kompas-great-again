"""Проверки форм C04 «рельс» и «каретка» линейной направляющей без КОМПАС.

Формы `linear_rail` и `linear_block` лежат в `shape_linear_guide.py`. Пока оркестратор не добавил модуль в
`shapes.EXTRA_MODULES`, тест регистрирует его сам (как это делает `shapes._load_extra`), затем загружает каталог.
Объём сверяется независимым расчётом: рельс как призма минус цилиндры (зенковка отдельно от сквозного отверстия),
каретка как коробка минус паз рельса минус четыре отверстия.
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
DATA_FILES = ("hiwin-hgr-rail.json", "hiwin-mgn-rail.json", "hiwin-hgh-block.json",
              "hiwin-hgw-block.json", "hiwin-mgn-block.json")
STANDARD_IDS = ("hiwin-hgr-rail", "hiwin-mgn-rail", "hiwin-hgh-block", "hiwin-hgw-block", "hiwin-mgn-block")

# Крупный шаг ISO 261 для независимого расчёта внутреннего диаметра гладких отверстий под резьбу.
PITCH = {2.0: 0.4, 2.5: 0.45, 3.0: 0.5, 3.5: 0.6, 4.0: 0.7, 5.0: 0.8, 6.0: 1.0, 8.0: 1.25, 10.0: 1.5}

# Условные (производные) размеры форм: повторены здесь для НЕЗАВИСИМОГО расчёта объёма (не через код формы).
RAIL_CHAMFER, RAIL_GROOVE_Y, RAIL_GROOVE_W = 0.06, 0.6, 0.2
CAP_W, SEAL_W, CAP_L, SEAL_L = 0.025, 0.015, 0.10, 0.04
LIP_D, LIP_H, LIP_Y = 0.06, 0.20, 0.50
FLANGE_T, FLANGE_W = 0.28, 0.15
NIPPLE_R, NIPPLE_H = 0.06, 0.10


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
    module = importlib.import_module("mkga_components.shape_linear_guide")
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
                   "subcategories": [{"id": "linear", "name": "Линейные направляющие"}]}]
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


def rail_holes(dims, length):
    e, pitch = float(dims["E"]), float(dims["P"])
    n = int(math.floor((float(length) - 2.0 * e) / pitch + 1e-9)) + 1
    return [e + k * pitch for k in range(max(n, 0))]


def independent_rail_volume(dims, length):
    """Сечение (прямоугольник минус фаски и дорожки) на длину минус отверстия; расчёт не через код формы."""
    wr, hr = dims["WR"], dims["HR"]
    ch = RAIL_CHAMFER * hr
    gw = RAIL_GROOVE_W * hr
    gd = gw / 2.0
    area = wr * hr - ch * ch - gw * gd     # две фаски (ch²/2 каждая) и две дорожки (gw·gd/2 каждая)
    holes = len(rail_holes(dims, length))
    through = math.pi * (dims["d"] / 2.0) ** 2 * (hr - dims["h"])
    counterbore = math.pi * (dims["D"] / 2.0) ** 2 * dims["h"]
    return area * float(length) - holes * (through + counterbore)


def independent_minor(diameter):
    return diameter - 1.082532 * PITCH[diameter]


def independent_block_volume(dims, length=None):
    """Корпус (тавр у фланцевой) + крышки + уплотнения минус паз, плюс губы, минус отверстия, плюс штуцер."""
    w, h, h1, big_l = dims["W"], dims["H"], dims["H1"], dims["L"]
    wr, hr = dims["WR"], dims["HR"]
    bh, cd = h - h1, hr - h1
    flange = "Md" not in dims
    wb = w - 2.0 * FLANGE_W * w if flange else w
    ft = FLANGE_T * bh if flange else 0.0
    ca, sa = CAP_W * w, SEAL_W * w
    cl, sl = CAP_L * big_l, SEAL_L * big_l
    ld, lh = LIP_D * wr, LIP_H * hr
    seal_area = (wb - 2.0 * ca - 2.0 * sa) * bh
    cap_area = (wb - 2.0 * ca) * bh
    body_area = wb * bh + ft * (w - wb)
    v = seal_area * (2.0 * sl) + cap_area * (2.0 * cl) + body_area * (big_l - 2.0 * sl - 2.0 * cl)
    v -= wr * cd * big_l
    v += 2.0 * ld * lh * big_l
    depth = ft if flange else min(dims.get("Md", bh), bh)
    v -= 4.0 * math.pi * (independent_minor(dims["M"]) / 2.0) ** 2 * depth
    v += 2.0 * math.pi * (NIPPLE_R * w) ** 2 * (NIPPLE_H * w)   # штуцер смазки: выступы с двух торцов
    return v


RAIL_CASES = (("hiwin-hgr-rail", "HGR15", 140), ("hiwin-hgr-rail", "HGR35", 1000),
              ("hiwin-mgn-rail", "MGN7", 100), ("hiwin-mgn-rail", "MGN15", 333))
BLOCK_CASES = (("hiwin-hgh-block", "HGH15CA"), ("hiwin-hgh-block", "HGH35HA"),
               ("hiwin-hgw-block", "HGW20CC"), ("hiwin-mgn-block", "MGN7C"), ("hiwin-mgn-block", "MGN15H"))


class LinearGuideCatalogTests(unittest.TestCase):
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
        expected = {"hiwin-hgr-rail": 5, "hiwin-mgn-rail": 4, "hiwin-hgh-block": 9,
                    "hiwin-hgw-block": 9, "hiwin-mgn-block": 8}
        for std_id, count in expected.items():
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual(len(std.sizes), count)
                self.assertEqual((std.category, std.subcategory, std.section), ("transmission", "linear", "other"))
                self.assertFalse(std.verified)
                self.assertTrue(std.source.strip())

    def test_numbers_shapes_and_names(self):
        cases = {
            "hiwin-hgr-rail": ("HIWIN HGR", "Рельс", "linear_rail"),
            "hiwin-mgn-rail": ("HIWIN MGN", "Рельс", "linear_rail"),
            "hiwin-hgh-block": ("HIWIN HGH", "Каретка", "linear_block"),
            "hiwin-hgw-block": ("HIWIN HGW", "Каретка", "linear_block"),
            "hiwin-mgn-block": ("HIWIN MGN", "Каретка", "linear_block"),
        }
        for std_id, (number, kind, shape) in cases.items():
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual((std.number, std.kind_name, std.shape), (number, kind, shape))
        self.assertEqual(self.catalog.standards["hiwin-hgr-rail"].names("HGR15", 500).file_stem,
                         "Рельс HIWIN HGR - HGR15 x 500")
        self.assertEqual(self.catalog.standards["hiwin-hgh-block"].names("HGH15CA").file_stem,
                         "Каретка HIWIN HGH - HGH15CA")

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        rail = SHAPES["linear_rail"]
        self.assertTrue(rail.has_length)
        self.assertEqual(rail.threaded, "")
        self.assertEqual(rail.required, ("WR", "HR", "D", "h", "d", "P", "E"))
        block = SHAPES["linear_block"]
        self.assertFalse(block.has_length)
        self.assertEqual(block.threaded, "")
        self.assertEqual(block.required, ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"))

    def test_checks_accept_every_row_and_offered_length(self):
        rail = self.catalog.standards["hiwin-hgr-rail"]
        for size in rail.size_labels:
            for length in rail.lengths_for(size):
                with self.subTest(standard=rail.id, size=size, length=length):
                    rail.shape_obj.check(rail.dims(size), length)
        mgn = self.catalog.standards["hiwin-mgn-rail"]
        for size in mgn.size_labels:
            for length in (mgn.lengths_for(size)[0], mgn.lengths_for(size)[-1], mgn.length_range(size)[0]):
                with self.subTest(standard=mgn.id, size=size, length=length):
                    mgn.shape_obj.check(mgn.dims(size), length)
        for std_id in ("hiwin-hgh-block", "hiwin-hgw-block", "hiwin-mgn-block"):
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                with self.subTest(standard=std_id, size=size):
                    std.shape_obj.check(std.dims(size), None)

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        rail = dict(WR=15, HR=15, D=7.5, h=5.3, d=4.5, P=60, E=20)
        block = dict(W=34, H=28, H1=4.3, L=61.4, B=26, C=26, WR=15, HR=15, M=4, Md=5)
        bad = [
            ("linear_rail", rail, 39.9), ("linear_rail", rail, None),
            ("linear_rail", dict(rail, D=4.5), 500), ("linear_rail", dict(rail, D=16), 500),
            ("linear_rail", dict(rail, h=15), 500), ("linear_rail", dict(rail, P=7), 500),
            ("linear_rail", dict(rail, E=3), 500), ("linear_rail", dict(rail, d=8), 500),
            ("linear_block", dict(block, HR=28), None),
            ("linear_block", dict(block, HR=4), None), ("linear_block", dict(block, W=15), None),
            ("linear_block", dict(block, B=33), None), ("linear_block", dict(block, C=61), None),
            ("linear_block", dict(block, B=18), None), ("linear_block", dict(block, M=0), None),
        ]
        for shape_id, dims, length in bad:
            with self.subTest(shape=shape_id, dims=dims, length=length):
                with self.assertRaises(ShapeError) as raised:
                    SHAPES[shape_id].check(dims, length)
                self.assertRegex(str(raised.exception), "[А-Яа-я]")

    def test_rail_volume_matches_independent_prism_and_cylinders(self):
        for std_id, size, length in RAIL_CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, length)
            got = independent_rail_volume(dims, length)
            with self.subTest(standard=std_id, size=size, length=length):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-12)
                self.assertEqual(len(rail_holes(dims, length)),
                                 int(math.floor((length - 2 * dims["E"]) / dims["P"])) + 1)

    def test_block_volume_matches_independent_box_and_holes(self):
        for std_id, size in BLOCK_CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = independent_block_volume(dims)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-12)

    def test_hgw_holes_are_deeper_than_hgh_and_reach_through(self):
        from mkga_components.shapes import SHAPES
        hgh = self.catalog.standards["hiwin-hgh-block"].dims("HGH20CA")
        hgw = self.catalog.standards["hiwin-hgw-block"].dims("HGW20CC")
        self.assertLess(hgh["Md"], hgh["H"] - hgh["H1"])
        self.assertNotIn("Md", hgw)
        # у HGW нет Md: отверстия на всю толщину фланца ft; объём сверяется с независимым расчётом
        self.assertAlmostEqual(SHAPES["linear_block"].volume(hgw, None),
                               independent_block_volume(hgw), delta=1e-9)
        # фланцевая каретка шире обычной при той же ширине рельса
        self.assertGreater(hgw["W"], hgh["W"])

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                lengths = [None] if not std.has_length else [std.lengths_for(size)[0], std.lengths_for(size)[-1]]
                for length in lengths:
                    with self.subTest(standard=std_id, size=size, length=length):
                        d = drawing.draw(std.shape, dims, length)
                        self.assertTrue(d.prims)
                        self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                        ET.fromstring(drawing.to_svg(d))
                        rows = drawing.legend(std.shape, dims, length)
                        self.assertTrue(rows)
                        self.assertTrue(all(value for _letter, _meaning, value in rows))
                        self.assertTrue(all(len(meaning) <= 28 for _letter, meaning, _value in rows))
                        letters = {letter for letter, _meaning, _value in rows}
                        for letter in std.shape_obj.required:
                            self.assertIn(letter, letters)

    def test_dimension_labels_show_table_values(self):
        from mkga_components import drawing
        rail = self.catalog.standards["hiwin-hgr-rail"]
        texts = [p.text for p in drawing.draw("linear_rail", rail.dims("HGR20"), 500).prims
                 if isinstance(p, drawing.Text)]
        self.assertIn("WR 20", texts)
        self.assertIn("HR 17,5", texts)
        self.assertIn("l 500", texts)
        block = self.catalog.standards["hiwin-hgh-block"]
        texts = [p.text for p in drawing.draw("linear_block", block.dims("HGH20CA"), None).prims
                 if isinstance(p, drawing.Text)]
        self.assertIn("W 44", texts)
        self.assertIn("H 30", texts)
        self.assertIn("H1 4,6", texts)


class LinearGuideBuilderTests(unittest.TestCase):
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

    def test_every_rail_and_block_builds_on_the_fake_with_expected_names(self):
        from mkga_components.builder import Request, create_part
        for std_id in ("hiwin-hgr-rail", "hiwin-mgn-rail"):
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                length = 500
                folder = self.folder / f"{std_id}-{size}"
                folder.mkdir()
                with self.subTest(standard=std_id, size=size, length=length):
                    r = create_part(self.ctx, Request(std, size, length, folder, open_after=False))
                    names = std.names(size, length)
                    self.assertTrue(r.path.is_file())
                    self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                    self.assertEqual(r.title, names.title)
                    self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), length))
        for std_id in ("hiwin-hgh-block", "hiwin-hgw-block", "hiwin-mgn-block"):
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                folder = self.folder / f"{std_id}-{size}"
                folder.mkdir()
                with self.subTest(standard=std_id, size=size):
                    r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                    names = std.names(size, None)
                    self.assertTrue(r.path.is_file())
                    self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                    self.assertEqual(r.title, names.title)
                    self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))

    def test_no_thread_is_built_on_the_fake(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        seen = []
        original_close = Part.close

        def spy(self_):
            seen.append(sum(1 for item in self_.top.created if item.kind == "thread"))
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            create_part(self.ctx, Request(self.catalog.standards["hiwin-hgh-block"], "HGH15CA", None,
                                          self.folder, open_after=False))
            create_part(self.ctx, Request(self.catalog.standards["hiwin-hgr-rail"], "HGR15", 500,
                                          self.folder, open_after=False))
        self.assertEqual(seen, [0, 0])


if __name__ == "__main__":
    unittest.main()
