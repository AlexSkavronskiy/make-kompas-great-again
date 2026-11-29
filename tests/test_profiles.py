"""Тесты алюминиевого профиля с T-пазами: сечение (чистая математика), таблицы, имена, цвет, чертёж. КОМПАС не нужен.

Живая проверка построения, материала и цвета: tests/test_live_components.py (test_tslot_*).
"""

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

MOD = Path(__file__).resolve().parent.parent / "mods" / "components"
sys.path.insert(0, str(MOD))

from mkga_components import drawing, profile_section as ps, shapes  # noqa: E402
from mkga_components.builder import BuildError, Request, create_part, plan  # noqa: E402
from mkga_components.catalog import load_catalog, render_template, validate  # noqa: E402

DATA = MOD / "data"
PROFILES = ("profile-15", "profile-20", "profile-20v", "profile-30", "profile-40", "profile-45", "profile-50")
BASE = dict(p=20, nx=1, ny=1, rc=1.5, ow=7.4, od=0.6, sw=6.14, lip=2.0, cw=10.4, d1=3.8, bw=6.0, D=6.0, r1=1.0,
            r2=2.0, gw=1.0, gh=0.3, core_d=5.0, lobe_r=0.88, lobe_d=2.82, ch_off=2.4, ch_w=3.0, ch_h=3.0, ch_r=1.5)


def _closed(path):
    for i, seg in enumerate(path):
        nxt = path[(i + 1) % len(path)]
        if abs(seg.p1[0] - nxt.p0[0]) > 1e-9 or abs(seg.p1[1] - nxt.p0[1]) > 1e-9:
            return False
    return True


class SectionMathTests(unittest.TestCase):
    def test_contours_are_closed(self):
        sec = ps.section(BASE)
        self.assertTrue(_closed(sec.outer))
        for v in sec.voids:
            if not isinstance(v, ps.Circle):
                self.assertTrue(_closed(v))

    def test_exact_area_matches_numeric_polygon_area(self):
        sec = ps.section(BASE)
        exact = abs(ps.path_area(sec.outer))
        numeric = abs(ps._poly_moments(ps.path_points(sec.outer, per_arc=400))[0])
        self.assertAlmostEqual(exact, numeric, delta=exact * 1e-4)

    def test_area_of_simple_shapes_is_exact(self):
        rect = ps.round_polygon([(0, 0), (4, 0), (4, 3), (0, 3)], [0, 0, 0, 0])
        self.assertAlmostEqual(ps.path_area(rect), 12.0, places=9)
        rounded = ps.round_polygon([(0, 0), (4, 0), (4, 4), (0, 4)], [1, 1, 1, 1])
        self.assertAlmostEqual(ps.path_area(rounded), 16 - (4 - math.pi), places=9)      # квадрат со скруглением R1

    def test_chamfered_corner_cuts_exactly_the_corner_triangles(self):
        sharp = abs(ps.path_area(ps.section(dict(BASE, rc=0.0)).outer))
        cut = abs(ps.path_area(ps.section(dict(BASE, rc=0.0, cc=2.0)).outer))
        self.assertAlmostEqual(sharp - cut, 4 * 0.5 * 2.0 * 2.0, places=9)

    def test_rounded_and_chamfer_together_are_rejected(self):
        with self.assertRaises(ps.SectionError):
            ps.check(dict(BASE, rc=1.5, cc=1.0))

    def test_bad_dimensions_are_rejected(self):
        for bad in (dict(BASE, cw=19.0), dict(BASE, D=11.0), dict(BASE, bw=11.0), dict(BASE, nx=0),
                    dict(BASE, lip=4.0, d1=3.0), dict(BASE, sw=0), dict(BASE, nx=1.5)):
            with self.assertRaises(ps.SectionError, msg=str(bad)):
                ps.check(bad)

    def test_more_cells_add_slots_and_area(self):
        one = ps.section(BASE).area()
        two = ps.section(dict(BASE, ny=2, web_w=16.19, web_t=12.0, web_r=6.0)).area()
        self.assertGreater(two, one * 1.5)
        self.assertLess(two, one * 2.2)


class ProfileTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(DATA)

    def test_profiles_load_without_problems(self):
        self.assertEqual(self.catalog.problems, [])
        for sid in PROFILES:
            self.assertIn(sid, self.catalog.standards)

    def test_area_and_mass_match_manufacturer_data(self):
        """Площадь сечения шаблона совпадает с опубликованной производителем (ref_area, мм2), масса метра тоже."""
        for sid in PROFILES:
            std = self.catalog.standards[sid]
            for size, row in std.sizes.items():
                area = ps.section(std.dims(size)).area()
                self.assertAlmostEqual(area / row["ref_area"], 1.0, delta=0.035, msg=f"{sid} {size}: {area:.1f}")
                self.assertAlmostEqual(area * 2.7e-3 / row["ref_mass"], 1.0, delta=0.05, msg=f"{sid} {size} масса")

    def test_moments_of_inertia_match_within_a_few_percent(self):
        for sid in PROFILES:
            std = self.catalog.standards[sid]
            for size, row in std.sizes.items():
                ix, iy = ps.section(std.dims(size)).inertia()
                tol = 0.18 if (row["nx"] > 1 and row["ny"] > 1) else 0.08      # сечения 2х2: центральная полость упрощена сильнее
                self.assertAlmostEqual(ix / row["ref_ix"], 1.0, delta=tol, msg=f"{sid} {size} Ix {ix:.0f}")
                self.assertAlmostEqual(iy / row["ref_iy"], 1.0, delta=tol, msg=f"{sid} {size} Iy {iy:.0f}")

    def test_volume_is_area_times_length(self):
        std = self.catalog.standards["profile-20"]
        self.assertAlmostEqual(std.volume("20х20", 1000), ps.section(std.dims("20х20")).area() * 1000, places=6)

    def test_free_length_range_and_presets(self):
        std = self.catalog.standards["profile-20"]
        self.assertEqual(std.length_range("20х20"), (10.0, 6000.0))
        for ok in (10, 137.5, 6000):
            self.assertTrue(std.length_ok("20х20", ok))
        for bad in (9.9, 6000.1, 0):
            self.assertFalse(std.length_ok("20х20", bad))
        self.assertIn(1000, std.lengths_for("20х20"))

    def test_names_follow_the_templates_and_variant(self):
        std = self.catalog.standards["profile-20"]
        n = std.names("20х40", 1000, None, "чёрный")
        self.assertEqual(n.file_stem, "Профиль 20х40 - 1000 - чёрный")
        self.assertEqual(n.title, "Профиль алюминиевый конструкционный (паз 6) 20х40, длина 1000 мм, чёрный")
        self.assertEqual(std.names("20х40", 1000).file_stem, "Профиль 20х40 - 1000")        # без варианта: без хвоста

    def test_template_optional_groups(self):
        t = "{a} {b}[ - {c}]"
        self.assertEqual(render_template(t, a="x", b="y", c=""), "x y")
        self.assertEqual(render_template(t, a="x", b="y", c="z"), "x y - z")

    def test_three_coatings_with_distinct_colours(self):
        std = self.catalog.standards["profile-30"]
        self.assertEqual(std.variant_names, ["без покрытия", "серебристый", "чёрный"])
        colors = {v.name: v.color for v in std.variants}
        self.assertEqual(len(set(colors.values())), 3)
        self.assertLess(sum(colors["чёрный"]), 150)                    # чёрный действительно тёмный
        self.assertGreater(min(colors["серебристый"]), 150)            # серебристый светлый
        self.assertLess(std.variant("серебристый").specularity, std.variant("без покрытия").specularity)   # матовый

    def test_validation_catches_bad_new_fields(self):
        data = json.loads((DATA / "standards" / "profile-20.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(data), [])
        for key, value in (("length_free", {"min": 100, "max": 10}), ("variants", {"values": []}),
                           ("variants", {"label": "x", "values": [{"name": "a", "color": "red"}]}),
                           ("variants", {"label": "x", "values": [{"name": "a"}, {"name": "a"}]}),
                           ("material", {"name": "x", "density": 0}), ("file_template", 5)):
            self.assertTrue(validate(dict(data, **{key: value})), f"{key} должно отклоняться")


class ProfileBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(DATA)

    def setUp(self):
        from mkga.core.model3d import Part
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        from tests.test_components import make_ctx
        self.ctx, self.kompas = make_ctx(self.folder)
        for name in ("verify_volume", "verify_planar_area"):          # на фейке нет расчёта массы
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)

    def req(self, size="20х20", length=1000, **kw):
        return Request(self.catalog.standards["profile-20"], size, length, self.folder, open_after=False, **kw)

    def test_plan_rejects_length_outside_the_range_with_a_hint(self):
        with self.assertRaisesRegex(BuildError, "от 10 до 6000"):
            plan(self.req(length=7000))

    def test_plan_defaults_to_the_first_variant_and_rejects_unknown_one(self):
        self.assertIn("без покрытия", plan(self.req()).file_stem)
        with self.assertRaises(BuildError):
            plan(self.req(variant="розовый"))
        with self.assertRaises(BuildError):
            plan(Request(self.catalog.standards["din-912"], "M8", 25, self.folder, variant="чёрный"))

    def test_build_sets_material_and_colour_of_the_chosen_coating(self):
        from mkga.core.model3d import Part
        with mock.patch.object(Part, "set_color") as set_color, mock.patch.object(Part, "set_properties") as set_props:
            r = create_part(self.ctx, self.req(variant="чёрный"))
        self.assertTrue(r.path.name.startswith("Профиль 20х20 - 1000 - чёрный"))
        set_color.assert_called_once()
        self.assertEqual(set_color.call_args.args[0], (0x1D, 0x1E, 0x21))
        self.assertEqual(set_color.call_args.kwargs["specularity"], 0.2)
        set_props.assert_called_once()
        self.assertEqual(set_props.call_args.kwargs["density"], 2.7)
        self.assertIn("AlMgSi", set_props.call_args.kwargs["material"])

    def test_part_set_color_calls_the_colour_interface_with_a_bgr_value(self):
        from mkga.core.model3d import Part
        part = Part.new(self.kompas)
        try:
            part.set_color((0xC4, 0xC7, 0xCB), specularity=0.15)
            self.assertEqual(part.top.fake_color, 0xC4 | (0xC7 << 8) | (0xCB << 16))
            self.assertEqual(part.color(), part.top.fake_color)
        finally:
            part.close()

    def test_shape_check_catches_impossible_sizes(self):
        with self.assertRaises(shapes.ShapeError):
            shapes.SHAPES["tslot_profile"].check(dict(BASE, cw=19.5), 1000)
        with self.assertRaises(shapes.ShapeError):
            shapes.SHAPES["tslot_profile"].check(dict(BASE), 0)


class ProfileDrawingTests(unittest.TestCase):
    def test_drawing_has_filled_section_holes_and_valid_svg(self):
        std = load_catalog(DATA).standards["profile-20"]
        d = drawing.draw(std.shape, std.dims("20х40"), 1000, fill="#C4C7CB")
        polys = [p for p in d.prims if isinstance(p, drawing.Poly)]
        self.assertGreater(len(polys), 6)                                  # внешний контур и полости
        self.assertEqual(polys[0].fill, "#C4C7CB")
        self.assertTrue(all(p.hole for p in polys[1:]))
        svg = drawing.to_svg(d)
        self.assertIn("<polygon", svg)
        self.assertIn("#C4C7CB", svg)
        self.assertIn(("L", "длина профиля", "1000"), drawing.legend(std.shape, std.dims("20х40"), 1000))


if __name__ == "__main__":
    unittest.main()
