"""Проверки форм пневмофитингов C07 без КОМПАС: контрактные размеры, точный объём, чертёж и сборка на фейке.

Объём каждой формы сверяется с независимым расчётом методом Монте-Карло (фиксированное зерно, 1 млн точек,
допуск 1 %): тест не повторяет формулу модуля. Деталь строится на фейковом КОМПАСе через builder.create_part
по временным стандартам, поэтому тест не зависит от таблиц каталога, которые пишут другие задачи.
"""

import json
import math
import random
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]


# Временные стандарты: по одной строке на каждую форму (у соединителя ещё переход 8-6 с t2 и ins2).
STANDARDS = [
    {
        "id": "test-fit-male", "category": "pneumatics", "subcategory": "straight",
        "number": "TEST KQ2H", "kind_name": "Штуцер",
        "full_name": "Фитинг цанговый прямой с наружной резьбой", "section": "other",
        "shape": "fit_male_straight", "source": "тест формы C07", "verified": False,
        "sizes": {
            "6 G1/8": {"t": 6, "D": 12, "ins": 8, "L": 25, "th": 9.728, "tl": 7, "s": 14, "hk": 5},
            # глубокое SMC-гнездо (M) заходит в шестигранник: ins > top - hk/2, но ins < L - tl
            "4 M5": {"t": 4, "D": 7.7, "ins": 13.3, "L": 17.7, "th": 5, "tl": 3, "s": 8, "hk": 2.8},
        },
    },
    {
        "id": "test-fit-union", "category": "pneumatics", "subcategory": "union",
        "number": "TEST KQ2H", "kind_name": "Соединитель",
        "full_name": "Соединитель прямой труба-труба", "section": "other",
        "shape": "fit_union_straight", "source": "тест формы C07", "verified": False,
        "sizes": {
            "8": {"t": 8, "D": 14, "ins": 9, "L": 25},
            "8-6": {"t": 8, "D": 14, "ins": 9, "L": 25, "t2": 6, "ins2": 8},
        },
    },
    {
        "id": "test-fit-bulkhead", "category": "pneumatics", "subcategory": "bulkhead",
        "number": "TEST KQ2E", "kind_name": "Соединитель",
        "full_name": "Соединитель проходной с наружной резьбой", "section": "other",
        "shape": "fit_bulkhead", "source": "тест формы C07", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "ins": 8, "L": 40, "T": 9.728, "tl": 8}},
    },
    {
        "id": "test-fit-y", "category": "pneumatics", "subcategory": "y",
        "number": "TEST KQ2U", "kind_name": "Соединитель",
        "full_name": "Y-образный соединитель push-in", "section": "other",
        "shape": "fit_y_union", "source": "тест формы C07", "verified": False,
        "sizes": {
            "6": {"t": 6, "D": 12, "ins": 8, "L": 35, "p": 14, "h": 12},
            # p < D: выходные цилиндры пересекаются (p = 10 < 2r = 12), гнёзда не касаются (p > t = 6)
            "8": {"t": 8, "D": 14, "ins": 9, "L": 35, "p": 12, "h": 13},
            # переходные выходы: r2 = t2/2, глубина ins2, вход остаётся t/ins
            "6-4": {"t": 6, "D": 12, "ins": 8, "L": 35, "p": 14, "h": 12, "t2": 4, "ins2": 7},
        },
    },
]

CASES = (
    ("test-fit-male", "6 G1/8", 101),
    ("test-fit-union", "8", 202),
    ("test-fit-union", "8-6", 203),
    ("test-fit-bulkhead", "6 G1/8", 304),
    ("test-fit-y", "6", 405),
    ("test-fit-male", "4 M5", 106),
    ("test-fit-y", "8", 407),
    ("test-fit-y", "6-4", 408),
)


