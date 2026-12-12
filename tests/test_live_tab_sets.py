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
        self._place_and_undo(((8, 5), (-8, -5)))

    def test_place_and_undo_from_one_circular_edge(self):
        self._place_and_undo(((8, 5),), circular_edges=True)

    def test_place_and_undo_from_three_circular_edges(self):
        self._place_and_undo(((8, 5), (-8, -5), (-8, 5)), circular_edges=True)

    def _place_and_undo(self, points, *, circular_edges=False):
        import tkinter as tk
        from mkga.core import com_iface, selection
        from mkga.core import constants as C
        from mkga.core.assembly import _axes, _origin
        from mkga.core.kompas import connect
        from mkga.core.model3d import Part
        from mkga.core.safe_io import BackupStore
        from mkga.runner import open_in_tab

        tmp = Path(tempfile.mkdtemp(prefix="mkga-live-tab-sets-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        k = connect()
        plate_path = tmp / "plate.m3d"
        store = BackupStore(tmp / "store", trash=lambda p: p.unlink())
        with store.begin("live", "плита") as session:
            with Part.new(k) as part:
                with part.sketch("XOY") as sk:
                    sk.rect(-20, -15, 40, 30)
                part.extrude(sk, 10)
                with part.sketch("XOY") as sk:
                    for x, y in points:
                        sk.circle(x, y, 3.3)
                part.cut_extrude(sk, direction="both")
                part.save_as(session, plate_path)

        root = tk.Tk()
        self.addCleanup(root.destroy)
        frame = tk.Frame(root)
        frame.pack(fill="both", expand=True)
        tab = open_in_tab(MOD_DIR, frame, tab=_TabHandle(), data_root=tmp / "data", log=lambda s: None)
        win = tab.win
        win.ctx.backups = store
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
            if circular_edges:
                edges = com_iface.get(plate, "IFeature7", "ModelObjects", C.o3d_edge)
                holes = [e for e in edges if e.IsCircle and selection.describe(e, top)["axis_point"][2] == 10.0]
                topf = com_iface.get(top, "IAuxiliaryGeomContainer", "Planes3D").Add(C.o3d_planeOffset)
                topf.BasePlane = top.DefaultObject(C.o3d_planeXOY)
                topf.Offset = 10.0
                self.assertTrue(topf.Update())
            self.assertEqual(len(holes), len(points))
            manager = com_iface.get(doc, "IKompasDocument3D", "SelectionManager")
            manager.Select(holes + [topf])

            win._read_selection()                                     # статус выделения в этом потоке
            win.wait_idle(10)
            self.assertIn("можно ставить", win.sets_status_var.get())
            win._place_selected()
            win.wait_idle(180)
            log = win.log_text.get("1.0", "end")
            self.assertNotIn("Ошибка", log, log)
            expected_count = len(points) * 3
            self.assertEqual(int(doc.TopPart.Parts.Count), 1 + expected_count, log)
            self.assertEqual(len(win._last_components["files"]), expected_count)
            actual = []
            for i in range(1, expected_count + 1):
                raw = top.Parts.Part(i)
                actual.append(tuple(round(value, 4) for value in _origin(raw)))
                self.assertEqual(tuple(round(value, 6) for value in _axes(raw)[1]), (0.0, 0.0, 1.0))
            from mkga_components import sets
            offsets = sets.offsets(win.catalog.standards, win._selected_set)
            self.assertCountEqual(actual, [(x, y, round(10.0 + offset, 4)) for x, y in points for offset in offsets])

            win._undo_place()                                         # другой рабочий поток
            win.wait_idle(60)
            log = win.log_text.get("1.0", "end")
            self.assertIn(f"удалено компонентов {expected_count}", log, log)
            self.assertEqual(int(doc.TopPart.Parts.Count), 1)
            self.assertEqual(log.count("версия"), 1, log)             # версия КОМПАС в журнале один раз
        finally:
            doc.Close(0)


if __name__ == "__main__":
    unittest.main()
