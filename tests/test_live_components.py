"""ЖИВАЯ проверка мода «Каталог комплектующих»: детали строятся в КОМПАС, объём сверяется с расчётом, файл сохраняется,
открывается заново и в нём читаются наименование, тип объекта и резьба.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_components -v

Пропускается без MKGA_LIVE_KOMPAS=1. Нужен запущенный КОМПАС. Файлы пишутся только во временную папку, документы
пользователя не трогаются. Проверено на КОМПАС-3D v24.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveComponentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(MOD_DIR))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        cls.catalog = load_catalog(MOD_DIR / "data")
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.folder = Path(cls._tmp.name)
        cls.ctx = ModContext(mod_dir=MOD_DIR, data_dir=cls.folder / "data", connect=lambda: cls.k, mod_id="components",
                             backups=BackupStore(cls.folder / "store"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        sys.path.remove(str(MOD_DIR))

    def setUp(self):
        self.count = self.k.app7.Documents.Count
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))   # у каждого теста своя папка

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)     # тест не оставил документов

    # --- помощники -------------------------------------------------------------------------------
    def create(self, std_id, size, length=None, strength=None, variant=None, custom=False):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards[std_id]
        return create_part(self.ctx, Request(std, size, length, self.folder, strength, variant, open_after=False,
                                             allow_custom=custom))

    def reopen(self, path):
        """Открыть сохранённый файл скрытым, вернуть (документ, свойства)."""
        from mkga.core import com_iface
        doc = self.k.app7.Documents.Open(str(path), False, False)
        props = {int(p.Id): p for p in com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)}
        return doc, props

    def read_property(self, doc, props, pid):
        from mkga.core import com_iface
        import pythoncom
        from win32com.client import VARIANT
        value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
        from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", props[pid], value, True, from_source)
        return value.value

    def sections_in_assembly(self, *paths):
        """Вставить детали в скрытую СБОРКУ, построить её спецификацию и вернуть номера разделов объектов (по порядку)."""
        from mkga.core import constants as C
        asm = self.k.new_document(C.ksDocumentAssembly, False)
        try:
            for path in paths:
                asm.TopPart.Parts.AddFromFile(str(path), True, False)
            description = asm.SpecificationDescriptions.Add("", 1, "")
            base = description.BaseObjects
            return sorted(base.Item(i).Section for i in range(base.Count))
        finally:
            self.k.close_document(asm)

    def check_saved(self, result, *, object_type=None, threads=0):
        self.assertTrue(result.path.is_file())
        doc, props = self.reopen(result.path)
        try:
            self.assertEqual(self.read_property(doc, props, 5), result.title)          # Наименование
            if object_type:
                self.assertEqual(self.read_property(doc, props, 14), object_type)       # Тип объекта
            self.assertEqual(doc.TopPart.Threads.Count, threads)
            return doc.TopPart.Mass
        finally:
            doc.Close(0)

    # --- винт DIN 912 ------------------------------------------------------------------------------
    def test_din912_m8x25_whole_length_thread(self):
        r = self.create("din-912", "M8", 25)
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.assertEqual(r.path.name, "Винт DIN 912 - M8 x 25.m3d")
        self.assertEqual(r.title, "Винт с цилиндрической головкой и шестигранным углублением под ключ DIN 912 - M8 x 25")
        self.check_saved(r, object_type="Стандартное изделие", threads=1)

    def test_din912_m8_with_own_head_diameter(self):
        # C05: свой размер dk = 14 вместо 13 по таблице: деталь строится, объём совпал с расчётом по своим размерам
        from mkga_components.builder import NONSTANDARD_MARK, Request, create_part, plan
        std = self.catalog.standards["din-912"]
        req = Request(std, "M8", 25, self.folder, open_after=False, overrides={"dk": 14})
        r = create_part(self.ctx, req)
        dims = plan(req).dims
        self.assertEqual(dims["dk"], 14.0)
        self.assertAlmostEqual(r.expected_mm3, std.shape_obj.volume(dims, 25))
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.assertTrue(r.title.endswith(NONSTANDARD_MARK))

    def test_din912_m8x60_partial_thread_from_the_tip(self):
        from mkga.core import com_iface

        r = self.create("din-912", "M8", 60)
        doc = self.k.app7.Documents.Open(str(r.path), False, False)
        try:
            thread = doc.TopPart.Threads.Item(0)
            if not self.k.supports("thread_limit_points"):
                # Проверено на 23.0.3.0, 07.12.2026: кромка цилиндра y = -(k + l - P) = -66,75 мм.
                self.assertTrue(thread.Valid)
                self.assertFalse(thread.AutoLenght)
                self.assertAlmostEqual(thread.Lenght, 28.0, places=3)
                outs = com_iface.out_doubles(3)
                self.assertTrue(com_iface.invoke_with_outs(thread.InitialBorder, "GetPoint", True, *outs))
                self.assertAlmostEqual(outs[1].value, -66.75, places=3)
                return
            outs = com_iface.out_doubles(6)
            com_iface.invoke_with_outs(thread, "GetLimitPoints", *outs)
            y1, y2 = outs[1].value, outs[4].value
            # торец винта y = -(k + l) = -68; резьба b = 28 от самого конца: -68 ... -40.
            # Конец резьбы (-40) одинаков на v24 и v25. Начало: v24 сообщает -68.0 (с фаской), v25 -67.0206: резьба
            # ограничена цилиндрической гранью, фаска на торце (около 1 мм) в границы не входит (проверено 30.11.2026).
            self.assertAlmostEqual(max(y1, y2), -40.0, places=3)
            if self.k.version[0] >= 25:
                self.assertAlmostEqual(min(y1, y2), -67.0206, places=3)
            else:
                self.assertAlmostEqual(min(y1, y2), -68.0, places=3)
        finally:
            doc.Close(0)

    def test_din912_with_strength_class_and_decimal_size(self):
        r = self.create("din-912", "M2.5", 12, "12.9")
        self.assertEqual(r.path.name, "Винт DIN 912 - M2,5 x 12 - 12.9.m3d")
        self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_din912_range_of_sizes(self):
        for size, length in (("M3", 10), ("M5", 30), ("M10", 40), ("M12", 100), ("M16", 60), ("M24", 80)):
            with self.subTest(size=size):
                r = self.create("din-912", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    # --- шайба DIN 125 A ---------------------------------------------------------------------------
    def test_din125_washers(self):
        for size in ("M3", "M8", "M16", "M36"):
            with self.subTest(size=size):
                r = self.create("din-125-a", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("din-125-a", "M5"), object_type="Стандартное изделие", threads=0)

    # --- гайка DIN 934 -----------------------------------------------------------------------------
    def test_din934_nuts(self):
        for size in ("M3", "M8", "M12", "M20"):
            with self.subTest(size=size):
                r = self.create("din-934", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)
        self.check_saved(self.create("din-934", "M5"), object_type="Стандартное изделие", threads=1)


    # --- DIN 7991, ISO 7380, DIN 127 B ---------------------------------------------------------------------
    def test_din7991_countersunk(self):
        for size, length in (("M3", 10), ("M6", 25), ("M8", 30), ("M12", 50), ("M20", 60)):
            with self.subTest(size=size):
                r = self.create("din-7991", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("din-7991", "M5", 20), object_type="Стандартное изделие", threads=1)

    def test_iso7380_button_head_with_arc(self):
        for size, length in (("M3", 8), ("M5", 20), ("M8", 25), ("M10", 40), ("M16", 50)):
            with self.subTest(size=size):
                r = self.create("iso-7380-1", size, length)     # объём КОМПАС неточен на сфере с углублением (~4e-4)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 2e-3)
        self.check_saved(self.create("iso-7380-1", "M6", 16), object_type="Стандартное изделие", threads=1)

    def test_din127_spring_washers(self):
        for size in ("M3", "M8", "M16", "M36"):
            with self.subTest(size=size):
                r = self.create("din-127-b", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("din-127-b", "M6"), object_type="Стандартное изделие", threads=0)

    # --- DIN 933 / 931, DIN 9021, DIN 439, DIN 985 ------------------------------------------------------------------
    def test_din933_hex_bolts(self):
        for size, length in (("M3", 10), ("M6", 25), ("M8", 40), ("M12", 60), ("M20", 100), ("M36", 150)):
            with self.subTest(size=size):
                r = self.create("din-933", size, length)     # плоские грани проверяются внутри create_part (verify)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)
        self.check_saved(self.create("din-933", "M8", 30), object_type="Стандартное изделие", threads=1)

    def test_din931_partial_thread_boundaries(self):
        for size, length in (("M8", 50), ("M8", 150), ("M12", 240), ("M12", 50)):
            with self.subTest(size=size, length=length):
                r = self.create("din-931", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)
        self.check_saved(self.create("din-931", "M10", 80), object_type="Стандартное изделие", threads=1)

    def test_din9021_washers(self):
        for size in ("M3", "M8", "M20", "M36"):
            with self.subTest(size=size):
                r = self.create("din-9021", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_din439_thin_nuts(self):
        for size in ("M3", "M8", "M16", "M30"):
            with self.subTest(size=size):
                r = self.create("din-439", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)

    def test_din985_nylon_lock_nuts(self):
        for size in ("M3", "M8", "M12", "M24"):
            with self.subTest(size=size):
                r = self.create("din-985", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)
        self.check_saved(self.create("din-985", "M6"), object_type="Стандартное изделие", threads=1)

    # --- DIN 7984, установочные винты, штифты ------------------------------------------------------------------------
    def test_din7984_low_head(self):
        for size, length in (("M3", 8), ("M6", 20), ("M10", 40), ("M24", 80)):
            with self.subTest(size=size):
                r = self.create("din-7984", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_set_screws(self):
        for std_id in ("din-913", "din-914", "din-916"):
            for size, length in (("M3", 6), ("M6", 12), ("M12", 20), ("M20", 40)):
                if size not in self.catalog.standards[std_id].sizes:
                    continue
                with self.subTest(standard=std_id, size=size):
                    r = self.create(std_id, size, length)
                    self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("din-914", "M8", 16), object_type="Стандартное изделие", threads=1)

    def test_dowel_pins(self):
        for size, length in (("Ø1", 6), ("Ø3", 12), ("Ø6", 30), ("Ø12", 100)):
            with self.subTest(size=size):
                r = self.create("iso-2338", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        r = self.create("iso-2338", "Ø6", 20, "m6")
        self.assertEqual(r.path.name, "Штифт ISO 2338 - Ø6 x 20 - m6.m3d")
        self.check_saved(r, object_type="Стандартное изделие", threads=0)

    # --- шлиц и крест, квадратная гайка, стопорные кольца, колпачковые гайки ----------------------------------------------
    def test_slotted_and_cross_screws(self):
        for std_id, cases in (("din-84", (("M3", 8), ("M6", 20), ("M10", 40))), ("din-963", (("M3", 8), ("M8", 25), ("M12", 40))),
                              ("din-965", (("M4", 10), ("M8", 30), ("M16", 50))), ("din-7985", (("M2", 6), ("M6", 20), ("M10", 30)))):
            for size, length in cases:
                with self.subTest(standard=std_id, size=size):
                    r = self.create(std_id, size, length)
                    self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("din-965", "M5", 16), object_type="Стандартное изделие", threads=1)

    def test_square_nut_and_domed_nuts(self):
        for size in ("M5", "M10", "M16"):
            with self.subTest(size=size):
                r = self.create("din-557", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        for std_id in ("din-986", "din-1587"):
            for size in ("M6", "M12"):
                with self.subTest(standard=std_id, size=size):
                    r = self.create(std_id, size)
                    self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)

    def test_retaining_rings_and_washers(self):
        for std_id, sizes in (("din-471", ("Ø10", "Ø40", "Ø100")), ("din-472", ("Ø12", "Ø40", "Ø72")), ("din-7980", ("M3", "M12", "M36")),
                              ("din-125-b", ("M3", "M20")), ("din-433", ("M4", "M24")), ("din-6797", ("M3", "M16"))):
            for size in sizes:
                with self.subTest(standard=std_id, size=size):
                    r = self.create(std_id, size)
                    self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)

    def test_din6912_and_fine_pitch_bolts(self):
        for size, length in (("M4", 10), ("M10", 30), ("M24", 60)):
            with self.subTest(size=size):
                r = self.create("din-6912", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        for std_id, size, length in (("din-961", "M8x1", 30), ("din-961", "M12x1.5", 50), ("din-960", "M10x1.25", 80), ("din-960", "M16x1.5", 150)):
            with self.subTest(standard=std_id, size=size):
                r = self.create(std_id, size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2)
        self.assertEqual(self.create("din-961", "M10x1.25", 30).path.name, "Болт DIN 961 - M10x1,25 x 30.m3d")

    def test_part_with_hand_edited_names(self):
        from mkga_components.builder import Request, create_part
        std = self.catalog.standards["din-912"]
        r = create_part(self.ctx, Request(std, "M8", 25, self.folder, open_after=False, file_stem="Мой винт", title="Винт особый"))
        self.assertEqual(r.path.name, "Мой винт.m3d")
        self.assertEqual(r.title, "Винт особый")
        self.check_saved(r, object_type="Стандартное изделие", threads=1)

    # --- вставки, стойки, Т-гайка, пневматические фитинги ------------------------------------------------------------------
    def test_inserts_standoffs_and_t_nut(self):
        for size in ("M3 x 5.7", "M6 x 12.7", "M2 x 2.5"):
            with self.subTest(insert=size):
                r = self.create("insert-heatset", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.assertEqual(r.path.name, "Вставка (вплавляемая) - M2 x 2,5.m3d")
        for std_id, size, length in (("standoff-hex-mf", "M3", 20), ("standoff-hex-mf", "M5", 25), ("standoff-hex-mf", "M3", 5),
                                     ("standoff-hex-ff", "M4", 12), ("standoff-hex-ff", "M6", 30)):
            with self.subTest(standard=std_id, size=size, length=length):
                r = self.create(std_id, size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        for size in ("M4 паз 6", "M6 паз 8"):
            with self.subTest(t_nut=size):
                r = self.create("t-nut-profile", size)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        self.check_saved(self.create("insert-heatset", "M4 x 6.4"), threads=1)
        self.check_saved(self.create("standoff-hex-ff", "M4", 16), threads=2)
        self.check_saved(self.create("standoff-hex-mf", "M4", 16), threads=2)

    # --- алюминиевый профиль с T-пазами ----------------------------------------------------------------
    def test_tslot_profiles_build_with_exact_volume_material_and_colour(self):
        """Все сечения всех серий: объём сверяется с расчётом (внутри create_part), материал алюминий, цвет покрытия читается из файла."""
        from mkga.core import com_iface
        n = 0
        for std_id in sorted(s for s, st in self.catalog.standards.items()
                             if s.startswith("profile-") and st.shape == "tslot_profile"):
            std = self.catalog.standards[std_id]
            for size in std.sizes:
                variant = std.variant_names[n % len(std.variant_names)]      # покрытия чередуются, чтобы проверить все
                n += 1
                r = self.create(std_id, size, 1000, variant=variant)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6, msg=f"{std_id} {size}")
                self.assertIn(variant, r.path.name)
                doc, _props = self.reopen(r.path)
                try:
                    mass_g = doc.TopPart.Mass
                    self.assertAlmostEqual(mass_g, r.expected_mm3 * 2.7e-3, delta=r.expected_mm3 * 2.7e-3 * 1e-6)
                    expected = std.variant(variant).color
                    bgr = expected[0] | (expected[1] << 8) | (expected[2] << 16)
                    self.assertEqual(int(com_iface.get(doc.TopPart, "IColorParam7", "Color")), bgr, f"цвет {variant}")
                finally:
                    doc.Close(0)
        self.assertGreaterEqual(n, 64)

    def test_all_three_coatings_of_one_profile(self):
        from mkga.core import com_iface
        std = self.catalog.standards["profile-20"]
        seen = set()
        for variant in std.variant_names:
            r = self.create("profile-20", "20х20", 500, variant=variant)
            doc, _props = self.reopen(r.path)
            try:
                seen.add(int(com_iface.get(doc.TopPart, "IColorParam7", "Color")))
            finally:
                doc.Close(0)
        self.assertEqual(len(seen), 3)

    def test_tslot_profile_free_length_limits(self):
        for length in (10, 137.5, 6000):
            r = self.create("profile-20", "20х20", length)
            self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6)
        from mkga_components.builder import BuildError
        for bad in (5, 6001):
            with self.assertRaises(BuildError):
                self.create("profile-20", "20х20", bad)

    # --- свои диаметры и длины, новые длины и диаметры в таблицах ----------------------------------------------
    def test_custom_diameter_and_length_build_with_exact_volume(self):
        """Не из таблицы: размеры условные, но геометрия строится и объём совпадает с расчётом (проверка внутри create_part)."""
        cases = (("din-912", "M7", 27), ("din-912", "M9", 35), ("iso-7380-1", "M5", 7), ("din-7991", "M5.5", 20),
                 ("din-933", "M7", 33), ("din-934", "M7", None), ("din-125-a", "M7", None), ("iso-2338", "Ø7", 22),
                 ("din-913", "M7", 11), ("din-84", "M7", 15), ("din-985", "M7", None))
        for std_id, size, length in cases:
            r = self.create(std_id, size, length, custom=True)
            self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2 if std_id in (
                "din-933", "din-934", "din-985", "iso-7380-1") else r.expected_mm3 * 1e-6, msg=f"{std_id} {size} x {length}")

    def test_new_short_and_long_lengths_and_large_diameters_from_the_tables(self):
        for std_id, size, length in (("iso-7380-1", "M5", 6), ("iso-7380-1", "M3", 5), ("iso-7380-1", "M6", 100),
                                     ("din-912", "M5", 8), ("din-912", "M42", 60), ("din-912", "M64", 90), ("din-912", "M36", 300)):
            r = self.create(std_id, size, length)
            self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 3e-2 if std_id == "iso-7380-1" else
                                   r.expected_mm3 * 1e-6, msg=f"{std_id} {size} x {length}")

    def test_slot_hardware_builds_with_exact_volume_and_coating_colour(self):
        """Т-гайки, ромб-гайки, сухари, плоские двойные гайки и Т-болты для T-пазов: объём по расчёту, цвет покрытия, имя."""
        from mkga.core import com_iface
        n = 0
        for std_id in ("tnut-slot", "romb-nut", "romb-sukhar", "plate-nut2", "t-bolt"):
            std = self.catalog.standards[std_id]
            for size in std.sizes:
                variant = std.variant_names[n % len(std.variant_names)]
                n += 1
                length = std.lengths_for(size)[0] if std.has_length else None
                r = self.create(std_id, size, length, variant=variant)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6, msg=f"{std_id} {size}")
                doc, _props = self.reopen(r.path)
                try:
                    expected = std.variant(variant).color
                    bgr = expected[0] | (expected[1] << 8) | (expected[2] << 16)
                    self.assertEqual(int(com_iface.get(doc.TopPart, "IColorParam7", "Color")), bgr, f"{std_id} {size} цвет")
                finally:
                    doc.Close(0)
        self.assertGreaterEqual(n, 28)

    def test_frame_parts_build_with_exact_volume_and_colour(self):
        """Алюминиевый уголок, пластины-соединители, крепёжные уголки, регулируемые опоры, шкивы и винты: объём по расчёту (до 1e-6), цвет."""
        from mkga.core import com_iface
        n = 0
        for std_id in ("angle-alu", "plate-g", "plate-t", "plate-x", "plate-straight", "plate-u", "bracket-sheet-20", "leveling-foot", "pulley-gt2", "lead-screw", "roller-v", "roller-plain"):
            std = self.catalog.standards[std_id]
            for size in std.size_labels:
                variant = std.variant_names[n % len(std.variant_names)] if std.variant_names else None
                n += 1
                length = 1000 if std.has_length else None
                r = self.create(std_id, size, length, variant=variant)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 1e-6, msg=f"{std_id} {size}")
                if variant:
                    doc, _props = self.reopen(r.path)
                    try:
                        expected = std.variant(variant).color
                        bgr = expected[0] | (expected[1] << 8) | (expected[2] << 16)
                        self.assertEqual(int(com_iface.get(doc.TopPart, "IColorParam7", "Color")), bgr, f"{std_id} {size} цвет")
                    finally:
                        doc.Close(0)
        self.assertGreaterEqual(n, 200)

    def test_ldo_gt2_idlers_build_with_exact_volume(self):
        standard = "ldo-gt2-toothed-idler"
        for size in self.catalog.standards[standard].size_labels:
            with self.subTest(size=size):
                result = self.create(standard, size)
                self.assertTrue(result.path.is_file())
                self.assertEqual(result.path.name, f"Ролик натяжной GT2 {size}.m3d")
                self.assertAlmostEqual(result.volume_mm3, result.expected_mm3,
                                       delta=result.expected_mm3 * 1e-6)

    def test_roller_material_variant_changes_density(self):
        """Материал варианта исполнения попадает в деталь: масса стального колеса относится к пластиковому как плотности."""
        plastic = self.create("roller-v", "Ø24 паз 6", variant="пластик")
        steel = self.create("roller-v", "Ø24 паз 6", variant="сталь")
        masses = []
        for r in (plastic, steel):
            doc, _props = self.reopen(r.path)
            try:
                masses.append(doc.TopPart.Mass if hasattr(doc.TopPart, "Mass") else None)
            finally:
                doc.Close(0)
        if None not in masses:
            self.assertAlmostEqual(masses[1] / masses[0], 7.85 / 1.14, delta=0.01)

    def test_slot_hardware_names_follow_the_users_scheme(self):
        r = self.create("tnut-slot", "M5 паз 6")
        self.assertEqual(r.path.name, "Т-гайка M5 паз 6.m3d")
        r = self.create("t-bolt", "M8 паз 10", 25)
        self.assertEqual(r.path.name, "Т-болт M8x25 паз 10.m3d")
        r = self.create("tnut-slot", "M5 паз 6", variant="никель")
        self.assertEqual(r.path.name, "Т-гайка M5 паз 6 - никель.m3d")

    def test_every_catalog_standard_builds_with_one_sample_size(self):
        """По одному типоразмеру из каждого стандарта каталога: страховка от опечаток в таблицах."""
        for std in self.catalog.standards.values():
            size = "M8" if "M8" in std.sizes else std.size_labels[0]
            lengths = std.lengths_for(size)
            length = lengths[len(lengths) // 2] if lengths else None
            with self.subTest(standard=std.id):
                r = self.create(std.id, size, length)
                tol = std.shape_obj.volume_tol
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * tol)

    # --- раздел спецификации ----------------------------------------------------------------------------------
    def test_spec_sections_in_the_assembly_specification(self):
        """Стандартные изделия попадают в раздел 25, покупные без стандарта в раздел 30 (проверено в спецификации сборки)."""
        from dataclasses import replace
        from mkga_components.builder import Request, create_part
        standard = self.create("din-125-a", "M8")
        other_std = replace(self.catalog.standards["din-125-a"], id="test-other", section="other")
        other = create_part(self.ctx, Request(other_std, "M10", None, self.folder, None, open_after=False))
        self.assertEqual(self.sections_in_assembly(standard.path), [25])
        self.assertEqual(self.sections_in_assembly(other.path), [30])
        self.assertEqual(self.sections_in_assembly(standard.path, other.path), [25, 30])

    def test_spec_section_property_is_stored_in_the_file(self):
        r = self.create("din-934", "M6")
        doc, props = self.reopen(r.path)
        try:
            from mkga.core import com_iface
            self.assertTrue(com_iface.call(doc, "IPropertyKeeper", "IsComplexPropertyValue", props[20]))
            xml = com_iface.get(doc, "IPropertyKeeper", "Properties")
            self.assertIn('id="SPCSection" value="25"', xml)
            self.assertEqual(doc.SpecificationDescriptions.Count, 1)
        finally:
            doc.Close(0)

    def test_iso7380_2_flange_screw(self):
        for size, length in (("M3", 8), ("M4", 8), ("M6", 20), ("M8", 30), ("M12", 40), ("M16", 50)):
            with self.subTest(size=size):
                r = self.create("iso-7380-2", size, length)
                self.assertAlmostEqual(r.volume_mm3, r.expected_mm3, delta=r.expected_mm3 * 2e-3)
        self.check_saved(self.create("iso-7380-2", "M5", 16), object_type="Стандартное изделие", threads=1)

    # --- существующий файл и откат ---------------------------------------------------------------------
    def test_existing_file_needs_overwrite_flag(self):
        from mkga_components.builder import BuildError, Request, create_part
        std = self.catalog.standards["din-125-a"]
        first = self.create("din-125-a", "M10")
        with self.assertRaises(BuildError):
            create_part(self.ctx, Request(std, "M10", None, self.folder, None, open_after=False))
        again = create_part(self.ctx, Request(std, "M10", None, self.folder, None, open_after=False, overwrite=True))
        self.assertEqual(first.path, again.path)


if __name__ == "__main__":
    unittest.main()
