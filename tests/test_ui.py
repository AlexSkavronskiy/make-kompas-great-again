"""Тесты окна мода и демо. Нужен дисплей (Windows или Linux с X): без него тесты пропускаются."""

import gc
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import tkinter as tk
except ImportError:  # на некоторых Linux tkinter не установлен
    tk = None


def display_available() -> bool:
    if tk is None:
        return False
    try:
        r = tk.Tk()
        r.destroy()
        return True
    except tk.TclError:
        return False


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class DemoWindowTests(unittest.TestCase):
    def setUp(self):
        from mkga.ui.demo import build_demo
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.win = build_demo(fake_kompas=True, base_dir=self.base, auto_check=False)
        self.undo, self.preview, self.apply = self.win._actions.winfo_children()  # порядок кнопок в демо

    def tearDown(self):
        self.win.close()
        del self.win, self.preview, self.apply, self.undo
        gc.collect()  # объекты Tk должны быть удалены здесь, в главном потоке
        self._tmp.cleanup()

    def log(self) -> str:
        return self.win.log_text.get("1.0", "end")

    def rows(self):
        return [self.win.changes_tree.item(i, "values") for i in self.win.changes_tree.get_children()]

    def test_check_kompas_shows_version_and_edition(self):
        self.win.check_kompas()
        self.win.wait_idle()
        text = self.win._kompas_var.get()
        self.assertIn("24.0.3.0", text)
        self.assertIn("Фейковая деталь.m3d", self.log())

    def test_close_with_a_pending_widget_timer_destroys_the_window(self):
        # регресс: root.after_cancel удалял команду таймера виджета, destroy падал, окно оставалось живым
        import tkinter as tk
        from mkga.ui.demo import build_demo
        win = build_demo(fake_kompas=True, base_dir=self.base / "second", auto_check=False)
        win.log_text.after(60_000, lambda: None)
        win.close()
        with self.assertRaises(tk.TclError):
            win.root.winfo_exists()

    def test_preview_lists_changes_and_writes_nothing(self):
        self.preview.invoke()
        self.win.wait_idle()
        self.assertEqual([r[0] for r in self.rows()], ["Создать", "Изменить"])
        self.assertFalse((self.base / "files" / "Новый файл.txt").exists())
        self.assertEqual((self.base / "files" / "Сборка.txt").read_text(encoding="utf-8"), "исходное содержимое\n")

    def test_apply_then_undo_restores_files(self):
        self.apply.invoke()
        self.win.wait_idle()
        new = self.base / "files" / "Новый файл.txt"
        existing = self.base / "files" / "Сборка.txt"
        self.assertTrue(new.exists())
        self.assertEqual(existing.read_text(encoding="utf-8"), "изменённое содержимое\n")
        self.undo.invoke()
        self.win.wait_idle()
        self.assertFalse(new.exists())
        self.assertEqual(existing.read_text(encoding="utf-8"), "исходное содержимое\n")
        self.assertEqual(self.rows(), [])
        self.assertIn("Откат выполнен", self.log())

    def test_buttons_disabled_while_busy_and_enabled_after(self):
        import threading
        gate = threading.Event()
        self.win.run_in_background(lambda ctx: gate.wait(30), "долго")
        # состояние кнопок выставляется синхронно, поэтому проверка не зависит от скорости отрисовки окна
        self.assertTrue(self.apply.instate(["disabled"]))
        self.assertTrue(self.preview.instate(["disabled"]))
        gate.set()
        self.win.wait_idle()
        self.assertFalse(self.apply.instate(["disabled"]))

    def test_action_error_is_logged_and_window_survives(self):
        def boom(ctx):
            raise RuntimeError("мод сломался")

        self.win.run_in_background(boom, "сбой")
        self.win.wait_idle()
        self.assertIn("мод сломался", self.log())
        self.assertIn("ошибка", self.win._status_var.get())
        self.assertTrue(self.win.root.winfo_exists())

    def test_version_warning_asks_user_in_main_thread(self):
        self.win.ctx.tested_versions = [23]  # КОМПАС v24 «новее проверенного»: нужно подтверждение
        with mock.patch("mkga.ui.base.messagebox.askyesno", return_value=True) as ask:
            self.win.check_kompas()
            self.win.wait_idle()
        self.assertEqual(ask.call_count, 1)
        self.assertIn("24.0.3.0", self.win._kompas_var.get())

    def test_version_warning_declined_blocks_connection(self):
        self.win.ctx.tested_versions = [23]
        with mock.patch("mkga.ui.base.messagebox.askyesno", return_value=False):
            self.win.check_kompas()
            self.win.wait_idle()
        self.assertIn("не подключён", self.win._kompas_var.get())
        self.assertIn("Подтверждения не получено", self.log())


