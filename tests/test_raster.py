import struct
import unittest
import zlib
from unittest import mock

from mkga.ui import raster
from mkga.ui.raster import Image, parse_color, stretch_spans


def reference_png(img: Image) -> bytes:
    """Прежний кодировщик PNG (цикл по пикселям, до T03): новый быстрый обязан давать те же байты."""
    raw = bytearray()
    for y in range(img.h):
        raw.append(0)
        for x in range(img.w):
            raw += bytes(img.rgba_at(x, y))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", img.w, img.h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def theme_like_pictures() -> list[Image]:
    """Картинки как в теме: непрозрачные с запечёнными углами, рамки, прозрачная середина, кружки, галочка."""
    out = []
    for fill, border, bw, under in (("#FFFFFF", "#C5CBD6", 1, "#F3F4F7"), ("#E6EEFF", "#C5CBD6", 1, "#F3F4F7"),
                                    ("#FFFFFF", "#2563EB", 2, "#FFFFFF"), ("#2563EB", None, 0, "#14161A")):
        img = Image(18, 18)
        img.flood(under)
        img.rrect(0, 0, 18, 18, 8, fill, border, bw)
        out.append(img)
    ring = Image(30, 30)
    ring.rrect(0, 0, 30, 30, radius=6, fill=None, border="#000000", border_w=2)
    dot = Image(26, 18)
    dot.circle(9, 9, 9, "#FFFFFF", "#2563EB", 2.0)
    dot.circle(9, 9, 4, "#2563EB")
    tick = Image(26, 18)
    tick.rrect(0, 0, 18, 18, 5, "#2563EB", "#2563EB", 1.5)
    tick.polyline([(4.5, 9.5), (7.7, 12.7), (13.5, 5.8)], 2.0, "#FFFFFF")
    return out + [ring, dot, tick]


