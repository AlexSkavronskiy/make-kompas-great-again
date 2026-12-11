"""ЖИВАЯ проверка расстановки набора из ВКЛАДКИ хаба (как у человека): `runner.open_in_tab` + рабочие потоки окна.

Ловит то, чего не видит `test_live_fastener_sets` (там всё в одном потоке): подключение вкладки
(посредник без `_oleobj_` ломал `com_iface`, 11.12.2026) и отмену, которая брала COM-объекты
завершённого потока (0x8001010E).

    MKGA_LIVE_KOMPAS=1 python -m unittest tests.test_live_tab_sets -v

Показывает окно вкладки и открывает видимую сборку (выделение читается из активного документа);
пишет только во временную папку, сборка закрывается без сохранения.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "components"


class _TabHandle:
    def set_title(self, title): pass
    def set_dirty(self, dirty): pass
    def on_close(self, callback): pass


@unittest.skipUnless(LIVE, "нужен запущенный КОМПАС (MKGA_LIVE_KOMPAS=1)")
class LiveTabSetTests(unittest.TestCase):
    def test_place_and_undo_from_the_catalog_tab(self):
        import tkinter as tk
        from mkga.core import com_iface, selection
        from mkga.core import constants as C
        from mkga.core.kompas import connect
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        from mkga.runner import open_in_tab

        tmp = Path(tempfile.mkdtemp(prefix="mkga-live-tab-sets-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        k = connect()
        plate_path = tmp / "plate.m3d"
        with BackupStore(tmp / "store", trash=lambda p: p.unlink()).begin("live", "плита") as session:
            with Part.new(k) as part:
                with part.sketch("XOY") as sk:
                    sk.rect(-20, -15, 40, 30)
                part.extrude(sk, 10)
                with part.sketch("XOY") as sk:
                    sk.circle(8, 5, 3.3)
                    sk.circle(-8, -5, 3.3)
                part.cut_extrude(sk, direction="both")
                part.save_as(session, plate_path)

        root = tk.Tk()
        self.addCleanup(root.destroy)
        frame = tk.Frame(root)
        frame.pack(fill="both", expand=True)
        tab = open_in_tab(MOD_DIR, frame, tab=_TabHandle(), data_root=tmp / "data", log=lambda s: None)
        win = tab.win
        self.addCleanup(lambda: tab.close())
        win.folder_var.set(str(tmp / "parts"))
        (tmp / "parts").mkdir()
        win._toggle_sets()
        win.set_name_var.set(win._fastener_sets[1].name)        # шайба + гровер + винт M6
        win._refresh_sets()

        doc = k.app7.Documents.Add(C.ksDocumentAssembly, True)    # видимая: окно читает активный документ
        try:
            top = doc.TopPart
            plate = top.Parts.AddFromFile(str(plate_path), True, False)
            plate.Fixed = True
            faces = list(com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_face))
            info = [(f, selection.describe(f, top)) for f in faces]
            holes = [f for f, d in info if d.get("surface") == "cylinder"]
            topf = next(f for f, d in info if d.get("surface") == "plane" and d["normal"][2] > 0.5)
            manager = com_iface.get(doc, "IKompasDocument3D", "SelectionManager")
            manager.Select(holes + [topf])

            win._read_selection()                                     # статус выделения в этом потоке
            win.wait_idle(10)
            self.assertIn("можно ставить", win.sets_status_var.get())
            win._place_selected()
            win.wait_idle(180)
            log = win.log_text.get("1.0", "end")
            self.assertNotIn("Ошибка", log, log)
            self.assertEqual(int(doc.TopPart.Parts.Count), 7, log)
            self.assertEqual(len(win._last_components["files"]), 6)

            win._undo_place()                                         # другой рабочий поток
            win.wait_idle(60)
            log = win.log_text.get("1.0", "end")
            self.assertIn("удалено компонентов 6", log, log)
            self.assertEqual(int(doc.TopPart.Parts.Count), 1)
            self.assertEqual(log.count("версия"), 1, log)             # версия КОМПАС в журнале один раз
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
