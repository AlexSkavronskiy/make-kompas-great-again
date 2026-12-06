"""Тесты форм C07 «пневмофитинги: угольники, тройники, крестовины» без КОМПАСа.

Объём каждой формы сверяется с независимым расчётом методом Монте-Карло по записанным операциям построения
(tests/csg_eval.py), а не вызовом формулы формы. Таблицы стандартов пишутся во временную
папку, чтобы тест не зависел от файлов данных других исполнителей.
"""

import json
import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"
DATA = MOD_DIR / "data"

STANDARDS = {
    "test-fit-elbow-union": {
        "id": "test-fit-elbow-union", "category": "pneumatics", "subcategory": "elbow",
        "number": "SMC KQ2L", "kind_name": "Угольник", "full_name": "Угольник трубка-трубка",
        "section": "other", "shape": "fit_elbow_union", "source": "тест без источника", "verified": False,
        "sizes": {"6": {"t": 6, "D": 12, "ins": 10, "L": 20},
                  "8": {"t": 8, "D": 14, "ins": 12, "L": 25}},
    },
    "test-fit-tee-union": {
        "id": "test-fit-tee-union", "category": "pneumatics", "subcategory": "tee",
        "number": "SMC KQ2T", "kind_name": "Тройник", "full_name": "Тройник трубка-трубка",
        "section": "other", "shape": "fit_tee_union", "source": "тест без источника", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "ins": 10, "L": 20, "L2": 18},
                  "6": {"t": 6, "D": 12, "ins": 10, "L": 20},
                  # гнездо отвода своим диаметром/глубиной; ins2 ограничена L2 - t2
                  "6-4": {"t": 6, "D": 12, "ins": 10, "L": 20, "L2": 18,
                          "t2": 4, "ins2": 15}},
    },
    "test-fit-cross": {
        "id": "test-fit-cross", "category": "pneumatics", "subcategory": "cross",
        "number": "SMC KQ2U", "kind_name": "Крестовина", "full_name": "Крестовина трубка-трубка",
        "section": "other", "shape": "fit_cross", "source": "тест без источника", "verified": False,
        "sizes": {"6": {"t": 6, "D": 12, "ins": 8, "L": 20}},
    },
    "test-fit-elbow-male": {
        "id": "test-fit-elbow-male", "category": "pneumatics", "subcategory": "elbow",
        "number": "SMC KQ2L-M", "kind_name": "Угольник", "full_name": "Угольник с наружной резьбой",
        "section": "other", "shape": "fit_elbow_male", "source": "тест без источника", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "L1": 20, "L2": 25, "th": 9.728, "tl": 7, "s": 14, "hk": 5},
                  "4 M5": {"t": 4, "D": 10, "L1": 16, "L2": 20, "th": 5, "tl": 6, "s": 9, "hk": 4}},
    },
    "test-fit-tee-male": {
        "id": "test-fit-tee-male", "category": "pneumatics", "subcategory": "tee",
        "number": "SMC KQ2T-M", "kind_name": "Тройник", "full_name": "Тройник с наружной резьбой",
        "section": "other", "shape": "fit_tee_male", "source": "тест без источника", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "L1": 20, "L2": 25, "th": 9.728, "tl": 7, "s": 14, "hk": 5},
                  "4 M5": {"t": 4, "D": 10, "L1": 16, "L2": 20, "th": 5, "tl": 6, "s": 9, "hk": 4}},
    },
}

_TMP = None


def setUpModule():
    global _TMP
    sys.path.insert(0, str(MOD_DIR))
    # drawing загружается первым: он обходит EXTRA_MODULES и не должен попасть в незавершённый импорт формы.
    import mkga_components.drawing  # noqa: F401
    _TMP = tempfile.TemporaryDirectory()
    user = Path(_TMP.name) / "standards"
    user.mkdir()
    for name, data in STANDARDS.items():
        (user / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def tearDownModule():
    sys.path.remove(str(MOD_DIR))
    for name in [n for n in sys.modules if n.startswith("mkga_components")]:
        del sys.modules[name]
    if _TMP is not None:
        _TMP.cleanup()


def catalog():
    from mkga_components.catalog import load_catalog
    return load_catalog(DATA, Path(_TMP.name) / "standards")


def make_ctx(tmp: Path):
    from mkga.core.fake import make_fake_kompas
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    kompas = make_fake_kompas()
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", connect=lambda: kompas, mod_id="components",
                     backups=BackupStore(tmp / "store"))
    return ctx, kompas


