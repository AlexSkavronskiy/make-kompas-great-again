"""Проверки форм линейных подшипников SAMICK LM/LMF и вала SF без КОМПАС.

Формы лежат в `mkga_components/shape_linear_bushing.py`. Пока оркестратор не добавил модуль в
`shapes.EXTRA_MODULES`, тест регистрирует его сам (как `shapes._load_extra`), затем загружает каталог из
временной папки с копиями трёх файлов задания. Объём сверяется независимым расчётом через цилиндры.
Живая проверка: `tests/test_live_shape_linear_bushing.py`.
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
DATA_FILES = ("samick-lm-bushing.json", "samick-lmf-flange.json", "samick-sf-shaft.json")
STANDARD_IDS = ("samick-lm-bushing", "samick-lmf-flange", "samick-sf-shaft")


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
    module = importlib.import_module("mkga_components.shape_linear_bushing")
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


# --- независимый объём: сумма и разность цилиндров ----------------------------------------------------------
def _cylinder(diameter: float, height: float) -> float:
    return math.pi * (diameter / 2.0) ** 2 * height


def _independent_volume(shape: str, dims, length=None) -> float:
    if shape == "linear_bushing":
        d, D, L = dims["d"], dims["D"], dims["L"]
        r_out, r_in = D / 2.0, d / 2.0
        # условные размеры формы (другой способ счёта — сумма и разность цилиндров, а не теорема Паппа)
        e, s, g, W = 0.5, 1.0, 0.02 * D, max(1.0, 0.03 * D)
        rs, rg = r_out - e, r_out - g
        tube = _cylinder(D, L) - _cylinder(d, L)
        seals = 2.0 * (_cylinder(D, s) - _cylinder(2.0 * rs, s))        # снятые уступы уплотнений на торцах
        grooves = 2.0 * (_cylinder(D, W) - _cylinder(2.0 * rg, W))      # снятые канавки под стопорные кольца
        return tube - seals - grooves
    if shape == "linear_bushing_flange":
        tube = _cylinder(dims["D"], dims["L"]) - _cylinder(dims["d"], dims["L"])
        ring = _cylinder(dims["D1"], dims["H"]) - _cylinder(dims["D"], dims["H"])
        holes = 4.0 * _cylinder(dims["d1"], dims["H"])
        return tube + ring - holes
    if shape == "shaft_round":
        return _cylinder(dims["d"], float(length))
    raise KeyError(shape)


CASES = (
    ("samick-lm-bushing", "LM8UU", None),
    ("samick-lm-bushing", "LM80UU", None),
    ("samick-lmf-flange", "LMF8UU", None),
    ("samick-lmf-flange", "LMF80UU", None),
    ("samick-sf-shaft", "SF8", 500),
    ("samick-sf-shaft", "SF50", 1000),
)


class LinearCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.catalog = make_catalog(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_three_tables_load_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        expected = {
            "samick-lm-bushing": ("SAMICK LM", "linear_bushing", "linear_bushing", 28),
            "samick-lmf-flange": ("SAMICK LMF", "linear_bushing_flange", "linear_bushing_flange", 27),
            "samick-sf-shaft": ("SAMICK SF", "shaft_round", "shaft_round", 15),
        }
        for std_id, (number, shape, _title, count) in expected.items():
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id):
                self.assertEqual(std.category, "transmission")
                self.assertEqual(std.subcategory, "linear")
                self.assertEqual(std.section, "other")
                self.assertEqual(std.number, number)
                self.assertEqual(std.shape, shape)
                self.assertEqual(len(std.sizes), count)
                self.assertFalse(std.verified)
                self.assertTrue(std.source.strip())
                self.assertTrue(std.notes.strip())

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "linear_bushing": (False, "", ("d", "D", "L")),
            "linear_bushing_flange": (False, "", ("d", "D", "L", "D1", "H", "PCD", "d1")),
            "shaft_round": (True, "", ("d",)),
        }
        for shape_id, (has_length, threaded, required) in expected.items():
            shape = SHAPES[shape_id]
            with self.subTest(shape=shape_id):
                self.assertEqual(shape.has_length, has_length)
                self.assertEqual(shape.threaded, threaded)
                self.assertEqual(shape.required, required)

    def test_checks_accept_every_row_and_offered_length(self):
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                if std.has_length:
                    lengths = std.lengths_for(size)
                    self.assertTrue(lengths, size)
                    for length in lengths:
                        with self.subTest(standard=std_id, size=size, length=length):
                            std.shape_obj.check(dims, length)
                            self.assertGreater(std.shape_obj.volume(dims, length), 0.0)
                else:
                    with self.subTest(standard=std_id, size=size):
                        std.shape_obj.check(dims, None)
                        self.assertGreater(std.shape_obj.volume(dims, None), 0.0)

    def test_checks_reject_impossible_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        bushing = dict(d=8, D=15, L=24)
        flange = dict(d=8, D=15, L=24, D1=32, H=5, PCD=24, d1=3.4)
        shaft = dict(d=8)
        bad = [
            ("linear_bushing", dict(bushing, d=15)),
            ("linear_bushing", dict(bushing, D=0)),
            ("linear_bushing", dict(bushing, L=-1)),
            ("linear_bushing", dict(bushing, L=2)),
            ("linear_bushing", dict(d=8, D=15)),
            ("linear_bushing_flange", dict(flange, D1=15)),
            ("linear_bushing_flange", dict(flange, H=24)),
            ("linear_bushing_flange", dict(flange, PCD=29)),
            ("linear_bushing_flange", dict(flange, PCD=10)),
            ("linear_bushing_flange", dict(flange, d1=0)),
            ("shaft_round", dict(d=0)),
            ("shaft_round", dict(d=8)),
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")
        SHAPES["shaft_round"].check(shaft, 500)
        for length in (None, 0, -5):
            with self.subTest(length=length), self.assertRaises(ShapeError):
                SHAPES["shaft_round"].check(shaft, length)

    def test_volumes_match_independent_cylinder_sums(self):
        for std_id, size, length in CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = _independent_volume(std.shape, dims, length)
            got = std.shape_obj.volume(dims, length)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 1e-9)

    def test_shaft_mass_per_metre_matches_the_source(self):
        """pi·d²/4·7,85 должна совпадать с массой кг/м источника; печатаем отношения."""
        std = self.catalog.standards["samick-sf-shaft"]
        ratios = []
        for size in std.size_labels:
            dims = std.dims(size)
            calculated = math.pi * dims["d"] ** 2 / 4.0 * 7.85 / 1000.0
            ratio = dims["mass_kg_m"] / calculated
            ratios.append(f"{size} {ratio:.4f}")
            with self.subTest(size=size):
                if size == "SF5":
                    # в источнике 0,16 кг/м, а цилиндр 5 мм даёт 0,1541: расхождение 3,8 % (округление источника)
                    self.assertLess(abs(ratio - 1.0), 0.04)
                else:
                    self.assertLess(abs(ratio - 1.0), 0.02)
        print("масса кг/м к расчёту pi*d^2/4*7,85: " + ", ".join(ratios))

    def test_shaft_free_length_uses_the_source_maxima(self):
        std = self.catalog.standards["samick-sf-shaft"]
        self.assertEqual(std.length_range("SF5"), (100.0, 500.0))
        self.assertEqual(std.length_range("SF10"), (100.0, 2000.0))
        self.assertEqual(std.length_range("SF16"), (100.0, 3000.0))
        self.assertTrue(std.length_ok("SF8", 123))
        self.assertFalse(std.length_ok("SF8", 99))
        self.assertFalse(std.length_ok("SF8", 501))

    def test_drawings_and_legends_work_for_every_row(self):
        from mkga_components import drawing
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                length = None
                if std.has_length:
                    lengths = std.lengths_for(size)
                    length = lengths[len(lengths) // 2]
                with self.subTest(standard=std_id, size=size):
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


class LinearBuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.catalog = make_catalog(self.tmp)
        # у фейка нет расчёта массы: объём «совпадает» всегда, остальное (имена, свойства, файл) проверяется
        patcher = mock.patch.object(Part, "verify_volume", lambda self_, expected, tol=1e-6: expected)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_every_type_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        for std_id in STANDARD_IDS:
            std = self.catalog.standards[std_id]
            folder = self.folder / std_id
            folder.mkdir()
            for size in std.size_labels:
                length = None
                if std.has_length:
                    lengths = std.lengths_for(size)
                    length = lengths[len(lengths) // 2]
                with self.subTest(standard=std_id, size=size):
                    r = create_part(self.ctx, Request(std, size, length, folder, open_after=False))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0.0)

    def test_names_titles_spec_section_and_mounting_holes(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        cases = [
            ("samick-lm-bushing", "LM8UU", None,
             "Подшипник линейный SAMICK LM - LM8UU.m3d",
             "Подшипник линейный SAMICK LM - LM8UU", 0),
            ("samick-lmf-flange", "LMF8UU", None,
             "Подшипник линейный фланцевый SAMICK LMF - LMF8UU.m3d",
             "Подшипник линейный фланцевый SAMICK LMF - LMF8UU", 4),
            ("samick-sf-shaft", "SF8", 500,
             "Вал линейный SAMICK SF - SF8 x 500.m3d",
             "Вал линейный цилиндрический SAMICK SF - SF8 x 500", 0),
        ]
        seen = []
        original_close = Part.close

        def spy(self_):
            seen.append((self_.doc, list(self_.top.created)))
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            results = []
            for std_id, size, length, _name, _title, _holes in cases:
                folder = self.folder / std_id
                folder.mkdir(exist_ok=True)
                results.append(create_part(self.ctx, Request(self.catalog.standards[std_id], size, length, folder,
                                                             open_after=False)))

        self.assertEqual(len(seen), len(cases))
        for result, (std_id, size, length, name, title, holes), (doc, created) in zip(results, cases, seen):
            with self.subTest(standard=std_id, size=size):
                self.assertEqual(result.path.name, name)
                self.assertEqual(result.title, title)
                self.assertEqual(doc.properties[5], title)                 # Наименование
                self.assertEqual(doc.spec_sections, [30])                  # прочие изделия (покупное)
                self.assertFalse(any(item.kind == "thread" for item in created))
                self.assertEqual(sum(1 for item in created if item.kind == "circle"), holes)

    def test_free_length_outside_presets_builds_on_the_fake(self):
        from mkga_components.builder import Request, create_part
        r = create_part(self.ctx, Request(self.catalog.standards["samick-sf-shaft"], "SF8", 123, self.folder,
                                          open_after=False))
        self.assertTrue(r.path.is_file())
        self.assertEqual(r.path.name, "Вал линейный SAMICK SF - SF8 x 123.m3d")


if __name__ == "__main__":
    unittest.main()
