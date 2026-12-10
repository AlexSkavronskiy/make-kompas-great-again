"""Построение обеих моделей Р.С.И. в КОМПАС с временными документами."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_shape_angle_inner_rsi import CASES, MOD_DIR


@unittest.skipUnless(os.environ.get("MKGA_LIVE_KOMPAS") == "1", "нужен запущенный КОМПАС")
class LiveInnerRsiGeometryTests(unittest.TestCase):
    def test_builds_both_angles_with_exact_volume(self):
        sys.path.insert(0, str(MOD_DIR))
        self.addCleanup(sys.path.remove, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.builder import Request, create_part
        from mkga_components.catalog import load_catalog

        k = connect()
        count = k.app7.Documents.Count
        catalog = load_catalog(MOD_DIR / "data")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            ctx = ModContext(mod_dir=MOD_DIR, data_dir=root / "data", connect=lambda: k, mod_id="components",
                             backups=BackupStore(root / "backups"))
            for std_id, size in CASES:
                with self.subTest(size=size):
                    std = catalog.standards[std_id]
                    result = create_part(ctx, Request(std, size, None, root, open_after=False))
                    self.assertTrue(result.path.is_file())
                    self.assertAlmostEqual(result.volume_mm3, result.expected_mm3,
                                           delta=result.expected_mm3 * std.shape_obj.volume_tol)
                    self.assertEqual(k.app7.Documents.Count, count)
