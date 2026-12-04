"""ЖИВАЯ проверка форм пневмофитингов C07: каждая форма строится в КОМПАС, объём сверяется с расчётом, файл
сохраняется. Проверяются прямой штуцер, прямой соединитель (в том числе переход 8-6), проходной соединитель
и Y-соединитель.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_fit_straight -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку, документы
пользователя не трогаются. Сами тесты без КОМПАСа не запускаются.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_shape_fit_straight import make_catalog

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"

# Реалистичные размеры из задания: трубка 6, корпус D 12, резьба G1/8 (9,728), tl 7, ключ 14, шестигранник 5.
LIVE_CASES = (
    ("test-fit-male", "6 G1/8"),
    ("test-fit-male", "4 M5"),             # глубокое гнездо SMC (M) заходит в шестигранник
    ("test-fit-union", "8"),
    ("test-fit-union", "8-6"),
    ("test-fit-bulkhead", "6 G1/8"),
    ("test-fit-y", "6"),
    ("test-fit-y", "8"),                   # p < D: выходы пересекаются
    ("test-fit-y", "6-4"),                 # переходные выходы t2/ins2
)


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveFitStraightTests(unittest.TestCase):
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

    def create(self, std_id, size):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, None, self.folder, open_after=False))

    def test_every_shape_builds_with_exact_volume_and_saves_the_part(self):
        for std_id, size in LIVE_CASES:
            std = self.catalog.standards[std_id]
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size)
                self.assertTrue(r.path.is_file())
                self.assertEqual(r.path.name, f"{std.names(size).file_stem}.m3d")
                self.assertEqual(r.title, std.names(size).title)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)


if __name__ == "__main__":
    unittest.main()
