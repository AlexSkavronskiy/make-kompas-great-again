"""Мини-растеризатор картинок для темы: скруглённые прямоугольники, круги, галочки. Только стандартная
библиотека (без Pillow): картинки рисуются при запуске под НУЖНЫЙ масштаб экрана, поэтому элементы
темы остаются чёткими при любом DPI.

Каждая фигура задаётся функцией расстояния до границы (SDF), покрытие пикселя получается
сглаживанием по расстоянию: край получается мягким без суперсэмплинга.

    img = Image(40, 40)
    img.rrect(0, 0, 40, 40, radius=10, fill="#FFFFFF", border="#D1D5DB", border_w=1.0)
    data = img.to_base64_png()        # tk.PhotoImage(data=data)
"""

from __future__ import annotations

import base64
import math
import struct
import zlib
from typing import Callable

Color = tuple[float, float, float]   # r, g, b в 0..255


def parse_color(value: str) -> Color:
    v = value.lstrip("#")
    if len(v) == 3:  # краткая запись #RGB
        v = "".join(ch * 2 for ch in v)
    if len(v) != 6:
        raise ValueError(f"ожидался цвет #RRGGBB, получено {value!r}")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


# Маски фигур по ключу формы (Image.coverage): одна форма в теме рисуется многими цветами. Ограничение размера на
# случай долгоживущего процесса, который рисует много разных форм: при переполнении кэш просто очищается.
_MASKS: dict[tuple, list[tuple[int, float]]] = {}
_MASKS_LIMIT = 512


def clear_masks() -> None:
    """Забыть маски фигур (для тестов: сравнить картинку с масками и без них)."""
    _MASKS.clear()


def _clamp(x: float) -> float:
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


