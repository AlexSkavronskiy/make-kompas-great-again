"""Проверка tools/probe_tabs.py без дисплея: только импорт модуля и argparse."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import probe_tabs  # noqa: E402


class ProbeTabsArgsTests(unittest.TestCase):
    def test_defaults(self):
        args = probe_tabs.parse_args([])
        self.assertFalse(args.auto)
        self.assertIsNone(args.out)

    def test_auto_and_out(self):
        args = probe_tabs.parse_args(["--auto", "--out", "build/probe-tabs"])
        self.assertTrue(args.auto)
        self.assertEqual(args.out, Path("build/probe-tabs"))

    def test_parser_does_not_need_tk(self):
        self.assertIn("--auto", probe_tabs.build_parser().format_help())
        self.assertIn("--out", probe_tabs.build_parser().format_help())


if __name__ == "__main__":
    unittest.main()
