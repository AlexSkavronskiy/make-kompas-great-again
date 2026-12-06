"""Проверки новых форм пневмофитингов C07 без КОМПАС: таблицы, размеры, точный объём, чертёж и сборка на фейке.

Формы `fit_y_male` и `fit_bulkhead_female` лежат в `shape_fit_extra.py`. Пока оркестратор не добавил модуль в
`shapes.EXTRA_MODULES`, тест регистрирует его сам (как это делает `shapes._load_extra`), затем загружает каталог.
Объём сверяется с независимым расчётом: Монте-Карло по записанным операциям построения (tests/csg_eval.py),
а не формулой модуля.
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
DATA_FILES = ("festo-qsy-male-y.json", "smc-kq2e-bulkhead-female.json")
STANDARD_IDS = ("festo-qsy-male-y", "smc-kq2e-bulkhead-female")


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
    module = importlib.import_module("mkga_components.shape_fit_extra")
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
    (builtin / "categories.json").write_text("[{\"id\": \"pneumatics\", \"name\": \"Пневматика\"}]", encoding="utf-8")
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


# --- независимый объём: интеграл площади сечения по y ---------------------------------------------------
def _independent_volume(shape_id: str, dims, n: int = 400_000, seed: int = 7) -> float:
    """Объём методом Монте-Карло по записанным операциям построения (tests/csg_eval.py), без формул модуля."""
    from mkga_components.shapes import SHAPES
    from tests.csg_eval import record
    return record(SHAPES[shape_id], dims).volume(n, seed)

CASES = (
    ("festo-qsy-male-y", "6 R1/8"),
    ("festo-qsy-male-y", "10 R3/8"),
    ("smc-kq2e-bulkhead-female", "6 Rc1/4"),
    ("smc-kq2e-bulkhead-female", "12 Rc1/2"),
)


class FitExtraTests(unittest.TestCase):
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
        expected = {"festo-qsy-male-y": 24, "smc-kq2e-bulkhead-female": 15}
        for std_id, count in expected.items():
            self.assertIn(std_id, self.catalog.standards)
            self.assertEqual(len(self.catalog.standards[std_id].sizes), count)

    def test_shapes_declare_the_contract_properties(self):
        from mkga_components.shapes import SHAPES
        expected = {
            "fit_y_male": ("external", ("t", "D", "p", "L", "th", "tl", "s", "hk")),
            "fit_bulkhead_female": ("internal", ("t", "L", "s", "hb", "T", "ins", "dh", "fl", "c")),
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

    def test_checks_reject_bad_sizes_with_russian_text(self):
        from mkga_components.shapes import SHAPES, ShapeError
        y = dict(t=6, D=12.5, p=12.5, L=41.3, th=9.728, tl=8, s=10, hk=3.5)
        bulk = dict(t=6, L=28.4, s=17, hb=14, T=14, ins=13.3, dh=11.445, fl=8.4, c=4.5)
        bad = [
            ("fit_y_male", dict(y, th=10)),
            ("fit_y_male", dict(y, t=12.5)),
            ("fit_y_male", dict(y, p=6)),
            ("fit_y_male", dict(y, p=0)),
            ("fit_y_male", dict(y, L=8 + 3.5)),
            ("fit_bulkhead_female", dict(bulk, T=17)),
            ("fit_bulkhead_female", dict(bulk, t=14)),
            ("fit_bulkhead_female", dict(bulk, dh=17)),
            ("fit_bulkhead_female", dict(bulk, c=6)),
            ("fit_bulkhead_female", dict(bulk, c=12)),
            ("fit_bulkhead_female", dict(bulk, ins=28.4 - 8.4)),
            ("fit_bulkhead_female", dict(bulk, ins=28.4 - 14)),
            ("fit_bulkhead_female", dict(bulk, fl=0)),
        ]
        for shape_id, dims in bad:
            with self.subTest(shape=shape_id, dims=dims), self.assertRaises(ShapeError) as ctx:
                SHAPES[shape_id].check(dims, None)
            self.assertRegex(str(ctx.exception), "[А-Яа-я]")

    def test_volumes_match_independent_integration(self):
        for std_id, size in CASES:
            std = self.catalog.standards[std_id]
            dims = std.dims(size)
            expected = std.shape_obj.volume(dims, None)
            got = _independent_volume(std.shape, dims)
            with self.subTest(standard=std_id, size=size):
                self.assertGreater(expected, 0.0)
                self.assertAlmostEqual(got, expected, delta=expected * 0.01)

    def test_y_volume_counts_overlapping_outlets(self):
        from mkga_components.shapes import SHAPES
        dims = dict(t=6, D=12.5, p=8, L=41.3, th=9.728, tl=8, s=10, hk=3.5)   # p < D: выходы пересекаются
        SHAPES["fit_y_male"].check(dims, None)
        expected = SHAPES["fit_y_male"].volume(dims, None)
        got = _independent_volume("fit_y_male", dims)
        self.assertAlmostEqual(got, expected, delta=expected * 0.01)

    def test_drawings_and_legends_work_for_every_row(self):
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


class FitExtraBuilderTests(unittest.TestCase):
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

    def test_every_shape_builds_on_the_fake_with_expected_names_and_threads(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import Request, create_part
        threads_seen: list[int] = []
        original_close = Part.close

        def spy(self_):
            threads_seen.append(sum(1 for item in self_.top.created if item.kind == "thread"))
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            for std_id, size in CASES:
                std = self.catalog.standards[std_id]
                folder = self.folder / std_id
                folder.mkdir(exist_ok=True)
                with self.subTest(standard=std_id, size=size):
                    r = create_part(self.ctx, Request(std, size, None, folder, open_after=False))
                    variant = std.variant_names[0] if std.variants else None
                    names = std.names(size, variant=variant)
                    self.assertTrue(r.path.is_file())
                    self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                    self.assertEqual(r.title, names.title)
                    self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(std.dims(size), None))

        # Y с наружной резьбой: одна условная резьба; проходной с внутренней: наружная T и отверстие dh
        self.assertEqual(threads_seen, [1, 1, 2, 2])


if __name__ == "__main__":
    unittest.main()