def make_catalog(tmp: Path):
    """Свой каталог без файлов data/: пустой встроенный каталог и временные пользовательские стандарты."""
    from mkga_components.catalog import load_catalog
    builtin = tmp / "builtin"
    (builtin / "standards").mkdir(parents=True)
    (builtin / "categories.json").write_text("[{\"id\": \"pneumatics\", \"name\": \"Пневматика\"}]", encoding="utf-8")
    user = tmp / "user"
    user.mkdir()
    for data in STANDARDS:
        (user / f"{data['id']}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return load_catalog(builtin, user)


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


# --- независимый объём: Монте-Карло по той же геометрии, но без формул модуля -------------------------
_COS30 = math.cos(math.radians(30.0))


def _in_hexagon(x: float, z: float, across_flats: float) -> bool:
    """Точка внутри шестигранника «под ключ» (вершины на оси X, как у regular_polygon)."""
    half = across_flats / 2.0
    return (abs(_COS30 * x + 0.5 * z) <= half and abs(z) <= half and abs(-_COS30 * x + 0.5 * z) <= half)


def _inside(shape_id: str, dims, x: float, y: float, z: float) -> bool:
    if shape_id == "fit_male_straight":
        t, D, ins, L, th, tl, s, hk = (dims[k] for k in ("t", "D", "ins", "L", "th", "tl", "s", "hk"))
        top, bottom = L - tl - hk / 2.0, -hk / 2.0 - tl
        r2, th2, a2 = (D / 2.0) ** 2, (th / 2.0) ** 2, (t / 2.0) ** 2
        if not bottom <= y <= top:
            return False
        if bottom <= y <= -hk / 2.0:
            inside = x * x + z * z <= th2
        elif -hk / 2.0 <= y <= hk / 2.0:
            inside = _in_hexagon(x, z, s)
        else:
            inside = x * x + z * z <= r2
        return inside and not (y >= top - ins and x * x + z * z <= a2)

    if shape_id == "fit_union_straight":
        t, D, ins, L = (dims[k] for k in ("t", "D", "ins", "L"))
        t2, ins2 = dims.get("t2", t), dims.get("ins2", ins)
        if not -L <= y <= 0.0 or x * x + z * z > (D / 2.0) ** 2:
            return False
        if y >= -ins and x * x + z * z <= (t / 2.0) ** 2:
            return False
        return not (y <= -L + ins2 and x * x + z * z <= (t2 / 2.0) ** 2)

    if shape_id == "fit_bulkhead":
        t, D, ins, L, T, tl = (dims[k] for k in ("t", "D", "ins", "L", "T", "tl"))
        e = (L - tl) / 2.0
        middle_bottom = -e - tl
        if not -L <= y <= 0.0:
            return False
        if -L <= y <= middle_bottom:
            inside = x * x + z * z <= (D / 2.0) ** 2
        elif middle_bottom < y <= -e:
            inside = x * x + z * z <= (T / 2.0) ** 2
        else:
            inside = x * x + z * z <= (D / 2.0) ** 2
        a2 = (t / 2.0) ** 2
        if inside and y >= -ins and x * x + z * z <= a2:
            return False
        return inside and not (y <= -L + ins and x * x + z * z <= a2)

    if shape_id == "fit_y_union":
        t, D, ins, L, p, h = (dims[k] for k in ("t", "D", "ins", "L", "p", "h"))
        t2, ins2 = dims.get("t2", t), dims.get("ins2", ins)
        r2, a2, a22 = (D / 2.0) ** 2, (t / 2.0) ** 2, (t2 / 2.0) ** 2
        inside = False
        if -h <= y <= 0.0:
            inside = ((x - p / 2.0) ** 2 + z * z <= r2) or ((x + p / 2.0) ** 2 + z * z <= r2)
        elif -L <= y <= -h:
            inside = x * x + z * z <= r2
        if not inside:
            return False
        if -h <= y <= 0.0 and y >= -ins2:
            if ((x - p / 2.0) ** 2 + z * z <= a22) or ((x + p / 2.0) ** 2 + z * z <= a22):
                return False
        return not (y <= -L + ins and x * x + z * z <= a2)

    raise KeyError(shape_id)


def _monte_carlo(shape_id: str, dims, seed: int, n: int = 1_000_000) -> float:
    """Объём детали случайными точками в габаритном параллелепипеде (независимо от формулы формы)."""
    if shape_id == "fit_male_straight":
        s = dims["s"]
        r_max = max(s / math.sqrt(3.0), dims["D"] / 2.0, dims["th"] / 2.0)
        x0, x1, z0, z1 = -r_max, r_max, -r_max, r_max
        y0, y1 = -dims["hk"] / 2.0 - dims["tl"], dims["L"] - dims["tl"] - dims["hk"] / 2.0
    elif shape_id == "fit_union_straight":
        r_max = max(dims["D"] / 2.0, dims["t"] / 2.0, dims.get("t2", dims["t"]) / 2.0)
        x0, x1, z0, z1 = -r_max, r_max, -r_max, r_max
        y0, y1 = -dims["L"], 0.0
    elif shape_id == "fit_bulkhead":
        r_max = max(dims["D"] / 2.0, dims["T"] / 2.0, dims["t"] / 2.0)
        x0, x1, z0, z1 = -r_max, r_max, -r_max, r_max
        y0, y1 = -dims["L"], 0.0
    elif shape_id == "fit_y_union":
        r_max = max(dims["D"] / 2.0, dims["t"] / 2.0)
        x0, x1 = -dims["p"] / 2.0 - r_max, dims["p"] / 2.0 + r_max
        z0, z1 = -r_max, r_max
        y0, y1 = -dims["L"], 0.0
    else:
        raise KeyError(shape_id)
    rng = random.Random(seed)
    hits = 0
    for _ in range(n):
        x = rng.uniform(x0, x1)
        y = rng.uniform(y0, y1)
        z = rng.uniform(z0, z1)
        if _inside(shape_id, dims, x, y, z):
            hits += 1
    return (x1 - x0) * (y1 - y0) * (z1 - z0) * hits / n


class FitShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_catalog_rows_load_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        for std_id, size, _seed in CASES:
            std = self.catalog.standards[std_id]
            self.assertIn(size, std.sizes)

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "fit_male_straight": ("external", ("t", "D", "ins", "L", "th", "tl", "s", "hk")),
            "fit_union_straight": ("", ("t", "D", "ins", "L")),
            "fit_bulkhead": ("external", ("t", "D", "ins", "L", "T", "tl")),
            "fit_y_union": ("", ("t", "D", "ins", "L", "p", "h")),
        }
        for shape_id, (threaded, required) in expected.items():
            shape = SHAPES[shape_id]
            self.assertFalse(shape.has_length, shape_id)
            self.assertEqual(shape.threaded, threaded, shape_id)
            self.assertEqual(shape.required, required, shape_id)

    def test_checks_accept_the_realistic_rows(self):
        for std_id, size, _seed in CASES:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                std.shape_obj.check(std.dims(size), None)

    def test_checks_reject_impossible_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        male = dict(t=6, D=12, ins=8, L=25, th=9.728, tl=7, s=14, hk=5)
        union = dict(t=8, D=14, ins=9, L=25)
        bulkhead = dict(t=6, D=12, ins=8, L=40, T=9.728, tl=8)
        y = dict(t=6, D=12, ins=8, L=35, p=14, h=12)
        y_reducer = dict(y, t2=4, ins2=7)
        bad = [
            ("fit_male_straight", dict(male, th=14)),
            ("fit_male_straight", dict(male, t=12)),
            ("fit_male_straight", dict(male, t=6, th=5, s=6)),       # гнездо шире шестигранника
            ("fit_male_straight", dict(male, ins=18)),
            ("fit_union_straight", dict(union, ins=12.5)),
            ("fit_union_straight", dict(union, ins2=16)),
            ("fit_bulkhead", dict(bulkhead, tl=40)),
            ("fit_bulkhead", dict(bulkhead, ins=20)),
            ("fit_bulkhead", dict(bulkhead, t=10)),
            ("fit_y_union", dict(y, p=6)),
            ("fit_y_union", dict(y_reducer, p=4)),
            ("fit_y_union", dict(y, t2=10, ins2=7, p=10)),          # p <= t2 при p > t
            ("fit_y_union", dict(y_reducer, ins2=12)),
            ("fit_y_union", dict(y, ins=12)),
            ("fit_y_union", dict(y, ins=23)),
            ("fit_y_union", dict(y, t=12)),
            ("fit_y_union", dict(y_reducer, t2=12)),
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volumes_match_independent_monte_carlo(self):
        for std_id, size, seed in CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = _monte_carlo(std.shape, dims, seed)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 0.01)

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std_id, size, _seed in CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            with self.subTest(standard=std_id, size=size):
                d = drawing.draw(std.shape, dims, None)
                self.assertTrue(d.prims)
                self.assertTrue(d.width > 0 and d.height > 0 and all(math.isfinite(v) for v in d.bounds))
                ET.fromstring(drawing.to_svg(d))
                rows = drawing.legend(std.shape, dims, None)
                self.assertTrue(rows)
                self.assertTrue(all(value for _letter, _meaning, value in rows))
                letters = {letter for letter, _meaning, _value in rows}
                for letter in std.shape_obj.required:
                    self.assertIn(letter, letters)


    def test_optional_y_reducer_uses_its_own_diameter_and_depth(self):
        from mkga_components import drawing
        std = self.catalog.standards["test-fit-y"]
        plain, reducer = std.dims("6"), std.dims("6-4")
        letters = lambda dims: {letter for letter, _meaning, _value in drawing.legend("fit_y_union", dims, None)}
        self.assertNotIn("t2", letters(plain))
        self.assertNotIn("ins2", letters(plain))
        self.assertTrue({"t2", "ins2"} <= letters(reducer))
        texts = lambda dims: [p.text for p in drawing.draw("fit_y_union", dims, None).prims
                              if isinstance(p, drawing.Text)]
        self.assertIn("t2 4", texts(reducer))
        self.assertIn("ins2 7", texts(reducer))
        self.assertNotIn("t2 4", texts(plain))


class FitBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.catalog = make_catalog(self.tmp)
        # у фейка нет точного расчёта массы: объём «совпадает», проверяются построение, имена, файл и резьба
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_every_shape_builds_on_the_fake_with_expected_names_and_threads(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        threads_seen: list[int] = []
        original_close = Part.close

        def spy(self_):
            threads_seen.append(sum(1 for item in self_.top.created if item.kind == "thread"))
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            for std_id, size, _seed in CASES:
                std = self.catalog.standards[std_id]
                folder = self.folder / std_id
                folder.mkdir(exist_ok=True)
                with self.subTest(standard=std_id, size=size):
                    r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertEqual(r.path.name, f"{std.names(size).file_stem}.m3d")
                    self.assertEqual(r.title, std.names(size).title)
                    self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))

        # резьба только у штуцера и проходного соединителя: по одному условному изображению
        self.assertEqual(threads_seen, [1, 0, 0, 1, 0, 1, 0, 0])

    def test_optional_second_socket_changes_the_volume(self):
        std = self.catalog.standards["test-fit-union"]
        plain = std.shape_obj.volume(std.dims("8"), None)
        transition = std.shape_obj.volume(std.dims("8-6"), None)
        self.assertGreater(transition, plain)       # нижнее гнездо 6 мм на 8 мм: меньше вырезано
        self.assertGreater(transition, 0.0)


if __name__ == "__main__":
    unittest.main()
