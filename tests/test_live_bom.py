"""ЖИВАЯ проверка мода «Ведомость и раскрой».

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_bom -v

Нужен запущенный КОМПАС. Создаются только временные детали и сборки: каталожный профиль двух длин,
профиль, отмеченный галочкой, крепёж, подсборка. Проверяются количества, длины профиля, структура
CSV/XLSX, открытие обоих файлов в настоящем Excel (скрыто, через COM; без Excel проверка пропускается)
и та же работа из вкладки хаба (`runner.open_in_tab`, рабочие потоки окна, активная сборка).
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
ROOT = Path(__file__).resolve().parent.parent
BOM_DIR = ROOT / "mods" / "bom"
COMPONENTS_DIR = ROOT / "mods" / "components"


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveBomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for folder in (BOM_DIR, COMPONENTS_DIR):
            sys.path.insert(0, str(folder))
        from mkga.core.kompas import connect
        from mkga.core.safe_io import BackupStore
        from mkga.runner import ModContext
        from mkga_components.catalog import load_catalog

        cls.k = connect()
        cls._tmp = tempfile.TemporaryDirectory(prefix="mkga-live-bom-", ignore_cleanup_errors=True)
        cls.root = Path(cls._tmp.name)
        cls.store = BackupStore(cls.root / "backups", trash=lambda path: path.unlink())
        cls.ctx = ModContext(mod_dir=COMPONENTS_DIR, data_dir=cls.root / "data", connect=lambda: cls.k,
                             mod_id="bom", backups=cls.store)
        cls.catalog = load_catalog(COMPONENTS_DIR / "data")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        for folder in (BOM_DIR, COMPONENTS_DIR):
            if str(folder) in sys.path:
                sys.path.remove(str(folder))

    def setUp(self):
        from mkga_bom.collect import ProfileMarks
        from mkga.core.inspect3d import _documents

        self.open_docs = _documents(self.k)
        self.work = Path(tempfile.mkdtemp(dir=self.root))
        self.marks = ProfileMarks(self.work / "data")
        self.profile_1000 = self.create("profile-20", "20х20", 1000)
        self.profile_500 = self.create("profile-20", "20х20", 500, variant="чёрный")
        self.profile_bbox = self.custom_beam("Балка своя", 700)    # не из каталога: длина по габариту
        self.fastener = self.create("din-912", "M8", 25)
        self.marks.set(self.profile_bbox, True)
        self.subassembly = self.make_assembly("Узел.a3d", "Узел",
                                              [(self.profile_1000, 2), (self.fastener, 2)])
        self.assembly = self.make_assembly(
            "Изделие.a3d", "Изделие",
            [(self.subassembly, 2), (self.profile_1000, 1), (self.profile_500, 3),
             (self.profile_bbox, 1), (self.fastener, 4)])

    def tearDown(self):
        from mkga.core.inspect3d import _documents, _same_object

        docs = _documents(self.k)
        self.assertEqual(len(docs), len(self.open_docs))
        self.assertTrue(all(any(_same_object(doc, old) for old in self.open_docs) for doc in docs))

    def create(self, std_id: str, size: str, length: float, variant: str | None = None) -> Path:
        from mkga_components.builder import Request, create_part
        req = Request(self.catalog.standards[std_id], size, length, self.work,
                      variant=variant, open_after=False)
        return create_part(self.ctx, req).path

    def custom_beam(self, title: str, length: float) -> Path:
        from mkga.core.model3d import Part
        target = self.work / f"{title}.m3d"
        with self.store.begin("bom-live", title) as session:
            with Part.new(self.k) as part:
                with part.sketch("XOY") as sk:
                    sk.rect(0, 0, 30, 30)
                part.extrude(sk, length)
                part.set_title(title)
                part.save_as(session, target)
        return target

    def make_assembly(self, filename: str, title: str, components) -> Path:
        from mkga.core import constants as C
        doc = self.k.new_document(C.ksDocumentAssembly, False)
        target = self.work / filename
        try:
            doc.TopPart.Name = title
            doc.TopPart.Update()                  # без Update имя не сохраняется (живой v25)
            for path, count in components:
                for _ in range(count):
                    self.assertTrue(doc.TopPart.Parts.AddFromFile(str(path), True, False))
            with self.store.begin("bom-live", f"Сборка {title}") as session:
                self.k.save_as(session, doc, target)
        finally:
            self.k.close_document(doc)
        return target

    def test_quantities_profiles_and_exports(self):
        from mkga_bom import export
        from mkga_bom.collect import collect_assembly

        bom = collect_assembly(self.k, self.assembly, data_dir=self.work / "data")
        self.assertEqual(bom.errors, [])

        def row(filename):
            return next(item for item in bom.rows if Path(item.file).name == filename)

        self.assertEqual(row("Узел.a3d").quantity, 2)
        self.assertEqual(row(self.profile_1000.name).quantity, 5)
        self.assertEqual(row(self.fastener.name).quantity, 8)
        self.assertEqual(row(self.fastener.name).kind, "standard")
        self.assertEqual(row(self.fastener.name).section, "Стандартные изделия")

        profiles = {Path(item.file).name: item for item in bom.profiles}
        p1000 = profiles[self.profile_1000.name]
        p500 = profiles[self.profile_500.name]
        self.assertEqual((p1000.quantity, p500.quantity), (5, 3))
        self.assertEqual(p1000.section_key, "Профиль 20х20")
        # Каталог пишет длину в наименование («..., длина 1000 мм»): проверять не нужно.
        self.assertEqual(p1000.length_source, "catalog")
        self.assertFalse(p1000.needs_check)
        self.assertAlmostEqual(p1000.length_mm, 1000.0, delta=0.01)
        self.assertAlmostEqual(p500.length_mm, 500.0, delta=0.01)
        beam = profiles[self.profile_bbox.name]
        self.assertEqual((beam.length_source, beam.needs_check), ("bbox", True))
        self.assertAlmostEqual(beam.length_mm, 700.0, delta=0.01)
        self.assertEqual(row("Узел.a3d").name, "Узел")

        csv_data = export.to_csv(bom.rows)
        self.assertTrue(csv_data.startswith(b"\xef\xbb\xbf"))
        self.assertIn("Наименование", csv_data.decode("utf-8-sig"))
        xlsx = export.to_xlsx(export.make_sheets(bom))
        with zipfile.ZipFile(io.BytesIO(xlsx)) as archive:
            for name in archive.namelist():
                if name.endswith(".xml") or name.endswith(".rels"):
                    ET.fromstring(archive.read(name))
            self.assertIn("Покупные и стандартные",
                          archive.read("xl/workbook.xml").decode("utf-8"))
        target = self.work / "Ведомость.xlsx"
        csv_target = self.work / "Ведомость.csv"
        with self.store.begin("bom-live", "Экспорт") as session:
            export.save(session, target, xlsx)
            export.save(session, csv_target, csv_data)
        self.assertTrue(target.is_file())
        self.check_in_excel(target, csv_target, bom)

    def check_in_excel(self, xlsx_path: Path, csv_path: Path, bom) -> None:
        """Открыть оба файла в настоящем Excel (скрыто) и сверить листы, заголовки и количества."""
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            excel = win32com.client.DispatchEx("Excel.Application")
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"Excel не найден: {exc}")
        excel.Visible = False
        excel.DisplayAlerts = False
        try:
            book = excel.Workbooks.Open(str(xlsx_path), 0, True)
            try:
                names = [book.Worksheets(i).Name for i in range(1, book.Worksheets.Count + 1)]
                self.assertEqual(names[:2], ["Покупные и стандартные", "Профиль"])
                sheet = book.Worksheets(1)
                self.assertEqual(sheet.Cells(1, 1).Value, "Обозначение")
                headers = [sheet.Cells(1, c).Value for c in range(1, 12)]
                qty_col = headers.index("Количество") + 1
                quantities = {}
                row = 2
                while sheet.Cells(row, 1).Value is not None or sheet.Cells(row, 2).Value is not None:
                    quantities[str(sheet.Cells(row, 2).Value)] = sheet.Cells(row, qty_col).Value
                    row += 1
                fastener = next(r for r in bom.rows if r.kind == "standard")
                self.assertEqual(quantities.get(fastener.name), 8.0, quantities)   # число, а не текст
            finally:
                book.Close(False)
            # CSV как при двойном щелчке у русского Excel: разделитель «;» из региональных настроек.
            book = excel.Workbooks.Open(str(csv_path), 0, True, None, None, None, None, None, None, None,
                                        None, None, None, True)
            try:
                sheet = book.Worksheets(1)
                self.assertEqual(sheet.Cells(1, 1).Value, "Обозначение")      # BOM понят, кириллица цела
                self.assertEqual(sheet.Cells(1, 2).Value, "Наименование")     # «;» разделяет столбцы
            finally:
                book.Close(False)
        finally:
            excel.Quit()

    def test_tab_collects_active_assembly_cuts_and_exports(self):
        """Как у человека: вкладка хаба, рабочие потоки окна, активная (открытая) сборка, экспорт."""
        import tkinter as tk
        from mkga.core.versions import check_version
        from mkga.runner import open_in_tab

        class Handle:
            def set_title(self, title): pass
            def set_dirty(self, dirty): pass
            def on_close(self, callback): pass

        root = tk.Tk()
        self.addCleanup(root.destroy)
        frame = tk.Frame(root)
        frame.pack(fill="both", expand=True)
        tab = open_in_tab(BOM_DIR, frame, tab=Handle(), data_root=self.work / "tabdata", log=lambda s: None)
        win = tab
        self.addCleanup(lambda: tab.close())
        win.ask = lambda *args, **kwargs: True
        win.ctx.confirm = win.ask     # контекст запомнил исходный обработчик при открытии вкладки
        win.ctx.backups = self.store

        doc = self.k.app7.Documents.Open(str(self.assembly), True, True)   # видимая, только чтение
        try:
            win.assembly_var.set("")                       # пусто: взять активную сборку
            win.run_in_background(lambda ctx: win._collect(ctx, {"path": ""}), "Сбор")
            win.wait_idle(300)
            log = win.log_text.get("1.0", "end")
            self.assertIsNotNone(win.bom, log)
            self.assertNotIn("Не удалось", log, log)
            names = {Path(r.file).name: r.quantity for r in win.bom.rows}
            self.assertEqual(names[self.fastener.name], 8, names)
            self.assertEqual(len(win.purchased_tree.get_children()), 1)
            self.assertGreaterEqual(len(win.profile_tree.get_children()), 3)

            values = win._cut_values()
            self.assertIsNotNone(values)
            win.run_in_background(lambda ctx: win._run_cut(ctx, values), "Раскрой")
            win.wait_idle(60)
            self.assertIn("Купить хлыстов", win.cut_summary_var.get())
            self.assertTrue(win.cutting_tree.get_children())

            target = self.work / "Из вкладки.xlsx"
            values = ("xlsx", str(target), win.bom, dict(win.plans))
            win.run_in_background(lambda ctx: win._export(ctx, values), "Экспорт")
            win.wait_idle(60)
            log = win.log_text.get("1.0", "end")
            self.assertTrue(target.is_file(), log)
            verdict = check_version(self.k.version, win.ctx.tested_versions)
            self.assertEqual(log.count(verdict.message), 1, log)
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
