"""C08: нестандартная длина делается обрезкой ближайшей большей стандартной заготовки.

Проверяются расчёт заготовки, имена и шаблоны, резьба укороченной детали, подпись в окне,
ведомость покупки (M04) и поле `cut_from` результата. КОМПАС не нужен.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MOD = ROOT / "mods" / "components"
BOM = ROOT / "mods" / "bom"
for path in (str(MOD), str(BOM)):
    if path not in sys.path:
        sys.path.insert(0, path)

from mkga.core.model3d import Part  # noqa: E402
from mkga_components.builder import NONSTANDARD_MARK, BuildError, Request, create_part, plan  # noqa: E402
from mkga_components.catalog import load_catalog  # noqa: E402
from mkga_components.shapes import (  # noqa: E402
    hex_bolt_thread_length, shorten_thread_dims, thread_after_cut,
)
from tests.test_components import make_ctx  # noqa: E402
from tests.test_ui import display_available  # noqa: E402

DATA = MOD / "data"


def request(std, size, length, folder, **kwargs):
    kwargs.setdefault("open_after", False)
    kwargs.setdefault("allow_custom", True)
    return Request(std, size, length, folder, **kwargs)


class CutFromCalculationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog(DATA)

    def test_length_between_standard_lengths_uses_the_next_larger(self):
        std = self.catalog.standards["din-912"]
        self.assertEqual(std.blank_length("M8", 41), 45)
        self.assertEqual(std.cut_from_length("M8", 41), 45)
        self.assertEqual(std.cut_from("M8", 41), "M8 x 45")
        self.assertEqual(std.cut_note("M8", 41), "Из M8 x 45, укоротить до 41")
        self.assertEqual(std.cut_hint("M8", 41),
                         "Нестандартная длина: делается из M8 x 45, обрезать до 41 мм")

    def test_standard_length_has_no_blank(self):
        std = self.catalog.standards["din-912"]
        for length in (12, 45, 120):
            self.assertIsNone(std.blank_length("M8", length))
            self.assertEqual(std.cut_from("M8", length), "")
            self.assertNotIn("из M8", std.names("M8", length).title)

    def test_longer_than_the_largest_standard_length_has_no_blank(self):
        std = self.catalog.standards["din-931"]
        self.assertIsNone(std.blank_length("M8", 220))
        self.assertEqual(std.cut_from("M8", 220), "")
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(request(std, "M8", 220, Path(tmp)))
        self.assertEqual(p.cut_from, "")
        self.assertIn("из стандартного винта не сделать, длиннее M8 x 200", p.nonstandard)

    def test_free_length_parts_do_not_use_a_blank(self):
        std = self.catalog.standards["profile-20"]
        size = std.size_labels[0]
        self.assertIsNone(std.blank_length(size, 1234))
        self.assertEqual(std.cut_from(size, 1234), "")

    def test_custom_diameter_has_no_blank_even_with_a_custom_length(self):
        std = self.catalog.standards["din-912"]
        self.assertIsNone(std.blank_length("M7", 41))
        self.assertEqual(std.cut_from("M7", 41), "")
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(request(std, "M7", 41, Path(tmp)))
        self.assertEqual(p.cut_from, "")
        self.assertNotIn("из M7 x", p.title)

    def test_names_keep_real_length_in_file_and_add_blank_to_title(self):
        std = self.catalog.standards["din-912"]
        names = std.names("M8", 41)
        self.assertEqual(names.file_stem, "Винт DIN 912 - M8 x 41")
        self.assertTrue(names.title.endswith(" - M8 x 41 (из M8 x 45)"))
        self.assertNotIn("нестандартный размер", names.title)

    def test_old_custom_template_keeps_working_and_new_field_is_optional(self):
        std = self.catalog.standards["din-912"]
        old = replace(std, title_template="{full_name} {number}: {size} x {length}")
        self.assertEqual(old.names("M8", 41).title,
                         "Винт с цилиндрической головкой и шестигранным углублением под ключ DIN 912: M8 x 41")
        new = replace(std, title_template="{full_name} {number}: {size} x {length}[ (из {cut_from})]")
        self.assertTrue(new.names("M8", 41).title.endswith("M8 x 41 (из M8 x 45)"))
        self.assertNotIn("из M8", new.names("M8", 45).title)

    def test_old_template_without_cut_field_keeps_nonstandard_mark(self):
        std = replace(self.catalog.standards["din-912"],
                      title_template="{full_name} {number}: {size} x {length}")
        with tempfile.TemporaryDirectory() as tmp:
            p = plan(request(std, "M8", 41, Path(tmp), overrides={"dk": 14}))
        self.assertIn(NONSTANDARD_MARK, p.title)

    def test_file_template_still_uses_real_length_when_default_title_gets_blank(self):
        std = replace(self.catalog.standards["din-912"],
                      file_template="{kind_name} {number} - {size} x {length}")
        names = std.names("M8", 41)
        self.assertEqual(names.file_stem, "Винт DIN 912 - M8 x 41")
        self.assertTrue(names.title.endswith("(из M8 x 45)"))


class CutFromBuilderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "parts"
        self.folder.mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.catalog = load_catalog(DATA)
        for name in ("verify_volume", "verify_planar_area"):
            patcher = mock.patch.object(Part, name, lambda self_, expected, tol=1e-6: expected)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def req(self, std_id="din-912", size="M8", length=41, **kwargs):
        return request(self.catalog.standards[std_id], size, length, self.folder, **kwargs)

    def test_plan_exposes_blank_note_and_real_file_name(self):
        p = plan(self.req())
        self.assertEqual((p.cut_from, p.cut_from_length), ("M8 x 45", 45))
        self.assertEqual(p.note, "Из M8 x 45, укоротить до 41")
        self.assertEqual(p.file_stem, "Винт DIN 912 - M8 x 41")
        self.assertTrue(p.title.endswith("(из M8 x 45)"))
        self.assertEqual(len(p.nonstandard), 1)                 # предупреждение о длине, отдельной пометки не добавляем

    def test_standard_length_has_no_cut_fields(self):
        p = plan(self.req(length=45))
        self.assertEqual((p.cut_from, p.cut_from_length, p.note), ("", None, ""))
        self.assertEqual(p.nonstandard, ())

    def test_cut_replaces_nonstandard_mark_with_overrides(self):
        p = plan(self.req(overrides={"dk": 14}))
        self.assertTrue(p.title.endswith("(из M8 x 45)"))
        self.assertNotIn(NONSTANDARD_MARK, p.title)
        self.assertNotIn(NONSTANDARD_MARK, p.file_stem)
        self.assertIn("dk = 14", "; ".join(p.nonstandard))

    def test_cut_thread_uses_blank_thread_minus_cut_off_part(self):
        std = self.catalog.standards["din-912"]
        self.assertEqual(thread_after_cut(std.dims("M8"), 41, 45), 24)
        dims = shorten_thread_dims(std.dims("M8"), 41, 45)
        self.assertEqual(dims["b"], 24)

    def test_hex_bolt_thread_is_taken_from_the_blank_length_range(self):
        std = self.catalog.standards["din-931"]
        dims = std.dims("M8")
        # Заготовка 130 попадает в диапазон b2, а 125 уже в b: остаток считается по заготовке.
        self.assertEqual(thread_after_cut(dims, 125, 130), 23)
        shortened = shorten_thread_dims(dims, 125, 130)
        self.assertEqual((shortened["b"], shortened["b2"]), (23, 23))
        self.assertEqual(hex_bolt_thread_length(shortened, 125), 23)

    def test_thread_can_disappear_and_build_skips_zero_thread(self):
        p = plan(self.req(overrides={"b": 3}))
        self.assertIn("после обрезки резьбы не останется", p.nonstandard)
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            result = create_part(self.ctx, self.req(overrides={"b": 3}))
        self.assertEqual(seen["threads"], [])
        self.assertAlmostEqual(result.expected_mm3, self.catalog.standards["din-912"].volume("M8", 41))

    def test_fake_build_has_shortened_thread_and_same_volume(self):
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        original_note = Part.set_note

        def note_spy(self_, text):
            original_note(self_, text)
            seen["props"] = dict(self_.doc.properties)

        with mock.patch.object(Part, "close", spy), mock.patch.object(Part, "set_note", note_spy):
            result = create_part(self.ctx, self.req())
        (thread,) = seen["threads"]
        self.assertFalse(thread.AutoLenght)
        self.assertEqual(thread.Lenght, 24)
        self.assertEqual((result.cut_from, result.note), ("M8 x 45", "Из M8 x 45, укоротить до 41"))
        self.assertEqual(seen["props"].get(7), "Из M8 x 45, укоротить до 41")   # «Примечание» № 7, как на живом v25
        self.assertAlmostEqual(result.expected_mm3,
                               self.catalog.standards["din-912"].volume("M8", 41), places=6)

    def test_full_thread_screw_is_not_shortened(self):
        seen = {}
        original_close = Part.close

        def spy(self_):
            seen["threads"] = [s for s in self_.top.created if s.kind == "thread"]
            original_close(self_)

        with mock.patch.object(Part, "close", spy):
            create_part(self.ctx, self.req(std_id="din-933", length=41))
        self.assertTrue(seen["threads"][0].AutoLenght)

    def test_request_exposes_cut_from_and_note(self):
        req = self.req()
        self.assertEqual(req.cut_from, "M8 x 45")
        self.assertEqual(req.note, "Из M8 x 45, укоротить до 41")

    def test_too_short_blank_warning_is_an_error_without_permission(self):
        with self.assertRaises(BuildError):
            plan(request(self.catalog.standards["din-912"], "M8", 41, self.folder, allow_custom=False))


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class CutFromWindowTests(unittest.TestCase):
    def setUp(self):
        from mkga_components.ui import ComponentsWindow
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        (self.tmp / "parts").mkdir()
        self.ctx, self.kompas = make_ctx(self.tmp)
        self.ctx.settings.set("folder", str(self.tmp / "parts"))
        self.win = ComponentsWindow(self.ctx, load_catalog(DATA), version="t",
                                    user_dir=self.tmp / "u", builtin_dir=DATA)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        self.win.close()
        self.win = None
        self._tmp.cleanup()

    def test_length_hint_and_names_show_the_blank(self):
        w = self.win
        w._select_standard("din-912")
        w.length_var.set("41")
        w._params_changed()
        self.assertEqual(w.length_hint_var.get(),
                         "Нестандартная длина: делается из M8 x 45, обрезать до 41 мм")
        self.assertEqual(w.file_var.get(), "Винт DIN 912 - M8 x 41")
        self.assertTrue(w.title_var.get().endswith("(из M8 x 45)"))
        self.assertFalse(w.title_var.get().endswith(NONSTANDARD_MARK))

    def test_create_confirmation_mentions_cutting(self):
        w = self.win
        w._select_standard("din-912")
        w.length_var.set("41")
        w._params_changed()
        asked = []
        with mock.patch("mkga_components.ui.messagebox.askokcancel",
                        side_effect=lambda *a, **k: asked.append(a) or False), \
                mock.patch.object(w, "run_in_background") as run:
            w._create()
        self.assertEqual(len(asked), 1)
        self.assertIn("делается из M8 x 45, обрезать до 41 мм", asked[0][1])
        run.assert_not_called()

    def test_standard_length_has_no_cut_hint(self):
        w = self.win
        w._select_standard("din-912")
        w.length_var.set("45")
        w._params_changed()
        self.assertEqual(w.length_hint_var.get(), "")
        self.assertNotIn("из M8", w.title_var.get())


class BomCutFromTests(unittest.TestCase):
    def test_parse_name_and_note_formats(self):
        from mkga_bom.collect import parse_cut_from
        self.assertEqual(parse_cut_from("Винт DIN 912 - M8 x 41 (из M8 x 45)"), "M8 x 45")
        self.assertEqual(parse_cut_from("Из M8 x 45, укоротить до 41"), "M8 x 45")
        self.assertIsNone(parse_cut_from("Винт DIN 912 - M8 x 41"))

    def test_purchase_name_replaces_actual_length_with_blank(self):
        from mkga_bom.collect import purchase_name
        self.assertEqual(purchase_name("Винт DIN 912 - M8 x 41 (из M8 x 45)"),
                         "Винт DIN 912 - M8 x 45")
        self.assertEqual(purchase_name("Винт DIN 912 - M8 x 41 - 8.8 (из M8 x 45)"),
                         "Винт DIN 912 - M8 x 45 - 8.8")

    def _bom(self, tmp: Path, title: str, properties_xml: str | None = None):
        from mkga.core.fake import make_fake_kompas
        from mkga_bom import collect
        from tests.test_bom import save_assembly, save_part
        kompas = make_fake_kompas((25, 0, 5, 0))
        part = save_part(kompas, tmp, "Винт DIN 912 - M8 x 41.m3d", title=title,
                         material="Сталь", length=41, mass_g=100, section=25)
        assembly = save_assembly(kompas, tmp, "Изделие.a3d", "Изделие", [(part, 2)])
        with mock.patch.object(collect.inspect3d, "_spec_section", side_effect=lambda doc: 25), \
                mock.patch.object(collect, "_properties_xml",
                                  return_value=properties_xml):
            return collect.collect_assembly(kompas, assembly, data_dir=tmp / "data")

    def test_bom_row_buys_the_blank(self):
        with tempfile.TemporaryDirectory() as tmp:
            bom = self._bom(Path(tmp),
                            "Винт с цилиндрической головкой DIN 912 - M8 x 41 (из M8 x 45)")
        row = next(r for r in bom.rows if r.file.endswith("M8 x 41.m3d"))
        self.assertEqual(row.cut_from, "M8 x 45")
        self.assertEqual(row.name, "Винт с цилиндрической головкой DIN 912 - M8 x 45")
        self.assertEqual(row.purchase_name, row.name)
        self.assertTrue(row.source_name.endswith("M8 x 41 (из M8 x 45)"))
        self.assertEqual(row.quantity, 2)

    def test_bom_can_read_blank_from_note_property(self):
        xml = ('<?xml version="1.0"?><infObject><property id="SPCSection" value="25" type="int" />'
               '<property id="note" name="Примечание" value="Из M8 x 45, укоротить до 41" type="string" />'
               '</infObject>')
        with tempfile.TemporaryDirectory() as tmp:
            bom = self._bom(Path(tmp), "Винт с цилиндрической головкой DIN 912 - M8 x 41", xml)
        row = next(r for r in bom.rows if r.file.endswith("M8 x 41.m3d"))
        self.assertEqual(row.cut_from, "M8 x 45")
        self.assertEqual(row.name, "Винт с цилиндрической головкой DIN 912 - M8 x 45")


@unittest.skipUnless(os.environ.get("MKGA_LIVE_KOMPAS") == "1",
                     "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveCutFromTests(unittest.TestCase):
    """Живая проверка C08: деталь строится, имя, объём и свойство «Примечание» читаются из файла."""

    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        cls.k = connect()
        cls.catalog = load_catalog(DATA)
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.folder = Path(cls._tmp.name)
        cls.ctx = ModContext(mod_dir=MOD, data_dir=cls.folder / "data", connect=lambda: cls.k,
                             mod_id="components", backups=BackupStore(cls.folder / "store"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        self.count = self.k.app7.Documents.Count
        self.folder = Path(tempfile.mkdtemp(dir=self.__class__.folder))

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)

    def test_din912_m8x41_is_cut_from_45_and_reads_back(self):
        from mkga.core import inspect3d
        std = self.catalog.standards["din-912"]
        req = Request(std, "M8", 41, self.folder, open_after=False, allow_custom=True)
        p = plan(req)
        self.assertEqual((p.cut_from, p.cut_from_length), ("M8 x 45", 45))
        result = create_part(self.ctx, req)
        self.assertEqual(result.path.name, "Винт DIN 912 - M8 x 41.m3d")
        self.assertTrue(result.title.endswith("(из M8 x 45)"))
        self.assertEqual(result.note, "Из M8 x 45, укоротить до 41")
        self.assertAlmostEqual(result.volume_mm3, result.expected_mm3, delta=result.expected_mm3 * 1e-6)
        summary = inspect3d.summarize(self.k, result.path)
        self.assertEqual(summary["props"]["title"], result.title)
        self.assertEqual(self.read_note(result.path), "Из M8 x 45, укоротить до 41")

    def read_note(self, path):
        """«Примечание» сохранённого файла (открыть скрытым, прочитать по имени свойства, закрыть)."""
        import pythoncom
        from win32com.client import VARIANT
        from mkga.core import com_iface
        doc = self.k.app7.Documents.Open(str(path), False, False)
        try:
            props = com_iface.get(self.k.app7, "IPropertyMng", "GetProperties", doc)
            prop = next(p for p in props if str(p.Name).strip().lower() == "примечание")
            value = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)
            from_source = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            com_iface.call(doc, "IPropertyKeeper", "GetPropertyValue", prop, value, True, from_source)
            return value.value
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()