class RasterTests(unittest.TestCase):
    def test_rounded_rect_corners_transparent_center_opaque(self):
        img = Image(40, 40)
        img.rrect(0, 0, 40, 40, radius=12, fill="#FFFFFF")
        self.assertEqual(img.alpha_at(0, 0), 0.0)          # угол срезан
        self.assertEqual(img.alpha_at(20, 20), 1.0)        # середина залита
        self.assertEqual(img.alpha_at(20, 0), 1.0)         # прямая часть края
        self.assertEqual(img.alpha_at(39, 39), 0.0)

    def test_edge_is_antialiased(self):
        img = Image(40, 40)
        img.circle(20, 20, 15, fill="#FF0000")
        partial = [img.alpha_at(x, 20) for x in range(40) if 0.0 < img.alpha_at(x, 20) < 1.0]
        self.assertTrue(partial)  # на границе есть промежуточные значения прозрачности

    def test_border_and_fill_colors(self):
        img = Image(30, 30)
        img.rrect(0, 0, 30, 30, radius=6, fill="#FFFFFF", border="#FF0000", border_w=2)
        self.assertEqual(img.rgba_at(15, 0)[:3], (255, 0, 0))     # рамка
        self.assertEqual(img.rgba_at(15, 15), (255, 255, 255, 255))  # заливка

    def test_transparent_fill_keeps_only_ring(self):
        img = Image(30, 30)
        img.rrect(0, 0, 30, 30, radius=6, fill=None, border="#000000", border_w=2)
        self.assertEqual(img.alpha_at(15, 15), 0.0)
        self.assertEqual(img.alpha_at(15, 0), 1.0)

    def test_polyline_draws_stroke(self):
        img = Image(20, 20)
        img.polyline([(4, 10), (8, 14), (16, 5)], width=2.5, color="#FFFFFF")
        self.assertGreater(img.alpha_at(8, 14), 0.9)
        self.assertEqual(img.alpha_at(1, 1), 0.0)

    def test_stretched_keeps_corners_and_grows_middle(self):
        small = Image(26, 26)
        small.rrect(0, 0, 26, 26, radius=12, fill="#FFFFFF", border="#FF0000", border_w=2)
        big = small.stretched(12, 140, 90)
        self.assertEqual((big.w, big.h), (140, 90))
        for (x, y), (sx, sy) in {(0, 0): (0, 0), (139, 0): (25, 0), (0, 89): (0, 25), (139, 89): (25, 25)}.items():
            self.assertEqual(big.rgba_at(x, y), small.rgba_at(sx, sy))   # углы как в исходнике
        self.assertEqual(big.rgba_at(70, 45), (255, 255, 255, 255))      # середина залита
        self.assertEqual(big.rgba_at(70, 0)[:3], (255, 0, 0))            # рамка тянется вдоль края
        self.assertEqual(big.rgba_at(70, 89)[:3], (255, 0, 0))

    def test_stretched_rejects_bad_arguments(self):
        small = Image(26, 26)
        with self.assertRaises(ValueError):
            small.stretched(13, 80, 80)    # нет середины
        with self.assertRaises(ValueError):
            small.stretched(12, 20, 80)    # уменьшать нельзя

    def test_flood_makes_the_picture_opaque_with_baked_corners(self):
        img = Image(26, 26)
        img.flood("#F3F4F7")
        img.rrect(0, 0, 26, 26, radius=12, fill="#FFFFFF", border="#E1E4EA", border_w=1)
        for x, y in ((0, 0), (25, 0), (0, 25), (13, 13), (3, 3)):
            self.assertEqual(img.alpha_at(x, y), 1.0)                  # нигде нет прозрачности: Tk рисует такую картинку быстро
        self.assertEqual(img.rgba_at(0, 0)[:3], (243, 244, 247))       # угол цвета фона родителя
        self.assertEqual(img.rgba_at(13, 13)[:3], (255, 255, 255))

    def test_stretched_along_one_axis_only(self):
        thumb = Image(12, 20)
        thumb.rrect(3, 0, 6, 20, 3.0, "#999999")
        tall = thumb.stretched(7, 12, 100)                             # ползунок вертикальной полосы: растём только вниз
        self.assertEqual((tall.w, tall.h), (12, 100))
        self.assertEqual(tall.rgba_at(6, 50), thumb.rgba_at(6, 10))    # середина размножена
        self.assertEqual(tall.rgba_at(0, 50), thumb.rgba_at(0, 10))    # по горизонтали ничего не растянуто
        wide = Image(20, 12)
        wide.rrect(0, 3, 20, 6, 3.0, "#999999")
        self.assertEqual(wide.stretched(7, 100, 12).w, 100)

    def test_png_is_valid(self):
        img = Image(5, 3)
        img.rrect(0, 0, 5, 3, radius=1, fill="#336699")
        png = img.to_png()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        pos, chunks = 8, {}
        while pos < len(png):
            (length,) = struct.unpack(">I", png[pos:pos + 4])
            tag, data = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + length]
            (crc,) = struct.unpack(">I", png[pos + 8 + length:pos + 12 + length])
            self.assertEqual(crc, zlib.crc32(tag + data) & 0xFFFFFFFF, tag)
            chunks[tag] = data
            pos += 12 + length
        self.assertEqual(struct.unpack(">II", chunks[b"IHDR"][:8]), (5, 3))
        raw = zlib.decompress(chunks[b"IDAT"])
        self.assertEqual(len(raw), 3 * (1 + 5 * 4))

    def test_fast_png_encoder_gives_the_same_bytes_as_before(self):
        for img in theme_like_pictures():
            self.assertEqual(img.to_png(), reference_png(img))

    def test_shape_masks_do_not_change_the_picture(self):
        """Кэш масок фигур (T03) даёт те же байты, что расчёт без кэша, и при первом, и при повторном рисовании."""
        original = Image.coverage
        raster.clear_masks()
        with mock.patch.object(Image, "coverage", lambda self, sdf, key=None: original(self, sdf, None)):
            uncached = [img.to_png() for img in theme_like_pictures()]
        self.assertEqual(raster._MASKS, {})                 # без ключа формы кэш не используется
        cold = [img.to_png() for img in theme_like_pictures()]
        filled = len(raster._MASKS)
        warm = [img.to_png() for img in theme_like_pictures()]
        self.assertEqual(cold, uncached)
        self.assertEqual(warm, uncached)
        self.assertGreater(filled, 0)
        self.assertEqual(len(raster._MASKS), filled)        # повтор берёт маски из кэша, новых не считает

    def test_same_shape_in_another_colour_reuses_the_mask(self):
        raster.clear_masks()
        a = Image(18, 18)
        a.flood("#F3F4F7")
        a.rrect(0, 0, 18, 18, 8, "#FFFFFF", "#C5CBD6", 1)
        count = len(raster._MASKS)
        b = Image(18, 18)
        b.flood("#14161A")
        b.rrect(0, 0, 18, 18, 8, "#1D2026", "#434A57", 1)
        self.assertEqual(len(raster._MASKS), count)
        self.assertNotEqual(a.to_png(), b.to_png())

    def test_mask_cache_is_bounded(self):
        raster.clear_masks()
        with mock.patch.object(raster, "_MASKS_LIMIT", 3):
            for r in range(1, 8):
                Image(20, 20).rrect(0, 0, 20, 20, r, "#FFFFFF")
            self.assertLessEqual(len(raster._MASKS), 3)
        raster.clear_masks()

    def test_stretch_spans_rebuild_stretched_picture(self):
        """Части `stretch_spans` (по ним тема растягивает средствами Tk) дают ту же картинку, что `Image.stretched`."""
        small = Image(26, 26)
        small.flood("#F3F4F7")
        small.rrect(0, 0, 26, 26, radius=12, fill="#FFFFFF", border="#FF0000", border_w=2)
        for border, new_w, new_h in ((12, 140, 90), (12, 26, 70), (12, 70, 26), (12, 26, 26)):
            with self.subTest(size=(new_w, new_h)):
                rebuilt = {}
                for sy0, sy1, dy0, dy1 in stretch_spans(small.h, new_h, border):
                    for sx0, sx1, dx0, dx1 in stretch_spans(small.w, new_w, border):
                        for y in range(dy0, dy1):
                            for x in range(dx0, dx1):
                                rebuilt[(x, y)] = small.rgba_at(sx0 + (x - dx0) % (sx1 - sx0), sy0 + (y - dy0) % (sy1 - sy0))
                big = small.stretched(border, new_w, new_h)
                self.assertEqual(len(rebuilt), new_w * new_h)       # части покрывают всю картинку без пропусков
                self.assertTrue(all(rebuilt[(x, y)] == big.rgba_at(x, y) for x in range(new_w) for y in range(new_h)))

    def test_color_parsing_and_errors(self):
        self.assertEqual(parse_color("#0A0b0C"), (10, 11, 12))
        with self.assertRaises(ValueError):
            parse_color("red")
        with self.assertRaises(ValueError):
            Image(0, 5)


if __name__ == "__main__":
    unittest.main()
