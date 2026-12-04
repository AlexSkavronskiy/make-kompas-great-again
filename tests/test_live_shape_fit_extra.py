"""ЖИВАЯ проверка новых форм C07: Y-фитинг с наружной резьбой и проходной соединитель с внутренней резьбой.

Каждая форма строится в КОМПАС, объём сверяется с расчётом, файл сохраняется во временную папку.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_fit_extra -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Документы пользователя не трогаются.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_shape_fit_extra import make_catalog

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"

# По два размера на форму: малое и большое гнездо, разные резьбы.
LIVE_CASES = (
    ("festo-qsy-male-y", "6 R1/8"),
    ("festo-qsy-male-y", "10 R3/8"),
    ("smc-kq2e-bulkhead-female", "6 Rc1/4"),
    ("smc-kq2e-bulkhead-female", "12 Rc1/2"),
)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveFitExtraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext

        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls._tmp.name)
        cls.catalog = make_catalog(root)
        cls.folder = root / "parts"
        cls.folder.mkdir()
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=root / "data", connect=lambda: cls.k, mod_id="components",
                             backups=BackupStore(root / "store"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        sys.path.remove(str(MOD_DIR))

    def setUp(self):
        self.count = self.k.app7.Documents.Count
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)     # тест не оставил документов

    def test_every_shape_builds_with_exact_volume_and_saves_the_part(self):
        from mkga_components.builder import Request, create_part
        for std_id, size in LIVE_CASES:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                r = create_part(self.ctx, Request(std, size, None, Path(tempfile.mkdtemp(dir=self.folder)), open_after=False))
                variant = std.variant_names[0] if std.variants else None
                names = std.names(size, variant=variant)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"{names.file_stem}.m3d")
                self.assertEqual(r.title, names.title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)


if __name__ == "__main__":
    unittest.main()
