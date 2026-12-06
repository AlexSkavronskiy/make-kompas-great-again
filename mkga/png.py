"""PNG без Pillow: заголовок, чтение (8 бит на канал, без чересстрочности), уменьшение с усреднением, запись.

Нужно для значков модов (поле `icon` манифеста, T09): проверка файла при `mkga validate` и `mkga pack` и уменьшение
картинки 256x256 до 16, 32 и 64 пикселей для окна и панели задач. Только стандартная библиотека.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

SIGNATURE = b"\x89PNG\r\n\x1a\n"
# байт на пиксель по типу цвета (при 8 битах на канал): серый, RGB, палитра, серый+альфа, RGBA
_BPP = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
MAX_SIDE = 4096          # защита от «PNG-бомбы»: больше не читаем


class PngError(ValueError):
    """Файл не PNG или PNG такого вида не поддерживается."""


@dataclass(frozen=True)
class Header:
    width: int
    height: int
    bit_depth: int
    color_type: int
    interlace: int


@dataclass
class Pixels:
    """RGBA, 8 бит на канал, без предумножения альфы; строки сверху вниз."""
    width: int
    height: int
    rgba: bytes


def read_header(data: bytes) -> Header:
    """Подпись и IHDR (первые 33 байта файла)."""
    if len(data) < 33 or data[:8] != SIGNATURE:
        raise PngError("не PNG (нет подписи PNG)")
    length, tag = struct.unpack(">I4s", data[8:16])
    if tag != b"IHDR" or length != 13:
        raise PngError("повреждённый PNG: нет заголовка IHDR")
    w, h, depth, ctype, _comp, _filter, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if w < 1 or h < 1:
        raise PngError("повреждённый PNG: нулевой размер")
    return Header(w, h, depth, ctype, interlace)


def check_supported(header: Header) -> None:
    if header.bit_depth != 8 or header.color_type not in _BPP:
        raise PngError("нужен PNG с 8 битами на канал (RGBA, RGB, серый или палитра)")
    if header.interlace:
        raise PngError("нужен PNG без чересстрочности (interlace)")
    if header.width > MAX_SIDE or header.height > MAX_SIDE:
        raise PngError(f"слишком большая картинка: {header.width}x{header.height}")


def _chunks(data: bytes):
    pos = 8
    while pos + 12 <= len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        crc = data[pos + 8 + length:pos + 12 + length]
        if len(body) != length or len(crc) != 4:
            raise PngError("повреждённый PNG: файл обрезан")
        if struct.unpack(">I", crc)[0] != zlib.crc32(tag + body) & 0xFFFFFFFF:
            raise PngError(f"повреждённый PNG: неверная контрольная сумма блока {tag.decode('latin-1')}")
        yield tag, body
        if tag == b"IEND":
            return
        pos += 12 + length
    raise PngError("повреждённый PNG: нет блока IEND")


def _unfilter(raw: bytes, height: int, stride: int, bpp: int) -> bytearray:
    out = bytearray(height * stride)
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        kind = raw[pos]
        row = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if kind == 0:
            pass
        elif kind == 1:          # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif kind == 2:          # Up
            row = bytearray((a + b) & 255 for a, b in zip(row, prev))
        elif kind == 3:          # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 255
        elif kind == 4:          # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        else:
            raise PngError(f"повреждённый PNG: неизвестный фильтр строки {kind}")
        out[y * stride:(y + 1) * stride] = row
        prev = row
    return out


def decode(data: bytes) -> Pixels:
    """Прочитать PNG в RGBA (поддерживаются 8 бит на канал без чересстрочности: так сохраняют почти все редакторы)."""
    header = read_header(data)
    check_supported(header)
    w, h, ctype = header.width, header.height, header.color_type
    palette, trns, idat = b"", b"", bytearray()
    for tag, body in _chunks(data):
        if tag == b"PLTE":
            palette = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat += body
    bpp = _BPP[ctype]
    stride = w * bpp
    try:
        raw = zlib.decompressobj().decompress(bytes(idat), h * (stride + 1) + 1)
    except zlib.error as e:
        raise PngError(f"повреждённый PNG: {e}") from e
    if len(raw) < h * (stride + 1):
        raise PngError("повреждённый PNG: мало данных изображения")
    px = _unfilter(raw, h, stride, bpp)

    if ctype == 6:
        return Pixels(w, h, bytes(px))
    out = bytearray(w * h * 4)
    if ctype == 2:
        key = struct.unpack(">HHH", trns) if len(trns) == 6 else None
        for i in range(w * h):
            r, g, b = px[i * 3:i * 3 + 3]
            out[i * 4:i * 4 + 4] = (r, g, b, 0 if key == (r, g, b) else 255)
    elif ctype == 0:
        key = struct.unpack(">H", trns)[0] if len(trns) == 2 else None
        for i, v in enumerate(px):
            out[i * 4:i * 4 + 4] = (v, v, v, 0 if v == key else 255)
    elif ctype == 4:
        for i in range(w * h):
            v, a = px[i * 2], px[i * 2 + 1]
            out[i * 4:i * 4 + 4] = (v, v, v, a)
    else:  # палитра
        if not palette or len(palette) % 3:
            raise PngError("повреждённый PNG: нет палитры")
        colors = [(palette[i], palette[i + 1], palette[i + 2], trns[i // 3] if i // 3 < len(trns) else 255)
                  for i in range(0, len(palette), 3)]
        for i, idx in enumerate(px):
            if idx >= len(colors):
                raise PngError("повреждённый PNG: индекс вне палитры")
            out[i * 4:i * 4 + 4] = colors[idx]
    return Pixels(w, h, bytes(out))


def encode(px: Pixels) -> bytes:
    """RGBA в PNG (фильтр строк «нет»)."""
    stride = px.width * 4
    raw = bytearray()
    for y in range(px.height):
        raw.append(0)
        raw += px.rgba[y * stride:(y + 1) * stride]

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", px.width, px.height, 8, 6, 0, 0, 0)
    return SIGNATURE + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


# --- уменьшение: усреднение по площади с предумноженной альфой (без тёмной каймы у прозрачных краёв) ---------

def _premultiplied(px: Pixels) -> list[float]:
    src = px.rgba
    out = [0.0] * len(src)
    for i in range(0, len(src), 4):
        a = src[i + 3] / 255.0
        out[i], out[i + 1], out[i + 2], out[i + 3] = src[i] * a, src[i + 1] * a, src[i + 2] * a, a
    return out


def _halve(buf: list[float], w: int, h: int) -> tuple[list[float], int, int]:
    w2, h2 = w // 2, h // 2
    out = [0.0] * (w2 * h2 * 4)
    row = w * 4
    for y in range(h2):
        top = 2 * y * row
        bot = top + row
        o = y * w2 * 4
        for x in range(w2):
            i, j = top + 8 * x, bot + 8 * x
            for c in range(4):
                out[o + c] = (buf[i + c] + buf[i + 4 + c] + buf[j + c] + buf[j + 4 + c]) * 0.25
            o += 4
    return out, w2, h2


def _weights(src: int, dst: int) -> list[list[tuple[int, float]]]:
    """Для каждого пикселя результата: какие исходные пиксели и с какой долей площади в него попадают."""
    scale = src / dst
    table = []
    for d in range(dst):
        lo, hi = d * scale, (d + 1) * scale
        items = []
        s = int(lo)
        while s < hi and s < src:
            cover = min(hi, s + 1) - max(lo, s)
            if cover > 1e-9:
                items.append((s, cover / scale))
            s += 1
        table.append(items)
    return table


def _area(buf: list[float], w: int, h: int, dw: int, dh: int) -> list[float]:
    wx, wy = _weights(w, dw), _weights(h, dh)
    tmp = [0.0] * (dw * h * 4)                       # по горизонтали
    for y in range(h):
        base, o = y * w * 4, y * dw * 4
        for items in wx:
            r = g = b = a = 0.0
            for s, k in items:
                i = base + s * 4
                r += buf[i] * k
                g += buf[i + 1] * k
                b += buf[i + 2] * k
                a += buf[i + 3] * k
            tmp[o], tmp[o + 1], tmp[o + 2], tmp[o + 3] = r, g, b, a
            o += 4
    out = [0.0] * (dw * dh * 4)                      # по вертикали
    for dy, items in enumerate(wy):
        o = dy * dw * 4
        for x in range(dw):
            r = g = b = a = 0.0
            for s, k in items:
                i = (s * dw + x) * 4
                r += tmp[i] * k
                g += tmp[i + 1] * k
                b += tmp[i + 2] * k
                a += tmp[i + 3] * k
            out[o], out[o + 1], out[o + 2], out[o + 3] = r, g, b, a
            o += 4
    return out


def _to_pixels(buf: list[float], w: int, h: int) -> Pixels:
    out = bytearray(w * h * 4)
    for i in range(0, len(buf), 4):
        a = buf[i + 3]
        if a <= 1e-6:
            continue
        out[i] = min(255, round(buf[i] / a))
        out[i + 1] = min(255, round(buf[i + 1] / a))
        out[i + 2] = min(255, round(buf[i + 2] / a))
        out[i + 3] = min(255, round(a * 255))
    return Pixels(w, h, bytes(out))


def _nearest(px: Pixels, w: int, h: int) -> Pixels:
    out = bytearray(w * h * 4)
    for y in range(h):
        sy = y * px.height // h
        for x in range(w):
            i = (sy * px.width + x * px.width // w) * 4
            o = (y * w + x) * 4
            out[o:o + 4] = px.rgba[i:i + 4]
    return Pixels(w, h, bytes(out))


class Downscaler:
    """Уменьшает одну картинку до нескольких размеров: уровни «пополам» считаются один раз."""

    def __init__(self, px: Pixels):
        self._levels = [(_premultiplied(px), px.width, px.height)]
        self.source = px

    def size(self, w: int, h: int | None = None) -> Pixels:
        """Картинка w x h: уменьшение усреднением; если исходная меньше, увеличение «ближайшим пикселем»."""
        h = w if h is None else h
        src = self.source
        if (w, h) == (src.width, src.height):
            return src
        if w > src.width or h > src.height:
            return _nearest(src, w, h)
        level = 0
        while True:                                  # самый мелкий уровень, который ещё не меньше нужного вдвое
            buf, lw, lh = self._levels[level]
            if lw < 2 * w or lh < 2 * h:
                break
            if level + 1 == len(self._levels):
                self._levels.append(_halve(buf, lw, lh))
            level += 1
        buf, lw, lh = self._levels[level]
        if (lw, lh) == (w, h):
            return _to_pixels(buf, w, h)
        return _to_pixels(_area(buf, lw, lh, w, h), w, h)
