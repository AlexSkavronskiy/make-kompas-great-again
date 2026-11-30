"""Метка стадии версии: Beta до 1.0."""

import unittest

from mkga.release_stage import is_beta, label


class StageTests(unittest.TestCase):
    def test_below_one_is_beta(self):
        self.assertTrue(is_beta("0.1.0"))
        self.assertTrue(is_beta("v0.13.0"))
        self.assertEqual(label("0.13.0"), "0.13.0 Beta")
        self.assertEqual(label("v0.1.0"), "0.1.0 Beta")

    def test_stable_and_unknown_are_shown_as_is(self):
        self.assertFalse(is_beta("1.0.0"))
        self.assertEqual(label("1.2.3"), "1.2.3")
        self.assertEqual(label("dev"), "dev")
        self.assertEqual(label(""), "")


if __name__ == "__main__":
    unittest.main()
