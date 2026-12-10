"""Выбор рёбер и формулы скруглений и фасок (A25) без КОМПАС, на фейке."""

import math
import unittest

from mkga.core import edges as E
from mkga.core.fake import make_fake_kompas
from mkga.core.model3d import ModelError, Part


class SelectEdgesTests(unittest.TestCase):
    def setUp(self):
        self.box = E.box_edges(0, 0, 0, 40, 30, 20)
        self.circle = E.Edge(12, "circle", (10, 0, 20), (10, 0, 20), 2 * math.pi * 10, 10.0)

    def test_box_has_twelve_axis_parallel_edges(self):
        self.assertEqual(len(self.box), 12)
        for axis in "xyz":
            self.assertEqual(len(E.select_edges(self.box, {"parallel": axis})), 4)

    def test_extremes_and_coordinates(self):
        top = E.select_edges(self.box, {"max": "z"})
        self.assertEqual(len(top), 4)
        self.assertEqual(sorted(e.length for e in top), [30, 30, 40, 40])
        self.assertEqual(len(E.select_edges(self.box, {"at": {"z": 0}})), 4)
        self.assertEqual(len(E.select_edges(self.box, {"max": "z", "parallel": "x"})), 2)

    def test_circles_by_radius(self):
        edges = self.box + [self.circle]
        self.assertEqual(E.select_edges(edges, {"kind": "circle", "radius": 10}), [self.circle])
        with self.assertRaises(E.EdgeSelectError):
            E.select_edges(edges, {"radius": 7})

    def test_bad_selector_lists_edges(self):
        with self.assertRaises(E.EdgeSelectError) as cm:
            E.select_edges(self.box, {"kind": "circle"})
        self.assertIn("отрезок", str(cm.exception))
        with self.assertRaises(E.EdgeSelectError):
            E.select_edges(self.box, {"colour": "red"})
        with self.assertRaises(E.EdgeSelectError):
            E.select_edges(self.box, {"parallel": "w"})

    def test_formulas_match_the_live_v25_probe(self):
        # объёмы КОМПАС v25.0.5.0 (проба 10.12.2026): коробка 40x30x20, цилиндр R10 H20
        self.assertAlmostEqual(24000 - E.fillet_line_removed(3, 20), 23961.371669, places=5)
        self.assertAlmostEqual(math.pi * 2000 - E.fillet_circle_removed(10, 2), 6231.659467, places=5)
        self.assertAlmostEqual(math.pi * 2000 - E.chamfer_circle_removed(10, 1.5), 6216.033764, places=5)
        top = sum(E.chamfer_line_removed(2, L) for L in (40, 30, 40, 30)) - 4 * 8 / 3
        self.assertAlmostEqual(24000 - top, 23730.666667, places=5)


class FakePartEdgeTests(unittest.TestCase):
    def test_fillet_and_chamfer_on_the_fake(self):
        with Part.new(make_fake_kompas()) as part:
            with part.sketch("XOY") as sk:
                sk.rect(0, 0, 40, 30)
            part.extrude(sk, 20)
            vertical = E.select_edges(part.edges(), {"parallel": "z"})
            part.fillet(vertical, 3)
            self.assertAlmostEqual(part.volume_mm3, 24000 - 4 * E.fillet_line_removed(3, 20), places=6)

    def test_chamfer_of_top_edges_counts_corners_once_on_the_fake(self):
        with Part.new(make_fake_kompas()) as part:
            with part.sketch("XOY") as sk:
                sk.rect(0, 0, 40, 30)
            part.extrude(sk, 20)
            part.chamfer(E.select_edges(part.edges(), {"max": "z"}), 2)
            self.assertAlmostEqual(part.volume_mm3, 23730.666667, places=5)     # живой v25, 10.12.2026

    def test_needs_a_body_and_edges(self):
        with Part.new(make_fake_kompas()) as part:
            with self.assertRaises(ModelError):
                part.fillet([object()], 1)
            with part.sketch("XOY") as sk:
                sk.rect(0, 0, 10, 10)
            part.extrude(sk, 5)
            with self.assertRaises(ModelError):
                part.chamfer([], 1)
            with self.assertRaises(ModelError):
                part.fillet(part.edges(), 0)


if __name__ == "__main__":
    unittest.main()