@unittest.skipIf(tk is None, "tkinter не установлен")
class ThemeTests(unittest.TestCase):
    def test_enable_dpi_awareness_is_safe_everywhere(self):
        from mkga.ui.theme import enable_dpi_awareness
        self.assertIn(enable_dpi_awareness(), (True, False))

    @unittest.skipUnless(display_available(), "нет дисплея для tkinter")
    def test_widget_background_never_leaves_parent_colour(self):
        # Регресс: при открытии списка комбобокса (состояние pressed) clam красил углы серым.
        from tkinter import ttk
        from mkga.ui.theme import DARK, LIGHT, apply_theme
        for palette in (LIGHT, DARK):
            root = tk.Tk()
            try:
                apply_theme(root, palette)
                style = ttk.Style(root)
                for prefix, around in (("", palette.bg), ("Card.", palette.surface)):
                    for base in ("TButton", "Primary.TButton", "Ghost.TButton", "TEntry", "TCombobox",
                                 "Horizontal.TProgressbar", "PillOk.TLabel", "PillError.TLabel", "PillMuted.TLabel",
                                 "PillAccent.TLabel", "Nav.TButton", "NavActive.TButton",
                                 "TCheckbutton", "TRadiobutton"):
                        for state in ("active", "pressed", "focus", "readonly", "disabled", "selected"):
                            got = str(style.lookup(prefix + base, "background", [state]))
                            self.assertEqual(got.lower(), around.lower(), f"{palette.name} {prefix}{base} {state}")
            finally:
                root.destroy()

    @unittest.skipUnless(display_available(), "нет дисплея для tkinter")
    def test_px_scales_with_dpi_and_theme_applies(self):
        from mkga.ui.theme import apply_theme
        root = tk.Tk()
        try:
            theme = apply_theme(root)
            expected = round(12 * root.winfo_fpixels("1i") / 96)
            self.assertEqual(theme.px(12), expected)
            self.assertGreaterEqual(theme.pad, 1)
        finally:
            root.destroy()


def _photo_png(photo) -> bytes:
    """Пиксели картинки Tk (с альфа-каналом) как PNG, закодированный самим Tk: одинаковые пиксели дают одинаковые байты."""
    data = photo.tk.call(photo.name, "data", "-format", "png")
    return data if isinstance(data, bytes) else str(data).encode()


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class ThemeImageTests(unittest.TestCase):
    """Ускорение первого кадра (T03) не меняет ни одного пикселя картинок темы."""

    def test_stretch_by_tk_matches_python_stretch(self):
        from mkga.ui.raster import Image
        from mkga.ui.theme import make_photo
        root = tk.Tk()
        try:
            box = Image(34, 34)
            box.flood("#F3F4F7")
            box.rrect(0, 0, 34, 34, 16, "#FFFFFF", "#2563EB", 2)
            thumb = Image(24, 20)
            thumb.rrect(6, 0, 12, 20, 6.0, "#999999")         # ползунок: прозрачные края, растёт только вдоль полосы
            for im, stretch in ((box, (16, 352, 352)), (box, (16, 34, 100)), (thumb, (7, 24, 200)), (thumb, (7, 200, 20))):
                with self.subTest(size=stretch):
                    fast = make_photo(root, im, stretch)
                    slow = tk.PhotoImage(master=root, data=im.stretched(*stretch).to_base64_png())
                    self.assertEqual((fast.width(), fast.height()), stretch[1:])
                    self.assertEqual(_photo_png(fast), _photo_png(slow))
        finally:
            root.destroy()

    def test_theme_pictures_same_with_and_without_mask_cache(self):
        """Кэш масок фигур: картинки темы байт в байт как без кэша (холодный и тёплый кэш, обе палитры)."""
        from mkga.ui import raster
        from mkga.ui.theme import DARK, LIGHT, apply_theme
        original = raster.Image.coverage

        def pictures(palette, *, cache: bool) -> list[bytes]:
            root = tk.Tk()
            try:
                if cache:
                    theme = apply_theme(root, palette)
                else:
                    with mock.patch.object(raster.Image, "coverage", lambda self, sdf, key=None: original(self, sdf, None)):
                        theme = apply_theme(root, palette)
                return [_photo_png(ph) for ph in theme.images]
            finally:
                root.destroy()

        for palette in (LIGHT, DARK):
            with self.subTest(palette=palette.name):
                uncached = pictures(palette, cache=False)
                raster.clear_masks()
                self.assertEqual(pictures(palette, cache=True), uncached)     # холодный кэш
                self.assertEqual(pictures(palette, cache=True), uncached)     # тёплый кэш


