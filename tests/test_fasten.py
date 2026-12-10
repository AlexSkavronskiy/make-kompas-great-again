"""Расчёт посадочного места для постановки детали в отверстие (M03, `mkga.core.fasten`), без КОМПАС."""

import unittest

from mkga.core import fasten


def hole(point, direction=(0, 0, 1), r=3.3):
    return {"kind": "face", "surface": "cylinder", "radius": r, "hole": True, "axis_point": point,
            "axis_dir": direction}


def plane(point, normal):
    return {"kind": "face", "surface": "plane", "point": point, "normal": normal}


class SeatTests(unittest.TestCase):
    def test_axis_meets_the_plane(self):
        seat = fasten.seat_from(hole((8, 5, -40), (0, 0, -1)), plane((0, 0, 10), (0, 0, 1)))
        self.assertEqual(seat.point, (8.0, 5.0, 10.0))
        self.assertEqual(seat.normal, (0.0, 0.0, 1.0))

    def test_placement_puts_the_top_above_the_plane_and_the_body_into_the_material(self):
        seat = fasten.seat_from(hole((8, 5, 0)), plane((0, 0, 10), (0, 0, 1)))
        origin, m = fasten.placement_for(seat, 6.0)
        self.assertEqual(origin, (8.0, 5.0, 16.0))
        y = tuple(m[r][1] for r in range(3))
        x = tuple(m[r][0] for r in range(3))
        z = tuple(m[r][2] for r in range(3))
        self.assertEqual(y, (0.0, 0.0, 1.0))
        cross = (x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0])
        self.assertEqual(tuple(round(c, 12) for c in cross), z)      # правая тройка

    def test_from_below_and_along_x(self):
        for normal in ((0, 0, -1), (1, 0, 0), (0, -1, 0)):
            with self.subTest(normal=normal):
                seat = fasten.seat_from(hole((1, 2, 3), normal), plane((0, 0, 0), normal))
                origin, m = fasten.placement_for(seat, 2.0)
                self.assertEqual(tuple(m[r][1] for r in range(3)), tuple(float(c) for c in normal))
                for r in range(3):
                    self.assertAlmostEqual(sum(m[r][c] * m[r][c] for c in range(3)), 1.0)

    def test_bad_selection_is_explained(self):
        with self.assertRaises(fasten.FastenError):
            fasten.seat_from(hole((0, 0, 0), (1, 0, 0)), plane((0, 0, 0), (0, 0, 1)))
        with self.assertRaises(fasten.FastenError):
            fasten.seat_from_selection([plane((0, 0, 0), (0, 0, 1))])
        seat = fasten.seat_from_selection([plane((0, 0, 2), (0, 0, 1)), hole((4, 4, 0))])
        self.assertEqual(seat.point, (4.0, 4.0, 2.0))


if __name__ == "__main__":
    unittest.main()
