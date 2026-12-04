"""ЖИВАЯ проверка форм C07 «пневмофитинги: угольники, тройники, крестовины».

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_shape_fit_branch -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Таблицы размеров пишутся во временную папку,
файлы деталей тоже: данные и документы пользователя не трогаются.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"

# По одному реалистичному типоразмеру на форму: трубка 6, корпус 12, резьба G1/8.
STANDARDS = {
    "live-fit-elbow-union": {
        "id": "live-fit-elbow-union", "category": "pneumatics", "subcategory": "elbow",
        "number": "SMC KQ2L", "kind_name": "Угольник", "full_name": "Угольник трубка-трубка",
        "section": "other", "shape": "fit_elbow_union", "source": "живой тест", "verified": False,
        "sizes": {"6": {"t": 6, "D": 12, "ins": 10, "L": 20}},
    },
    "live-fit-tee-union": {
        "id": "live-fit-tee-union", "category": "pneumatics", "subcategory": "tee",
        "number": "SMC KQ2T", "kind_name": "Тройник", "full_name": "Тройник трубка-трубка",
        "section": "other", "shape": "fit_tee_union", "source": "живой тест", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "ins": 10, "L": 20, "L2": 18}},
    },
    "live-fit-tee-reducer": {
        "id": "live-fit-tee-reducer", "category": "pneumatics", "subcategory": "tee",
        "number": "SMC KQ2T", "kind_name": "Тройник", "full_name": "Тройник трубка-трубка (переходный отвод)",
        "section": "other", "shape": "fit_tee_union", "source": "живой тест", "verified": False,
        "sizes": {"6-4": {"t": 6, "D": 12, "ins": 10, "L": 20, "L2": 18, "t2": 4, "ins2": 15}},
    },
    "live-fit-cross": {
        "id": "live-fit-cross", "category": "pneumatics", "subcategory": "cross",
        "number": "SMC KQ2U", "kind_name": "Крестовина", "full_name": "Крестовина трубка-трубка",
        "section": "other", "shape": "fit_cross", "source": "живой тест", "verified": False,
        "sizes": {"6": {"t": 6, "D": 12, "ins": 8, "L": 20}},
    },
    "live-fit-elbow-male": {
        "id": "live-fit-elbow-male", "category": "pneumatics", "subcategory": "elbow",
        "number": "SMC KQ2L-M", "kind_name": "Угольник", "full_name": "Угольник с наружной резьбой",
        "section": "other", "shape": "fit_elbow_male", "source": "живой тест", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "L1": 20, "L2": 25, "th": 9.728, "tl": 7, "s": 14, "hk": 5}},
    },
    "live-fit-tee-male": {
        "id": "live-fit-tee-male", "category": "pneumatics", "subcategory": "tee",
        "number": "SMC KQ2T-M", "kind_name": "Тройник", "full_name": "Тройник с наружной резьбой",
        "section": "other", "shape": "fit_tee_male", "source": "живой тест", "verified": False,
        "sizes": {"6 G1/8": {"t": 6, "D": 12, "L1": 20, "L2": 25, "th": 9.728, "tl": 7, "s": 14, "hk": 5}},
    },
}


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveFitBranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.folder = Path(cls._tmp.name)
        user = cls.folder / "standards"
        user.mkdir()
        for name, data in STANDARDS.items():
            (user / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        cls.catalog = load_catalog(MOD_DIR / "data", user)
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=cls.folder / "data", connect=lambda: cls.k, mod_id="components",
                             backups=BackupStore(cls.folder / "store"))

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

    def read_property(self, doc, props, pid):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[pid], value, True, from_source)
        return value.value

    def check_saved(self, result, threads):
        from mkga.core import com_iface
        self.assertTrue(result.path.is_file())
        doc = self.k.app7.Documents.Open(str(result.path), False, False)
        try:
            props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
            self.assertEqual(self.read_property(doc, props, 5), result.title)     # Наименование
            self.assertEqual(doc.TopPart.Threads.Count, threads)
        finally:
            doc.Close(0)

    def test_each_shape_builds_with_exact_volume(self):
        for std_id, data in STANDARDS.items():
            std = self.catalog.standards[std_id]
            size = std.size_labels[0]
            threads = 1 if data["shape"].endswith("_male") else 0
            with self.subTest(shape=data["shape"], size=size):
                r = self.create(std_id, size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * std.shape_obj.volume_tol)
                self.assertEqual(r.path.name, f"{std.names(size).file_stem}.m3d")
                self.check_saved(r, threads)


if __name__ == "__main__":
    unittest.main()