class Image:
    """RGBA-картинка с обычным (непредумноженным) альфа-каналом."""

    def __init__(self, width: int, height: int):
        if width < 1 or height < 1:
            raise ValueError("размер картинки должен быть положительным")
        self.w, self.h = width, height
        # плоский список: [r, g, b, a] на пиксель, a в 0..1
        self._px = [0.0, 0.0, 0.0, 0.0] * (width * height)

    def flood(self, color: str | Color) -> None:
        """Залить всю картинку непрозрачным цветом (потом поверх рисуется остальное): картинка без прозрачности
        показывается Tk гораздо быстрее, чем картинка с альфа-каналом."""
        r, g, b = parse_color(color) if isinstance(color, str) else color[:3]
        px = self._px
        for i in range(0, len(px), 4):
            px[i], px[i + 1], px[i + 2], px[i + 3] = r, g, b, 1.0

    # --- низкий уровень -------------------------------------------------------------------
    def _over(self, pixel: int, color: Color, alpha: float) -> None:
        """Наложить цвет на пиксель с номером pixel (y * w + x) с непрозрачностью alpha."""
        if alpha <= 0.0:
            return
        i = pixel * 4
        px = self._px
        da = px[i + 3]
        out_a = alpha + da * (1.0 - alpha)
        k = da * (1.0 - alpha)
        px[i] = (color[0] * alpha + px[i] * k) / out_a
        px[i + 1] = (color[1] * alpha + px[i + 1] * k) / out_a
        px[i + 2] = (color[2] * alpha + px[i + 2] * k) / out_a
        px[i + 3] = out_a

    def coverage(self, sdf: Callable[[float, float], float], key: tuple | None = None) -> list[tuple[int, float]]:
        """Маска фигуры: пары (номер пикселя, покрытие 0..1] для пикселей, которые фигура задевает.

        Маска зависит только от формы и размера картинки, а не от цвета, поэтому с ключом формы `key` она считается
        один раз и потом берётся из памяти (T03): состояния кнопки (обычная, наведение, нажатая, недоступная) и фоны
        «окно»/«карточка» отличаются только цветом. Без ключа считается всегда (произвольная функция `sdf`)."""
        full = None if key is None else (self.w, self.h, *key)
        if full is not None:
            hit = _MASKS.get(full)
            if hit is not None:
                return hit
        w = self.w
        mask = []
        for y in range(self.h):
            for x in range(w):
                cov = _clamp(0.5 - sdf(x + 0.5, y + 0.5))
                if cov > 0.0:
                    mask.append((y * w + x, cov))
        if full is not None:
            if len(_MASKS) >= _MASKS_LIMIT:
                _MASKS.clear()
            _MASKS[full] = mask
        return mask

    def fill_sdf(self, sdf: Callable[[float, float], float], color: str | Color, alpha: float = 1.0,
                 key: tuple | None = None) -> None:
        """Залить фигуру, заданную расстоянием sdf(x, y) (в пикселях; <0 внутри, >0 снаружи).

        `key`: неизменный ключ формы (как в `coverage`), чтобы маска считалась один раз на форму."""
        c = parse_color(color) if isinstance(color, str) else color
        r, g, b = c[0], c[1], c[2]
        px = self._px
        for i, cov in self.coverage(sdf, key):
            a = alpha * cov
            if a >= 1.0:            # пиксель закрыт целиком: тот же результат, что у _over, без арифметики
                j = i * 4
                px[j], px[j + 1], px[j + 2], px[j + 3] = r, g, b, 1.0
            else:
                self._over(i, c, a)

    # --- фигуры -----------------------------------------------------------------------------
    def rrect(self, x: float, y: float, w: float, h: float, radius: float, fill: str | None,
              border: str | None = None, border_w: float = 0.0) -> None:
        """Скруглённый прямоугольник с заливкой и рамкой (рамка внутри габарита)."""
        radius = max(0.0, min(radius, w / 2.0, h / 2.0))
        outer_key = ("rrect", x, y, w, h, radius)
        if border and border_w > 0:
            self.fill_sdf(_rrect_sdf(x, y, w, h, radius), border, key=outer_key)
            inner_r = max(0.0, radius - border_w)
            inner = (x + border_w, y + border_w, w - 2 * border_w, h - 2 * border_w, inner_r)
            sdf = _rrect_sdf(*inner)
            if fill:
                self.fill_sdf(sdf, fill, key=("rrect", *inner))
            else:  # прозрачная середина: вычитаем внутреннюю область
                self._erase_sdf(sdf, key=("rrect", *inner))
        elif fill:
            self.fill_sdf(_rrect_sdf(x, y, w, h, radius), fill, key=outer_key)

    def circle(self, cx: float, cy: float, r: float, fill: str | None, border: str | None = None,
               border_w: float = 0.0) -> None:
        sdf = lambda px, py: math.hypot(px - cx, py - cy) - r  # noqa: E731
        outer_key, inner_key = ("circle", cx, cy, r), ("circle", cx, cy, r - border_w)
        if border and border_w > 0:
            self.fill_sdf(sdf, border, key=outer_key)
            inner = lambda px, py: math.hypot(px - cx, py - cy) - (r - border_w)  # noqa: E731
            if fill:
                self.fill_sdf(inner, fill, key=inner_key)
            else:
                self._erase_sdf(inner, key=inner_key)
        elif fill:
            self.fill_sdf(sdf, fill, key=outer_key)

    def polyline(self, points: list[tuple[float, float]], width: float, color: str) -> None:
        """Ломаная с закруглёнными концами (галочка, крестик)."""
        def sdf(px: float, py: float) -> float:
            best = 1e9
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                dx, dy = bx - ax, by - ay
                t = _clamp(((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy or 1.0))
                best = min(best, math.hypot(px - (ax + t * dx), py - (ay + t * dy)))
            return best - width / 2.0
        self.fill_sdf(sdf, color, key=("polyline", tuple(map(tuple, points)), width))

    def _erase_sdf(self, sdf: Callable[[float, float], float], key: tuple | None = None) -> None:
        for i, cov in self.coverage(sdf, key):
            self._px[i * 4 + 3] *= 1.0 - cov

    # --- вывод ----------------------------------------------------------------------------------
    def rgba_bytes(self) -> bytes:
        """Пиксели как байты RGBA (8 бит на канал, строки сверху вниз): то, что идёт в PNG.

        Округление поканально через `map(round, ...)`: в разы быстрее цикла по пикселям и даёт те же байты."""
        px = self._px
        out = bytearray(len(px))
        out[0::4] = bytes(map(round, px[0::4]))
        out[1::4] = bytes(map(round, px[1::4]))
        out[2::4] = bytes(map(round, px[2::4]))
        out[3::4] = bytes([round(a * 255) for a in px[3::4]])
        return bytes(out)

    def to_png(self) -> bytes:
        stride = self.w * 4
        data = self.rgba_bytes()
        return encode_png(self.w, self.h, [data[y * stride:(y + 1) * stride] for y in range(self.h)])

    def to_base64_png(self) -> str:
        return base64.b64encode(self.to_png()).decode("ascii")

    def stretched_check(self, border: int, new_w: int, new_h: int) -> None:
        """Проверить, что картинку можно растянуть до new_w x new_h с краем border (иначе ValueError)."""
        b = border
        if b < 0 or (new_w != self.w and self.w < 2 * b + 1) or (new_h != self.h and self.h < 2 * b + 1):
            raise ValueError("у картинки нет середины для растягивания")
        if new_w < self.w or new_h < self.h:
            raise ValueError("растягивать можно только в большую сторону")

    def _stretch_src_row(self, y: int, border: int, new_h: int) -> int:
        """Какая строка исходника попадает в строку y растянутой картинки."""
        b = border
        return y if (y < b or new_h == self.h) else self.h - (new_h - y) if y >= new_h - b else b

    def stretched(self, border: int, new_w: int, new_h: int) -> "Image":
        """Растянуть картинку «девятью частями»: углы шириной border сохраняются, середина размножается.

        Нужно, чтобы у элементов темы была крупная середина: ttk закрашивает середину ПЛИТКАМИ размером
        с исходную, и картинка с серединой в 2 пикселя на большой карточке даёт сотни тысяч отрисовок
        (секунды на кадр или зависание). Середина исходной картинки должна быть однородной.
        Тема растягивает быстрее, средствами Tk по тем же частям (`stretch_spans`): здесь эталон для тестов.
        """
        b = border
        self.stretched_check(b, new_w, new_h)
        out = Image(new_w, new_h)
        src, dst = self._px, out._px
        row_len = self.w * 4
        cache: dict[int, list[float]] = {}
        for y in range(new_h):
            sy = self._stretch_src_row(y, b, new_h)
            row = cache.get(sy)
            if row is None:
                s_row = src[sy * row_len:(sy + 1) * row_len]
                if new_w == self.w:        # по горизонтали не растягиваем (ползунок вертикальной полосы)
                    row = s_row
                else:
                    row = s_row[:b * 4] + s_row[b * 4:(b + 1) * 4] * (new_w - 2 * b) + s_row[row_len - b * 4:]
                cache[sy] = row
            dst[y * new_w * 4:(y + 1) * new_w * 4] = row
        return out

    def alpha_at(self, x: int, y: int) -> float:
        return self._px[(y * self.w + x) * 4 + 3]

    def rgba_at(self, x: int, y: int) -> tuple[int, int, int, int]:
        i = (y * self.w + x) * 4
        p = self._px
        return round(p[i]), round(p[i + 1]), round(p[i + 2]), round(p[i + 3] * 255)


def stretch_spans(size: int, new_size: int, border: int) -> list[tuple[int, int, int, int]]:
    """Части растягивания «девятью частями» по одной оси: (откуда от, до, куда от, до), как в `Image.stretched`.

    Края шириной border копируются как есть, середина (полоса в 1 пиксель после края) размножается плиткой. Если размер
    не меняется, ось копируется целиком. Тема растягивает по этим частям средствами Tk (`photo copy -from -to`,
    размножение плиткой в C): это быстрее, чем собирать большую картинку в Python и разбирать её PNG."""
    if new_size == size:
        return [(0, size, 0, size)]
    return [(0, border, 0, border), (border, border + 1, border, new_size - border),
            (size - border, size, new_size - border, new_size)]


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def encode_png(width: int, height: int, rows: list[bytes]) -> bytes:
    """PNG RGBA 8 бит из готовых строк пикселей (без байта фильтра). Сжатие уровня 6, как было всегда."""
    raw = b"".join(b"\x00" + row for row in rows)
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", zlib.compress(raw, 6))
            + _png_chunk(b"IEND", b""))


def _rrect_sdf(x: float, y: float, w: float, h: float, r: float) -> Callable[[float, float], float]:
    cx, cy = x + w / 2.0, y + h / 2.0
    hw, hh = w / 2.0 - r, h / 2.0 - r

    def sdf(px: float, py: float) -> float:
        qx, qy = abs(px - cx) - hw, abs(py - cy) - hh
        return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r
    return sdf