class BenchHelpersTests(unittest.TestCase):
    def test_size_ladder_goes_up_and_back_within_bounds(self):
        from mkga.ui.bench import size_ladder
        ladder = size_ladder(100, 80, 500, 400, 4)
        self.assertEqual(ladder[0], (100, 80))
        self.assertEqual(ladder[4], (500, 400))
        self.assertEqual(ladder[-1], (100, 80))
        self.assertEqual(len(ladder), 9)
        self.assertTrue(all(100 <= w <= 500 and 80 <= h <= 400 for w, h in ladder))

    def test_summarize_reports_median_p95_and_max(self):
        from mkga.ui.bench import summarize
        res = summarize([float(x) for x in range(1, 101)])
        self.assertEqual(res["steps"], 100)
        self.assertEqual(res["max_ms"], 100.0)
        self.assertGreaterEqual(res["p95_ms"], 95.0)
        self.assertAlmostEqual(res["median_ms"], 50.5)

    def test_bench_mode_is_off_without_env(self):
        import os
        from mkga.ui import bench
        old = os.environ.pop(bench.ENV_FLAG, None)
        try:
            self.assertFalse(bench.enabled())
        finally:
            if old is not None:
                os.environ[bench.ENV_FLAG] = old


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class FirstFrameBenchTests(unittest.TestCase):
    """T03: замер первого кадра по частям (`bench.first_frame`, `measure_window(steps=0)`)."""

    def test_first_frame_is_measured_by_parts(self):
        import os
        from mkga.ui import bench
        from mkga.ui.demo import build_demo
        with tempfile.TemporaryDirectory() as tmp:
            win = build_demo(fake_kompas=True, base_dir=Path(tmp), auto_check=False)
            try:
                with mock.patch.dict(os.environ, {bench.ENV_T0: "0"}):
                    res = bench.measure_window(win, "demo", steps=0)
            finally:
                win.close()
                del win
                gc.collect()
        for key in ("theme_ms", "build_ms", "first_update_ms", "first_frame_ms", "since_launch_ms"):
            self.assertGreaterEqual(res[key], 0.0, key)
        self.assertAlmostEqual(res["first_frame_ms"], res["theme_ms"] + res["build_ms"] + res["first_update_ms"], delta=0.5)
        self.assertNotIn("median_ms", res)                 # steps=0: без лесенки размеров


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class ClippedWidgetsTests(unittest.TestCase):
    """T05: детектор обрезания `find_clipped_widgets` на искусственном окне."""

    def make(self, width, height):
        from tkinter import ttk
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry(f"{width}x{height}+0+0")
        frame = ttk.Frame(root)
        frame.pack(fill="both", expand=True)
        label = ttk.Label(frame, text="Очень длинная подпись, которой нужно много места")
        label.pack(side="left")
        root.update()
        return root, frame, label

    def test_roomy_window_has_no_clipped_widgets(self):
        from mkga.ui.bench import find_clipped_widgets
        root, _, _ = self.make(800, 200)
        self.assertEqual(find_clipped_widgets(root), [])

    def test_narrow_window_reports_the_clipped_label(self):
        from mkga.ui.bench import find_clipped_widgets
        root, _, label = self.make(800, 200)
        root.geometry("120x200")
        root.update()
        problems = find_clipped_widgets(root)
        self.assertTrue(any(str(label) in line and "меньше нужного" in line for line in problems), problems)

    def test_widget_outside_its_parent_is_reported(self):
        from tkinter import ttk
        from mkga.ui.bench import find_clipped_widgets
        root, frame, _ = self.make(800, 200)
        box = ttk.Frame(frame, width=300, height=40)
        box.place(x=700, y=0)                              # торчит за правый край родителя
        root.update()
        problems = find_clipped_widgets(root)
        self.assertTrue(any(str(box) in line and "выходит за границы" in line for line in problems), problems)

    def test_flexible_widgets_and_skipped_ones_are_not_reported(self):
        from mkga.ui.bench import find_clipped_widgets
        root, frame, label = self.make(800, 200)
        canvas = tk.Canvas(frame, width=500, height=300)   # запрос больше окна, но холст растягиваемый
        canvas.pack(side="left")
        root.update()
        self.assertFalse(any(str(canvas) in line and "меньше нужного" in line for line in find_clipped_widgets(root)))
        root.geometry("120x200")
        root.update()
        self.assertEqual([l for l in find_clipped_widgets(root, skip=(frame,)) if str(frame) in l], [])


if __name__ == "__main__":
    unittest.main()
