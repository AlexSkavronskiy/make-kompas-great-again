"""Тесты 1D раскроя хлыстов (задача M04, п. 3): чистая математика, КОМПАС и дисплей не нужны."""

import math
import random
import sys
import unittest
from collections import Counter
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "bom"


def setUpModule():
    sys.path.insert(0, str(MOD_DIR))


def tearDownModule():
    try:
        sys.path.remove(str(MOD_DIR))
    except ValueError:
        pass
    for name in [n for n in sys.modules if n == "mkga_bom" or n.startswith("mkga_bom.")]:
        del sys.modules[name]


class CuttingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga_bom import cutting
        cls.cutting = cutting

    def test_mod_ideas_example_three_bars(self):
        """Пример docs/MOD_IDEAS.md: 4x1500, 6x800, 4x450, хлыст 6000, пропил 3 -> 3 хлыста."""
        c = self.cutting
        pieces = [c.Piece(1500)] * 4 + [c.Piece(800)] * 6 + [c.Piece(450)] * 4
        plan = c.plan_cuts(pieces, c.CutSettings(bar_length=6000, kerf=3))
        self.assertEqual(plan.errors, [])
        self.assertEqual(plan.unplaced, [])
        self.assertEqual(plan.new_bars, 3)
        self.assertEqual(len(plan.bars), 3)
        self.assertEqual([[p.length for p in bar.pieces] for bar in plan.bars], [
            [1500, 1500, 1500, 800, 450],
            [1500, 800, 800, 800, 800, 800, 450],
            [450, 450],
        ])
        self.assertEqual([bar.remainder for bar in plan.bars], [235, 29, 5094])

    def test_exact_fit_piece_leaves_zero_remainder(self):
        """Кусок ровно в хлыст: последний пропил не нужен, остаток 0."""
        c = self.cutting
        plan = c.plan_cuts([c.Piece(6000)], c.CutSettings(bar_length=6000, kerf=3))
        self.assertEqual(plan.new_bars, 1)
        self.assertEqual(len(plan.bars), 1)
        bar = plan.bars[0]
        self.assertEqual(bar.remainder, 0)
        self.assertEqual(bar.kerf_total, 0)
        self.assertEqual(bar.trim + sum(p.length for p in bar.pieces)
                         + bar.kerf_total + bar.remainder, bar.length)

    def test_stock_used_first_and_best_fit(self):
        c = self.cutting
        plan = c.plan_cuts([c.Piece(2000), c.Piece(400)],
                           c.CutSettings(stock=(5000, 2500)))
        self.assertEqual(plan.new_bars, 0)
        self.assertEqual(plan.used_stock, [2500])
        self.assertEqual(len(plan.bars), 1)
        self.assertTrue(plan.bars[0].from_stock)
        self.assertEqual([p.length for p in plan.bars[0].pieces], [2000, 400])

    def test_too_long_piece_is_error_and_unplaced(self):
        c = self.cutting
        plan = c.plan_cuts([c.Piece(7000, "А"), c.Piece(1000, "Б")])
        self.assertEqual(plan.unplaced, [c.Piece(7000, "А")])
        self.assertEqual(len(plan.errors), 1)
        self.assertIn("Кусок А 7000 мм длиннее хлыста 6000 мм", plan.errors[0])
        self.assertIn("с учётом торцовки", plan.errors[0])
        self.assertEqual(plan.new_bars, 1)
        self.assertEqual([p.length for p in plan.bars[0].pieces], [1000])

    def test_trim_is_taken_once_per_bar(self):
        c = self.cutting
        plan = c.plan_cuts([c.Piece(1000), c.Piece(1000)],
                           c.CutSettings(bar_length=2500, kerf=3, trim=10))
        self.assertEqual(plan.new_bars, 1)
        bar = plan.bars[0]
        self.assertEqual(bar.trim, 10)
        self.assertEqual(bar.kerf_total, 6)
        self.assertEqual(bar.remainder, 2500 - 10 - 2000 - 6)
        self.assertAlmostEqual(bar.trim + sum(p.length for p in bar.pieces)
                               + bar.kerf_total + bar.remainder, bar.length)

    def test_invalid_settings_and_pieces_raise(self):
        c = self.cutting
        bad_settings = [
            c.CutSettings(bar_length=0),
            c.CutSettings(bar_length=-100),
            c.CutSettings(kerf=-1),
            c.CutSettings(trim=-0.5),
            c.CutSettings(stock=(-10,)),
        ]
        for settings in bad_settings:
            with self.assertRaises(ValueError):
                c.plan_cuts([c.Piece(100)], settings)
        for length in (0, -1):
            with self.assertRaises(ValueError):
                c.plan_cuts([c.Piece(length)], c.CutSettings())

    def test_deterministic_output(self):
        c = self.cutting
        pieces = [c.Piece(900, "а"), c.Piece(900, "б"), c.Piece(700), c.Piece(500)]
        first = c.plan_cuts(pieces, c.CutSettings(stock=(1000,)))
        second = c.plan_cuts(pieces, c.CutSettings(stock=(1000,)))
        self.assertEqual(first, second)

    def test_stock_is_not_emptied_into_new_bars(self):
        """Остаток со склада остаётся в плане, даже если его кусок влез бы в остаток нового хлыста."""
        c = self.cutting
        pieces = [c.Piece(89.7), c.Piece(101.8)]
        plan = c.plan_cuts(pieces, c.CutSettings(bar_length=200, kerf=0,
                                                 stock=(100, 50, 100)))
        self.assertEqual(plan.new_bars, 1)
        self.assertEqual(plan.used_stock, [100.0])
        self.assertEqual([p.length for p in plan.bars[0].pieces], [89.7])
        self.assertEqual([p.length for p in plan.bars[1].pieces], [101.8])

    def test_random_property_200_cases(self):
        """Случайные наборы: куски не теряются, инвариант, без переполнения, нижняя оценка."""
        c = self.cutting
        rng = random.Random(20261206)
        for _ in range(200):
            bar_length = rng.choice([1000.0, 3000.0, 6000.0])
            kerf = rng.choice([0.0, 1.5, 3.0])
            trim = rng.choice([0.0, 0.0, 5.0])
            pieces = [
                c.Piece(round(rng.uniform(1.0, bar_length - trim), 3), f"P{i}")
                for i in range(rng.randint(0, 30))
            ]
            plan = c.plan_cuts(pieces, c.CutSettings(bar_length=bar_length,
                                                     kerf=kerf, trim=trim))
            self.assertEqual(plan.errors, [])
            self.assertEqual(plan.unplaced, [])
            placed = [piece for bar in plan.bars for piece in bar.pieces]
            self.assertEqual(Counter(placed), Counter(pieces))
            total = 0.0
            for bar in plan.bars:
                lengths = sum(piece.length for piece in bar.pieces)
                self.assertGreaterEqual(bar.remainder, -1e-9)
                self.assertLessEqual(bar.trim + lengths + bar.kerf_total,
                                     bar.length + 1e-6)
                self.assertAlmostEqual(bar.trim + lengths + bar.kerf_total
                                       + bar.remainder, bar.length, places=6)
                total += lengths
            self.assertGreaterEqual(plan.new_bars,
                                    math.ceil(total / bar_length - 1e-9))