"""Значки модов (T09): поле `icon` манифеста, чтение и уменьшение PNG, выбор значка окном и хабом.

Окна проверяются только при наличии дисплея (без него тесты окон пропускаются). Что Windows показывает в панели задач
(WM_SETICON, AppUserModelID), здесь не проверить: это ручная проверка на собранном exe (docs/tasks/T09-mod-icons.md).
"""

import json
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from mkga import png
from mkga.installer import InstallError, install_zip, list_installed
from mkga.manifest import (ICON_MAX_BYTES, ManifestError, check_icon_file, load_manifest, parse_manifest)
from mkga.release import ReleaseError, build_release
from mkga.runner import ModContext, run_mod_dir
from mkga.ui import mod_icon, raster
from mkga.ui.base import _set_app_user_model_id, app_user_model_id
from tests.helpers import good_manifest, make_zip
from tests.test_ui import display_available

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ("components", "versions", "agent", "bom")


def icon_png(size: int = 32, color: str = "#2563EB") -> bytes:
    img = raster.Image(size, size)
    img.rrect(0, 0, size, size, size * 0.22, color)
    return img.to_png()


def chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def raw_png(w: int, h: int, rows: list[bytes], *, ctype: int = 6, depth: int = 8, interlace: int = 0,
            extra: bytes = b"") -> bytes:
    """PNG из уже отфильтрованных строк (первый байт строки это тип фильтра)."""
    head = struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, interlace)
    return (png.SIGNATURE + chunk(b"IHDR", head) + extra + chunk(b"IDAT", zlib.compress(b"".join(rows)))
            + chunk(b"IEND", b""))


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def filtered(rows: list[bytes], kind: int, bpp: int) -> list[bytes]:
    """Отфильтровать строки PNG фильтром kind (как это делает кодировщик)."""
    out, prev = [], bytes(len(rows[0]))
    for row in rows:
        f = bytearray()
        for i, x in enumerate(row):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pred = (0, a, b, (a + b) >> 1, _paeth(a, b, c))[kind]
            f.append((x - pred) & 255)
        out.append(bytes([kind]) + bytes(f))
        prev = row
    return out


class ManifestIconFieldTests(unittest.TestCase):
    def test_optional_and_normalized(self):
        self.assertEqual(parse_manifest(good_manifest()).icon, "")
        self.assertEqual(parse_manifest(good_manifest(icon="icon.png")).icon, "icon.png")
        self.assertEqual(parse_manifest(good_manifest(icon="img\\Logo.PNG")).icon, "img/Logo.PNG")

    def test_bad_values_are_refused(self):
        for bad in ("", "  ", "/abs/icon.png", "\\icon.png", "C:/icon.png", "c:icon.png", "../icon.png",
                    "img/../../icon.png", "icon.jpg", "icon", "a/" * 120 + "i.png", 5, None, ["icon.png"]):
            with self.assertRaises(ManifestError, msg=repr(bad)):
                parse_manifest(good_manifest(icon=bad))


class IconFileCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.mod = Path(self._tmp.name) / "mod"
        self.mod.mkdir()
        (self.mod / "main.py").write_text("def run(ctx):\n    return ctx.mod_id\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, data: bytes, name: str = "icon.png", **manifest) -> Path:
        (self.mod / name).parent.mkdir(parents=True, exist_ok=True)
        (self.mod / name).write_bytes(data)
        (self.mod / "mkga-mod.json").write_text(json.dumps(good_manifest(icon=name, **manifest)), encoding="utf-8")
        return self.mod / name

    def check(self):
        return check_icon_file(self.mod, load_manifest(self.mod))

    def test_good_icon(self):
        path = self.write(icon_png(32), "img/icon.png")
        self.assertEqual(self.check(), path.resolve())
        self.assertEqual(load_manifest(self.mod, check_files=True).icon, "img/icon.png")

    def test_without_field_nothing_to_check(self):
        (self.mod / "mkga-mod.json").write_text(json.dumps(good_manifest()), encoding="utf-8")
        self.assertIsNone(self.check())

    def test_bad_files_are_refused(self):
        rgba_row = b"\x00" + b"\x00\x00\x00\xff" * 32
        cases = {
            "нет файла": None,
            "не PNG": b"GIF89a" + b"\x00" * 64,
            "не квадрат": raw_png(32, 16, [rgba_row] * 16),
            "слишком мал": icon_png(8),
            "слишком велик": raw_png(300, 300, [b"\x00" + b"\x00" * 1200] * 300),
            "16 бит": raw_png(32, 32, [b"\x00" + b"\x00" * 256] * 32, depth=16),
            "чересстрочный": raw_png(32, 32, [rgba_row] * 32, interlace=1),
            "файл велик": icon_png(32)[:-12] + chunk(b"zzZz", b"\x00" * ICON_MAX_BYTES) + chunk(b"IEND", b""),
        }
        for title, data in cases.items():
            with self.subTest(title):
                if data is None:
                    (self.mod / "mkga-mod.json").write_text(json.dumps(good_manifest(icon="nope.png")),
                                                            encoding="utf-8")
                else:
                    self.write(data)
                with self.assertRaises(ManifestError):
                    self.check()
                with self.assertRaises(ManifestError):
                    load_manifest(self.mod, check_files=True)

    @unittest.skipIf(os.name == "nt", "символьные ссылки на Windows требуют прав")
    def test_link_out_of_mod_dir_is_refused(self):
        outside = Path(self._tmp.name) / "outside.png"
        outside.write_bytes(icon_png(32))
        (self.mod / "icon.png").symlink_to(outside)
        (self.mod / "mkga-mod.json").write_text(json.dumps(good_manifest(icon="icon.png")), encoding="utf-8")
        with self.assertRaisesRegex(ManifestError, "вне папки мода"):
            self.check()

    def test_installed_mod_with_broken_icon_stays_listed(self):
        # хаб не теряет мод из-за значка: окно возьмёт значок по умолчанию
        mods = Path(self._tmp.name)
        self.write(b"not a png")
        self.assertEqual([m.id for m in list_installed(mods)], ["demo-mod"])
        choice = mod_icon.choose_icon(self.mod, "demo-mod")
        self.assertEqual(choice.kind, mod_icon.BADGE)
        self.assertIn("значок", choice.problem)

    def test_install_and_pack_refuse_a_broken_icon(self):
        tmp = Path(self._tmp.name)
        z = make_zip(tmp / "m.zip", good_manifest(icon="icon.png"), extra={"icon.png": b"not a png"})
        with self.assertRaisesRegex(InstallError, "icon"):
            install_zip(z, tmp / "mods")
        self.write(b"not a png")
        with self.assertRaisesRegex(ReleaseError, "icon"):
            build_release(self.mod, tmp / "dist")

    def test_install_and_pack_accept_a_good_icon(self):
        tmp = Path(self._tmp.name)
        self.write(icon_png(64))
        info = build_release(self.mod, tmp / "dist")
        manifest = install_zip(info.path, tmp / "mods")
        self.assertEqual(manifest.icon, "icon.png")
        self.assertTrue((tmp / "mods" / "demo-mod" / "icon.png").is_file())


class BundledModIconsTests(unittest.TestCase):
    def test_bundled_mods_have_valid_256_icons(self):
        for mod_id in BUNDLED:
            with self.subTest(mod_id):
                mod_dir = ROOT / "mods" / mod_id
                manifest = load_manifest(mod_dir, check_files=True)
                self.assertEqual(manifest.icon, "icon.png")
                header = png.read_header((mod_dir / "icon.png").read_bytes())
                self.assertEqual((header.width, header.height), (256, 256))
                choice = mod_icon.choose_icon(mod_dir, mod_id)
                self.assertEqual((choice.kind, choice.problem), (mod_icon.FILE, ""))

    def test_bundled_icons_differ_and_have_transparent_corners(self):
        keys = set()
        for mod_id in BUNDLED:
            px = png.decode((ROOT / "mods" / mod_id / "icon.png").read_bytes())
            self.assertEqual(px.rgba[3], 0)                                  # скруглённый угол прозрачен
            centre = (128 * 256 + 128) * 4
            self.assertEqual(px.rgba[centre + 3], 255)
            keys.add(mod_icon.choose_icon(ROOT / "mods" / mod_id, mod_id).key)
        self.assertEqual(len(keys), len(BUNDLED))


class PngTests(unittest.TestCase):
    def test_roundtrip_of_raster_png(self):
        data = icon_png(40, "#C2410C")
        px = png.decode(data)
        self.assertEqual((px.width, px.height, len(px.rgba)), (40, 40, 40 * 40 * 4))
        self.assertEqual(px.rgba[(20 * 40 + 20) * 4:(20 * 40 + 20) * 4 + 4], bytes((0xC2, 0x41, 0x0C, 255)))
        self.assertEqual(png.decode(png.encode(px)), px)

    def test_all_row_filters(self):
        rows = [bytes((x * 7 + y * 13 + c * 50) % 256 for x in range(5) for c in range(4)) for y in range(4)]
        for kind in range(5):
            with self.subTest(filter=kind):
                px = png.decode(raw_png(5, 4, filtered(rows, kind, 4)))
                self.assertEqual(px.rgba, b"".join(rows))

    def test_other_color_types(self):
        gray = png.decode(raw_png(2, 1, [b"\x00\x10\x80"], ctype=0))
        self.assertEqual(gray.rgba, bytes((16, 16, 16, 255, 128, 128, 128, 255)))
        rgb = png.decode(raw_png(1, 1, [b"\x00\x01\x02\x03"], ctype=2))
        self.assertEqual(rgb.rgba, bytes((1, 2, 3, 255)))
        ga = png.decode(raw_png(1, 1, [b"\x00\x40\x7f"], ctype=4))
        self.assertEqual(ga.rgba, bytes((64, 64, 64, 127)))
        pal = png.decode(raw_png(2, 1, [b"\x00\x01\x00"], ctype=3,
                                 extra=chunk(b"PLTE", b"\xff\x00\x00\x00\xff\x00") + chunk(b"tRNS", b"\x80")))
        self.assertEqual(pal.rgba, bytes((0, 255, 0, 255, 255, 0, 0, 128)))

    def test_corrupted_png(self):
        good = icon_png(16)
        for bad in (b"", b"\x89PNG", good[:40], good[:30] + b"\x00" + good[31:]):
            with self.assertRaises(png.PngError):
                png.decode(bad)

    def test_downscale_averages_without_dark_fringe(self):
        # красный непрозрачный и полностью прозрачный чёрный: в среднем красный с половинной альфой, не тёмно-красный
        px = png.Pixels(2, 1, bytes((255, 0, 0, 255, 0, 0, 0, 0)))
        self.assertEqual(png.Downscaler(px).size(1, 1).rgba, bytes((255, 0, 0, 128)))
        big = png.decode(icon_png(256))
        scaler = png.Downscaler(big)
        for size in (64, 48, 32, 20, 16):
            small = scaler.size(size)
            self.assertEqual((small.width, small.height), (size, size))
            mid = (size // 2 * size + size // 2) * 4
            self.assertEqual(small.rgba[mid:mid + 4], bytes((0x25, 0x63, 0xEB, 255)))
        self.assertEqual(scaler.size(300).width, 300)          # увеличение «ближайшим пикселем», без ошибки


class IconChoiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_hub_and_windows_without_mod_get_the_mkga_icon(self):
        for mod_id in ("hub", "", "app"):
            self.assertEqual(mod_icon.choose_icon(self.tmp, mod_id).kind, mod_icon.MKGA)
        ctx = ModContext(mod_dir=self.tmp, data_dir=self.tmp / "d", mod_id="hub")
        self.assertEqual(mod_icon.choose_for_context(ctx).kind, mod_icon.MKGA)

    def test_mod_without_icon_gets_a_badge(self):
        (self.tmp / "mkga-mod.json").write_text(json.dumps(good_manifest()), encoding="utf-8")
        self.assertEqual(mod_icon.choose_icon(self.tmp, "demo-mod").kind, mod_icon.BADGE)
        self.assertEqual(mod_icon.choose_icon(self.tmp / "nowhere", "demo-mod").kind, mod_icon.BADGE)

    def test_icon_from_zip_of_a_bundled_mod(self):
        z = make_zip(self.tmp / "m.zip", good_manifest(icon="icon.png"), prefix="demo/",
                     extra={"demo/icon.png": icon_png(32)})
        choice = mod_icon.choose_from_zip(z, "demo-mod")
        self.assertEqual((choice.kind, choice.data), (mod_icon.FILE, icon_png(32)))
        plain = make_zip(self.tmp / "p.zip", good_manifest())
        self.assertEqual(mod_icon.choose_from_zip(plain, "demo-mod").kind, mod_icon.BADGE)
        broken = make_zip(self.tmp / "b.zip", good_manifest(icon="icon.png"), extra={"icon.png": b"xx"})
        self.assertEqual(mod_icon.choose_from_zip(broken, "demo-mod").kind, mod_icon.BADGE)
        self.assertEqual(mod_icon.choose_from_zip(self.tmp / "missing.zip", "demo-mod").kind, mod_icon.BADGE)

    def test_badge_colour_is_stable_readable_and_varies(self):
        ids = [f"mod-{i}" for i in range(60)] + ["components", "versions", "agent", "a1"]
        colours = {mod_id: mod_icon.badge_color(mod_id) for mod_id in ids}
        self.assertEqual(colours["components"], mod_icon.badge_color("components"))
        for c in colours.values():
            rgb = tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
            self.assertGreaterEqual(mod_icon._contrast_with_white(rgb), 4.5)
        self.assertGreater(len(set(colours.values())), 50)

    def test_every_first_letter_has_a_glyph_and_renders(self):
        self.assertEqual(set(mod_icon.GLYPHS), set("abcdefghijklmnopqrstuvwxyz"))
        img = mod_icon.draw_badge("zeta", 64)
        self.assertEqual(img.alpha_at(0, 0), 0.0)
        whites = sum(img.rgba_at(x, y)[:3] == (255, 255, 255) for x in range(64) for y in range(64))
        self.assertGreater(whites, 100)                                       # буква нарисована

    def test_png_of_each_kind_and_size(self):
        (self.tmp / "icon.png").write_bytes(icon_png(256))
        (self.tmp / "mkga-mod.json").write_text(json.dumps(good_manifest(icon="icon.png")), encoding="utf-8")
        choices = [mod_icon.choose_icon(self.tmp, "demo-mod"), mod_icon.IconChoice(mod_icon.BADGE, "demo-mod"),
                   mod_icon.IconChoice(mod_icon.MKGA, "hub")]
        self.assertEqual([c.kind for c in choices], [mod_icon.FILE, mod_icon.BADGE, mod_icon.MKGA])
        for choice in choices:
            for size in (16, 20, 32, 40, 48, 64):
                header = png.read_header(mod_icon.png_bytes(choice, size))
                self.assertEqual((header.width, header.height), (size, size), (choice.kind, size))

    def test_app_user_model_id_per_mod(self):
        self.assertEqual(app_user_model_id("components"), "MKGA.components")
        self.assertEqual(app_user_model_id("hub"), "MKGA.hub")
        self.assertEqual(app_user_model_id(""), "MKGA.app")
        if os.name != "nt":
            self.assertEqual(_set_app_user_model_id("MKGA.x"), "")

    def test_runner_gives_the_window_the_mod_id_before_run(self):
        # окно мода строится в run(ctx): к этому моменту ctx.mod_id уже из манифеста (из него AppUserModelID)
        mod = self.tmp / "mod"
        mod.mkdir()
        (mod / "mkga-mod.json").write_text(json.dumps(good_manifest(id="my-mod")), encoding="utf-8")
        (mod / "main.py").write_text("def run(ctx):\n    return ctx.mod_id, str(ctx.mod_dir)\n", encoding="utf-8")
        ctx = ModContext(mod_dir=mod, data_dir=self.tmp / "data")
        self.assertEqual(run_mod_dir(mod, ctx), ("my-mod", str(mod)))


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class WindowIconTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.win = None

    def tearDown(self):
        if self.win is not None:
            self.win.close()
        self._tmp.cleanup()

    def open(self, mod_dir: Path, mod_id: str):
        from mkga.ui.base import WindowBase
        self.win = WindowBase(ModContext(mod_dir=mod_dir, data_dir=self.tmp / "data", mod_id=mod_id), "Тест",
                              size=(300, 200), min_size=(200, 150))
        self.win.root.update()
        return self.win

    def test_mod_icon_on_window_and_child_windows(self):
        import tkinter as tk
        win = self.open(ROOT / "mods" / "components", "components")
        icon = win.window_icon
        self.assertEqual((icon.choice.kind, icon.problems), (mod_icon.FILE, []))
        self.assertEqual(win.app_id, "MKGA.components")
        self.assertIn(".", icon.applied)
        self.assertEqual(len(icon.photos), len(mod_icon.WINDOW_SIZES))
        top = tk.Toplevel(win.root)
        tip = tk.Toplevel(win.root)
        tip.wm_overrideredirect(True)
        win.root.update()
        self.assertIn(str(top), icon.applied)
        top.destroy()
        win.root.update()
        self.assertNotIn(str(top), icon.applied)
        self.assertEqual(icon.problems, [])

    def test_broken_icon_falls_back_to_badge_and_is_logged(self):
        (self.tmp / "icon.png").write_bytes(b"broken")
        (self.tmp / "mkga-mod.json").write_text(json.dumps(good_manifest(icon="icon.png")), encoding="utf-8")
        win = self.open(self.tmp, "demo-mod")
        self.assertEqual(win.window_icon.choice.kind, mod_icon.BADGE)
        self.assertTrue(win.window_icon.problems)
        logged = [item for item in list(win._queue.queue) if item[0] == "log" and "Значок окна" in item[1]]
        self.assertTrue(logged)

    def test_windows_taskbar_icons_are_sent_in_system_sizes(self):
        # Windows здесь нет: подставной user32 проверяет, что окну уходят значки размера SM_CXICON и SM_CXSMICON
        from unittest import mock
        win = self.open(ROOT / "mods" / "agent", "agent")
        sent, made = [], []

        class FakeFn:
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, *args):
                return self.fn(*args)

        def create(buf, size, is_icon, ver, cx, cy, flags):
            header = png.read_header(bytes(buf.raw[:33]))
            made.append((cx, cy, header.width, header.height, is_icon, hex(ver)))
            return 1000 + cx

        user32 = mock.Mock()
        user32.GetSystemMetrics = FakeFn(lambda metric: {11: 48, 49: 24}[metric])
        user32.CreateIconFromResourceEx = FakeFn(create)
        user32.SendMessageW = FakeFn(lambda hwnd, msg, which, hicon: sent.append((msg, which, hicon)))
        with mock.patch("ctypes.WinDLL", return_value=user32, create=True):
            win.window_icon._set_win32_icons(".")
        self.assertEqual(win.window_icon.problems, [])
        self.assertEqual(made, [(48, 48, 48, 48, True, "0x30000"), (24, 24, 24, 24, True, "0x30000")])
        self.assertEqual(sent, [(0x80, 1, 1048), (0x80, 0, 1024)])

    def test_icon_photo_is_cached(self):
        win = self.open(self.tmp, "hub")
        choice = mod_icon.IconChoice(mod_icon.BADGE, "demo-mod")
        a = win.icon_photo(choice, 20)
        self.assertIs(win.icon_photo(choice, 20), a)
        self.assertEqual((a.width(), a.height()), (20, 20))


@unittest.skipUnless(display_available(), "нет дисплея для tkinter")
class HubIconTests(unittest.TestCase):
    def test_catalog_and_installed_rows_and_card_show_mod_icons(self):
        import shutil
        import time

        from mkga.bundled import BundledMod
        from mkga.core.safe_io import BackupStore
        from mkga.registry import RegistryEntry
        from mkga.ui.hub import HubWindow
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mods = base / "mods"
            mods.mkdir()
            shutil.copytree(ROOT / "mods" / "agent", mods / "agent")             # установлен, свой значок
            plain = mods / "plain-mod"                                         # установлен, без значка
            plain.mkdir()
            (plain / "main.py").write_text("def run(ctx):\n    pass\n", encoding="utf-8")
            (plain / "mkga-mod.json").write_text(json.dumps(good_manifest(id="plain-mod")), encoding="utf-8")
            info = build_release(ROOT / "mods" / "versions", base / "dist")    # в поставке, не установлен
            bundled = [BundledMod("versions", "GitCAD", "git", info.manifest.version, (), info.path, info.sha256)]
            entries = [RegistryEntry("fasteners", "Метизы", "Винты", "o/r", "v0.2.0", "0" * 64)]
            win = HubWindow(mods_dir=mods, registry="demo", store=BackupStore(base / "b", trash=lambda p: p.unlink()),
                            theme_name="light", loader=lambda src: entries, bundled=bundled)
            try:
                end = time.monotonic() + 10
                while not win.catalog_loaded and time.monotonic() < end:
                    win.root.update()
                    time.sleep(0.01)
                kinds = {mod_id: win._row_icon(next(r for r in win.rows if r.id == mod_id)).kind
                         for mod_id in ("agent", "plain-mod", "versions", "fasteners")}
                self.assertEqual(kinds, {"agent": mod_icon.FILE, "plain-mod": mod_icon.BADGE,
                                         "versions": mod_icon.FILE, "fasteners": mod_icon.BADGE})
                for mod_id in kinds:
                    self.assertTrue(win.tree.item(mod_id, "image"), mod_id)
                win.tree.selection_set("versions")
                win._on_select()
                self.assertTrue(str(win.d_name.cget("image")))
                self.assertEqual(win.d_name.cget("text"), "GitCAD")
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