# --- независимый расчёт объёма: Монте-Карло по геометрии ------------------------------------------------
def independent_volume(shape_id, dims, *, n=400_000, seed=1):
    """Объём методом Монте-Карло по записанным операциям построения (tests/csg_eval.py), без формул модуля."""
    from mkga_components.shapes import SHAPES
    from tests.csg_eval import record
    return record(SHAPES[shape_id], dims).volume(n, seed)


class ShapeTests(unittest.TestCase):
    def test_contract_metadata_legends_and_every_size_passes_check(self):
        from mkga_components import drawing
        from mkga_components.shapes import SHAPES
        c = catalog()
        keys = {
            "fit_elbow_union": {"t", "D", "ins", "L"},
            "fit_tee_union": {"t", "D", "ins", "L", "L2"},
            "fit_cross": {"t", "D", "ins", "L"},
            "fit_elbow_male": {"t", "D", "L1", "L2", "th", "tl", "s", "hk"},
            "fit_tee_male": {"t", "D", "L1", "L2", "th", "tl", "s", "hk"},
        }
        for std_id, data in STANDARDS.items():
            shape_id = data["shape"]
            std = c.standards[std_id]
            with self.subTest(shape=shape_id, size="metadata"):
                self.assertEqual(std.shape, shape_id)
                self.assertFalse(std.has_length)
                self.assertFalse(SHAPES[shape_id].has_length)
                self.assertEqual(SHAPES[shape_id].threaded, "external" if shape_id.endswith("_male") else "")
                self.assertTrue(keys[shape_id].issubset({key for _letter, _meaning, key in drawing.LEGENDS[shape_id]}))
            for size in std.size_labels:
                with self.subTest(shape=shape_id, size=size):
                    SHAPES[shape_id].check(std.dims(size), None)
                    self.assertGreater(SHAPES[shape_id].volume(std.dims(size), None), 0.0)

    def test_check_rejects_impossible_sizes(self):
        from mkga_components.shapes import SHAPES, ShapeError
        c = catalog()
        cases = {
            "test-fit-elbow-union": [{"t": 12}, {"L": 6}, {"ins": 0}],
            "test-fit-tee-union": [{"L2": 6}, {"L": 6}, {"D": 6}, {"t2": 12}, {"t2": 0}, {"ins2": 0}],
            "test-fit-cross": [{"t": 12}, {"ins": -1}],
            "test-fit-elbow-male": [{"th": 14}, {"L1": 6}, {"L2": 15}, {"D": 6}],
            "test-fit-tee-male": [{"th": 14}, {"L1": 6}, {"L2": 15}, {"t": 12}],
        }
        for std_id, changes in cases.items():
            std = c.standards[std_id]
            size = std.size_labels[0]
            good = std.dims(size)
            SHAPES[std.shape].check(good, None)
            for change in changes:
                with self.subTest(shape=std.shape, change=change), self.assertRaises(ShapeError):
                    SHAPES[std.shape].check(dict(good, **change), None)
            for key in SHAPES[std.shape].required:
                bad = dict(good)
                del bad[key]
                with self.subTest(shape=std.shape, missing=key), self.assertRaises(ShapeError):
                    SHAPES[std.shape].check(bad, None)

    def test_volume_matches_independent_monte_carlo(self):
        from mkga_components.shapes import SHAPES
        c = catalog()
        cases = [
            ("test-fit-elbow-union", "6"),
            ("test-fit-tee-union", "6 G1/8"),
            ("test-fit-tee-union", "6"),          # без L2: длина отвода равна L
            ("test-fit-tee-union", "6-4"),        # переходный отвод t2/ins2
            ("test-fit-cross", "6"),
            ("test-fit-elbow-male", "6 G1/8"),
            ("test-fit-tee-male", "6 G1/8"),
        ]
        for index, (std_id, size) in enumerate(cases):
            std = c.standards[std_id]
            dims = std.dims(size)
            with self.subTest(shape=std.shape, size=size):
                expected = independent_volume(std.shape, dims, seed=101 + index)
                got = SHAPES[std.shape].volume(dims, None)
                self.assertLess(abs(got - expected) / got, 0.01,
                                f"объём {got:.1f} мм³ не совпал с Монте-Карло {expected:.1f} мм³")


