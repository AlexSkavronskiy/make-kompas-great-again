"""Свои диаметры и длины в готовых стандартах: расчёт размеров, проверки, предупреждение. КОМПАС не нужен.

Живая проверка построения: tests/test_live_components.py (test_custom_*).
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

MOD = Path(__file__).resolve().parent.parent / "mods" / "components"
sys.path.insert(0, str(MOD))

from mkga_components.builder import BuildError, Request, create_part, plan  # noqa: E402
from mkga_components.catalog import coarse_pitch, load_catalog  # noqa: E402
from tests.test_ui import display_available  # noqa: E402

DATA = MOD / "data"


class CatalogCustomSizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = load_catalog(DATA)

    def test_coarse_pitch_follows_iso_261(self):
        for d, p in ((3, 0.5), (5, 0.8), (7, 1.0), (9, 1.25), (11, 1.5), (13, 1.75), (20, 2.5), (45, 4.5)):
            self.assertEqual(coarse_pitch(d), p, d)

    def test_accepts_table_and_custom_labels(self):
        std = self.c.standards["din-912"]
        self.assertEqual(std.accepts_size("M8"), "M8")
        self.assertEqual(std.accepts_size("m8"), "M8")                 # регистр буквы не важен
        self.assertEqual(std.accepts_size("M7"), "M7")
        self.assertEqual(std.accepts_size("7"), "M7")
        self.assertEqual(std.accepts_size("8"), "M8")                  # число совпало с таблицей: строка таблицы
        self.assertEqual(std.accepts_size("M2,5"), "M2.5")
        self.assertEqual(std.accepts_size("M6.5"), "M6.5")
        self.assertIsNone(std.accepts_size("M0.5"))                   # меньше половины наименьшего
        self.assertIsNone(std.accepts_size("M500"))                   # больше двух наибольших
        self.assertIsNone(std.accepts_size("абв"))
        self.assertIsNone(std.accepts_size(""))

    def test_interpolated_dims_lie_between_neighbours_and_use_iso_pitch(self):
        std = self.c.standards["din-912"]
        m6, m8, m7 = std.dims("M6"), std.dims("M8"), std.dims("M7")
        for key in ("dk", "k", "s", "t"):
            self.assertLessEqual(min(m6[key], m8[key]), m7[key], key)
            self.assertLessEqual(m7[key], max(m6[key], m8[key]), key)
        self.assertAlmostEqual(m7["dk"], (m6["dk"] + m8["dk"]) / 2, places=3)
        self.assertEqual(m7["d"], 7)
        self.assertEqual(m7["P"], 1.0)

    def test_extrapolation_beyond_the_table_stays_positive(self):
        std = self.c.standards["din-912"]
        big = std.dims("M70")                                         # больше M64
        self.assertTrue(all(v > 0 for v in big.values()))
        self.assertEqual(big["d"], 70)
        small = std.dims("M1.2")
        self.assertTrue(all(v > 0 for v in small.values()), small)

    def test_not_every_standard_supports_custom_diameter(self):
        self.assertTrue(self.c.standards["din-912"].supports_custom_diameter)
        self.assertTrue(self.c.standards["din-125-a"].supports_custom_diameter)       # шайба: диаметр d1
        self.assertFalse(self.c.standards["din-960"].supports_custom_diameter)        # мелкий шаг: метки «M8x1»
        self.assertFalse(self.c.standards["profile-20"].supports_custom_diameter)
        self.assertFalse(self.c.standards["standoff-hex-ff"].supports_custom_diameter)       # длина корпуса, а не ряд диаметров

    def test_lengths_for_a_custom_diameter_follow_the_nearest_row(self):
        std = self.c.standards["iso-7380-1"]
        self.assertEqual(std.lengths_for("M5")[0], 6)                 # короткие длины M5 есть в таблице
        near = std.lengths_for("M5.4")                                # ближайший M5
        self.assertEqual(near[0], 6)

    def test_iso_7380_1_m5_has_6_mm_and_all_commercial_lengths(self):
        std = self.c.standards["iso-7380-1"]
        lengths = std.lengths_for("M5")
        self.assertEqual((lengths[0], lengths[-1]), (6, 60))
        self.assertTrue({6, 8, 10, 12, 14, 16, 18, 20, 22, 25}.issubset(lengths))
        self.assertEqual(std.lengths_for("M3")[0], 5)

    def test_din_912_has_large_diameters_and_all_lengths(self):
        std = self.c.standards["din-912"]
        for size in ("M42", "M48", "M56", "M64"):
            self.assertIn(size, std.sizes)
        self.assertEqual(std.lengths_for("M64")[0], 90)
        self.assertEqual(std.lengths_for("M30")[-1], 300)


class BuilderCustomSizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = load_catalog(DATA)

    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        from tests.test_components import make_ctx
        self.ctx, self.kompas = make_ctx(self.folder)
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)

    def req(self, size, length, std="din-912", **kw):
        return Request(self.c.standards[std], size, length, self.folder, open_after=False, **kw)

    def test_standard_sizes_have_no_warnings(self):
        p = plan(self.req("M8", 25, allow_custom=True))
        self.assertEqual(p.nonstandard, ())
        self.assertEqual(p.size, "M8")

    def test_custom_length_needs_permission_and_gives_a_warning(self):
        with self.assertRaises(BuildError):
            plan(self.req("M8", 27))                                    # без разрешения: как раньше, ошибка
        p = plan(self.req("M8", 27, allow_custom=True))
        self.assertEqual(len(p.nonstandard), 1)
        self.assertIn("27", p.nonstandard[0])
        self.assertIn("M8 x 27", p.file_stem)

    def test_custom_diameter_gives_a_warning_and_is_named_normally(self):
        with self.assertRaises(BuildError):
            plan(self.req("M7", 25))
        p = plan(self.req("M7", 25, allow_custom=True))
        self.assertIn("M7", p.nonstandard[0])
        self.assertEqual(p.file_stem, "Винт DIN 912 - M7 x 25")        # имя по обычной схеме, предупреждение отдельно
        both = plan(self.req("M7", 27, allow_custom=True))
        self.assertEqual(len(both.nonstandard), 2)

    def test_absurd_values_are_still_rejected(self):
        for size, length in (("M7", 0), ("M7", -5), ("M8", 5000), ("M1000", 25)):
            with self.assertRaises(BuildError, msg=(size, length)):
                plan(self.req(size, length, allow_custom=True))

    def test_impossible_custom_geometry_is_rejected_with_the_shape_message(self):
        std = self.c.standards["din-912"]
        # очень короткий винт большого диаметра: длина короче глубины шестигранного углубления
        with self.assertRaises(BuildError):
            plan(self.req("M64", 5, allow_custom=True))

    def test_fake_build_of_a_custom_part_uses_interpolated_dimensions(self):
        r = create_part(self.ctx, self.req("M7", 27, allow_custom=True))
        std = self.c.standards["din-912"]
        self.assertAlmostEqual(r.expected_mm3, std.volume("M7", 27), places=6)
        self.assertTrue(r.path.name.startswith("Винт DIN 912 - M7 x 27"))

    def test_nut_and_washer_and_pin_support_custom_diameters(self):
        for std_id, size, length in (("din-934", "M7", None), ("din-125-a", "M7", None), ("iso-2338", "Ø7", 20)):
            p = plan(Request(self.c.standards[std_id], size, length, self.folder, open_after=False, allow_custom=True))
            self.assertTrue(p.nonstandard, std_id)


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class WindowCustomSizeTests(unittest.TestCase):
    def setUp(self):
        from mkga_components.ui import ComponentsWindow
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        (self.tmp / "parts").mkdir()
        from tests.test_components import make_ctx
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.ctx.settings.set("folder", str(self.tmp / "parts"))
        self.win = ComponentsWindow(self.ctx, load_catalog(DATA), version="t", user_dir=self.tmp / "u", builtin_dir=DATA)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.win.close()
        self.win = None
        import gc
        gc.collect()
        self._tmp.cleanup()

    def pump(self, n=5):
        for _ in range(n):
            self.win.root.update()
            time.sleep(0.01)

    def test_typing_a_custom_diameter_and_length_shows_a_warning_and_builds_the_request(self):
        w = self.win
        w._select_standard("din-912")
        self.assertEqual(w.length_hint_var.get(), "")                               # по таблице: без предупреждения
        w.size_var.set("M7")
        w._on_size_changed()
        self.assertIn("не стандартный размер", w.length_hint_var.get())
        self.assertIn("M7", w.length_hint_var.get())
        w.length_var.set("27")
        w._params_changed()
        self.assertIn("27", w.length_hint_var.get())
        req = w._request()
        self.assertEqual((req.size, req.length, req.allow_custom), ("M7", 27.0, True))
        self.assertEqual(w.file_var.get(), "Винт DIN 912 - M7 x 27")

    def test_unparsable_diameter_is_flagged_and_does_not_break_the_window(self):
        w = self.win
        w._select_standard("din-912")
        w.size_var.set("ква")
        w._on_size_changed()
        self.assertIn("введите", w.length_hint_var.get())
        self.assertIsNone(w._current_size())

    def test_create_asks_for_confirmation_of_a_nonstandard_size(self):
        w = self.win
        w._select_standard("din-912")
        w.size_var.set("M7")
        w._on_size_changed()
        w.length_var.set("27")
        w._params_changed()
        asked = []
        with mock.patch("mkga_components.ui.messagebox.askokcancel", side_effect=lambda *a, **k: asked.append(a) or False), \
                mock.patch.object(w, "run_in_background") as run:
            w._create()
        self.assertEqual(len(asked), 1)
        self.assertIn("не стандартный размер", asked[0][1])
        self.assertIn("M7", asked[0][1])
        run.assert_not_called()                                                     # отказ: деталь не создаётся
        with mock.patch("mkga_components.ui.messagebox.askokcancel", return_value=True), \
                mock.patch.object(w, "run_in_background") as run:
            w._create()
        run.assert_called_once()                                                    # согласие: создание запущено

    def test_standard_size_creates_without_any_question(self):
        w = self.win
        w._select_standard("din-912")
        with mock.patch("mkga_components.ui.messagebox.askokcancel") as ask, mock.patch.object(w, "run_in_background") as run:
            w._create()
        ask.assert_not_called()
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