class DrawingTests(unittest.TestCase):
    def test_every_size_has_a_drawing_and_a_full_legend(self):
        from mkga_components import drawing
        c = catalog()
        for std_id in STANDARDS:
            std = c.standards[std_id]
            for size in std.size_labels:
                with self.subTest(shape=std.shape, size=size):
                    d = drawing.draw(std.shape, std.dims(size), None)
                    self.assertTrue(d.prims)
                    self.assertTrue(d.width > 0 and d.height > 0)
                    self.assertTrue(all(math.isfinite(v) for v in d.bounds))
                    ET.fromstring(drawing.to_svg(d))
                    rows = drawing.legend(std.shape, std.dims(size), None)
                    self.assertTrue(rows)
                    self.assertTrue(all(meaning and value for _letter, meaning, value in rows))

    def test_optional_l2_is_handled(self):
        from mkga_components import drawing
        std = catalog().standards["test-fit-tee-union"]
        with_l2 = std.dims("6 G1/8")
        without = std.dims("6")
        texts = lambda dims: [p.text for p in drawing.draw("fit_tee_union", dims, None).prims
                              if isinstance(p, drawing.Text)]
        self.assertIn("L2 18", texts(with_l2))
        self.assertIn("L2 20", texts(without))          # нет L2: отвод длиной L
        self.assertTrue(any(letter == "L2" for letter, _meaning, _value in drawing.legend("fit_tee_union", with_l2, None)))
        self.assertFalse(any(letter == "L2" for letter, _meaning, _value in drawing.legend("fit_tee_union", without, None)))


    def test_optional_reducer_branch_uses_its_own_diameter_and_depth(self):
        from mkga_components import drawing
        std = catalog().standards["test-fit-tee-union"]
        plain, reducer = std.dims("6 G1/8"), std.dims("6-4")
        letters = lambda dims: {letter for letter, _meaning, _value in drawing.legend("fit_tee_union", dims, None)}
        self.assertNotIn("t2", letters(plain))
        self.assertNotIn("ins2", letters(plain))
        self.assertTrue({"t2", "ins2"} <= letters(reducer))
        texts = lambda dims: [p.text for p in drawing.draw("fit_tee_union", dims, None).prims
                              if isinstance(p, drawing.Text)]
        self.assertIn("t2 4", texts(reducer))
        self.assertIn("ins2 14", texts(reducer))       # e2 = min(15, 18 - 4)
        self.assertNotIn("t2 4", texts(plain))


class BuilderTests(unittest.TestCase):
    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.c = catalog()

    def request(self, std_id, size):
        from mkga_components.builder import Request
        return Request(self.c.standards[std_id], size, None, self.folder, open_after=False)

    def test_every_size_builds_on_the_fake(self):
        from mkga_components.builder import create_part
        for std_id in STANDARDS:
            std = self.c.standards[std_id]
            for size in std.size_labels:
                with self.subTest(shape=std.shape, size=size):
                    r = create_part(self.ctx, self.request(std_id, size))
                    self.assertTrue(r.path.is_file())
                    self.assertGreater(r.expected_mm3, 0.0)

    def test_name_title_section_and_no_thread_for_union(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import create_part
        std = self.c.standards["test-fit-elbow-union"]
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["doc"] = self_.doc
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            r = create_part(self.ctx, self.request("test-fit-elbow-union", "6"))
        names = std.names("6")
        self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
        self.assertEqual(r.title, names.title)
        self.assertEqual(seen["doc"].properties[5], r.title)
        self.assertEqual(seen["doc"].spec_sections, [30])
        self.assertEqual(seen["threads"], [])

    def test_thread_sits_on_the_thread_cylinder_and_starts_at_its_end(self):
        from mkga.core.model3d import Part
        from mkga_components.builder import create_part
        original_close = Part.close
        for std_id in ("test-fit-elbow-male", "test-fit-tee-male"):
            std = self.c.standards[std_id]
            for size in std.size_labels:
                dims = std.dims(size)
                seen = {}

                def spy(self_):
                    seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
                    original_close(self_)

                with self.subTest(shape=std.shape, size=size), mock.patch.object(Part, "close", spy):
                    create_part(self.ctx, self.request(std_id, size))
                (thread,) = seen["threads"]
                self.assertAlmostEqual(thread.BaseObject.Radius, dims["th"] / 2.0, places=9)
                self.assertAlmostEqual(thread.Lenght, dims["tl"], places=9)
                self.assertAlmostEqual(thread.InitialBorder.point[1], -dims["hk"] / 2.0 - dims["tl"], places=9)


if __name__ == "__main__":
    unittest.main()
