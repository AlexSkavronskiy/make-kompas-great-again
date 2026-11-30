"""Упрощённый 2D-чертёж изделия для окна мода: вид сбоку и вид на головку с самыми нужными размерами.

Здесь нет Tk: `draw(shape_id, dims, length)` возвращает список примитивов в миллиметрах (ось Y вверх), а рисуют их
`render_tk` (окно) и `to_svg` (самопроверка и документация). Так чертёж проверяется тестами без окна.

Виды условные (не по ЕСКД): основная линия, тонкая, осевая штрихпунктиром, невидимая штрихом, размерная с стрелками.
У каждого размера подпись «буква значение»; расшифровку букв даёт `legend()`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

from . import profile_section as _ps

# виды линий
OUTLINE, THIN, CENTER, HIDDEN, DIM = "outline", "thin", "center", "hidden", "dim"


@dataclass(frozen=True)
class Line:
    x1: float
    y1: float
    x2: float
    y2: float
    kind: str = OUTLINE


@dataclass(frozen=True)
class Circle:
    cx: float
    cy: float
    r: float
    kind: str = OUTLINE


@dataclass(frozen=True)
class Poly:
    """Замкнутый многоугольник: заливка цветом `fill` (None: без заливки); hole: полость, заливается цветом фона."""

    points: tuple
    fill: str | None = None
    hole: bool = False
    kind: str = OUTLINE


@dataclass(frozen=True)
class Arrow:
    """Стрелка размерной линии: остриё в (x, y), направление (dx, dy) от острия назад по линии."""

    x: float
    y: float
    dx: float
    dy: float


@dataclass(frozen=True)
class Text:
    x: float
    y: float
    text: str
    anchor: str = "s"        # как у Tk: "s" снизу по центру, "w" слева, "e" справа, "n" сверху
    kind: str = DIM


@dataclass(frozen=True)
class Drawing:
    prims: tuple
    width: float
    height: float
    x0: float
    y0: float
    caption: tuple[tuple[str, str], ...] = ()    # (подпись вида, где) для подсказки

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return self.x0, self.y0, self.x0 + self.width, self.y0 + self.height


def num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".").replace(".", ",")


# --- размерные линии -----------------------------------------------------------------------------------
def _arrows_and_line(prims: list, x1: float, y1: float, x2: float, y2: float, ext: float) -> None:
    prims.append(Line(x1, y1, x2, y2, DIM))
    length = math.hypot(x2 - x1, y2 - y1) or 1.0
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    prims.append(Arrow(x1, y1, ux, uy))
    prims.append(Arrow(x2, y2, -ux, -uy))


def dim_h(prims: list, x1: float, x2: float, y_feature: float, y_dim: float, label: str, text_gap: float) -> None:
    """Горизонтальный размер между x1 и x2; выносные линии от y_feature до y_dim."""
    sign = 1.0 if y_dim >= y_feature else -1.0
    over = 0.6 * sign
    prims.append(Line(x1, y_feature + 0.4 * sign, x1, y_dim + over, DIM))
    prims.append(Line(x2, y_feature + 0.4 * sign, x2, y_dim + over, DIM))
    _arrows_and_line(prims, x1, y_dim, x2, y_dim, 0)
    prims.append(Text((x1 + x2) / 2, y_dim + text_gap * sign, label, "s" if sign > 0 else "n"))


def dim_v(prims: list, y1: float, y2: float, x_feature: float, x_dim: float, label: str, text_gap: float) -> None:
    """Вертикальный размер между y1 и y2; подпись слева или справа от линии."""
    sign = 1.0 if x_dim >= x_feature else -1.0
    over = 0.6 * sign
    prims.append(Line(x_feature + 0.4 * sign, y1, x_dim + over, y1, DIM))
    prims.append(Line(x_feature + 0.4 * sign, y2, x_dim + over, y2, DIM))
    _arrows_and_line(prims, x_dim, y1, x_dim, y2, 0)
    prims.append(Text(x_dim + text_gap * sign, (y1 + y2) / 2, label, "w" if sign > 0 else "e"))


def _center_h(prims, x1, x2, y):
    prims.append(Line(x1, y, x2, y, CENTER))


def _center_v(prims, x, y1, y2):
    prims.append(Line(x, y1, x, y2, CENTER))


def _hexagon(cx: float, cy: float, across_flats: float, kind: str = OUTLINE) -> list[Line]:
    """Шестигранник «под ключ» с вершинами на горизонтальной оси (плоскости сверху и снизу)."""
    r = across_flats / math.sqrt(3.0)
    pts = [(cx + r * math.cos(math.radians(60 * i)), cy + r * math.sin(math.radians(60 * i))) for i in range(6)]
    return [Line(*pts[i], *pts[(i + 1) % 6], kind) for i in range(6)]


def _poly(points, kind=OUTLINE, close=True) -> list[Line]:
    n = len(points)
    last = n if close else n - 1
    return [Line(*points[i], *points[(i + 1) % n], kind) for i in range(last)]


def _finish(prims: list, regions: list[tuple[float, float, float, float]], caption=()) -> Drawing:
    xs0 = min(r[0] for r in regions)
    ys0 = min(r[1] for r in regions)
    xs1 = max(r[2] for r in regions)
    ys1 = max(r[3] for r in regions)
    return Drawing(tuple(prims), xs1 - xs0, ys1 - ys0, xs0, ys0, tuple(caption))


# --- чертежи форм --------------------------------------------------------------------------------------
def _dome_points(dk: float, k: float, steps: int = 28) -> list[tuple[float, float]]:
    """Купол головки: от вершины (0, 0) до кромки (dk/2, -k), точки по дуге окружности."""
    r = ((dk / 2) ** 2 + k ** 2) / (2.0 * k)
    end = math.atan2(r - k, dk / 2)           # угол кромки от оси X
    pts = []
    for i in range(steps + 1):
        ang = math.pi / 2 - (math.pi / 2 - end) * i / steps
        pts.append((r * math.cos(ang), -r + r * math.sin(ang)))
    return pts


def draw_screw(dims: Mapping[str, float], length: float, head: str = "cap") -> Drawing:
    """Винт с шестигранным углублением: head = cap (цилиндрическая), csk (потайная), button (полукруглая)."""
    d, p, dk, k, s, t = (dims[x] for x in ("d", "P", "dk", "k", "s", "t"))
    b = dims.get("b")
    c = min(0.06 * dk, k / 3.0)
    countersunk = head == "csk"
    flange = head == "flange"
    dc = dims.get("dc", dk)
    c_fl = dims.get("c", 0.0)
    shank_end = -length if countersunk else -(k + length)   # у потайного длина считается от верха головки
    big = max(dc, abs(shank_end))
    gap = 0.07 * big
    text = 0.012 * big + 0.5
    prims: list = []
    top_y = 0.0

    # правая половина контура от верха головки до конца стержня (без точек на оси)
    if head == "cap":
        half = [(dk / 2 - c, 0.0), (dk / 2, -c), (dk / 2, -k), (d / 2, -k)]
    elif head == "csk":
        rim = k - (dk - d) / 2.0
        half = [(dk / 2, 0.0)] + ([(dk / 2, -rim)] if rim > 1e-9 else []) + [(d / 2, -k)]
    else:
        half = _dome_points(dk, k)[1:] + [(d / 2, -k)]
    half += [(d / 2, shank_end + p), (d / 2 - p, shank_end)]
    outline = [(-x, y) for x, y in reversed(half)] + half
    prims += _poly(outline, close=True)
    # углубление под ключ (невидимое): две вертикальные линии на ширине «под ключ» и дно
    prims += [Line(-s / 2, top_y, -s / 2, top_y - t, HIDDEN), Line(s / 2, top_y, s / 2, top_y - t, HIDDEN),
              Line(-s / 2, top_y - t, s / 2, top_y - t, HIDDEN)]
    # условное изображение резьбы: тонкая линия по внутреннему диаметру на длину b от конца и торцевая линия
    minor = d - 1.082532 * p
    full = b is None or b >= length
    y_thread_end = shank_end + (length if full else b)
    y_top_thread = min(y_thread_end, -k)
    prims += [Line(-minor / 2, shank_end, -minor / 2, y_top_thread, THIN),
              Line(minor / 2, shank_end, minor / 2, y_top_thread, THIN)]
    if not full:
        prims.append(Line(-d / 2, y_thread_end, d / 2, y_thread_end, OUTLINE))
    _center_v(prims, 0, top_y + gap * 0.6, shank_end - gap * 0.6)

    # размеры вида сбоку
    dim_h(prims, -dk / 2, dk / 2, top_y, top_y + gap, f"dk {num(dk)}", text)
    dim_v(prims, -k, top_y, dc / 2, dc / 2 + gap, f"k {num(k)}", text)
    if flange:
        dim_h(prims, -dc / 2, dc / 2, -k, -k - gap * 0.9, f"dc {num(dc)}", text)
    l_top = top_y if countersunk else -k
    dim_v(prims, shank_end, l_top, -dc / 2, -dc / 2 - gap, f"l {num(length)}", text)
    if not full:
        dim_v(prims, shank_end, y_thread_end, d / 2, d / 2 + gap * 1.8, f"b {num(b)}", text)
    dim_h(prims, -d / 2, d / 2, shank_end, shank_end - gap, f"d {num(d)}", text)
    side = (-dc / 2 - gap * 2.6, shank_end - gap * 2.0, dc / 2 + gap * 3.6, top_y + gap * 1.8)

    # вид на головку (справа от вида сбоку)
    cx = side[2] + gap * 1.2 + dc / 2 + gap
    cy = -k / 2
    prims.append(Circle(cx, cy, dc / 2))
    if flange:
        prims.append(Circle(cx, cy, dk / 2, THIN))
    if head == "cap":
        prims.append(Circle(cx, cy, dk / 2 - c, THIN))
    elif head == "csk":
        prims.append(Circle(cx, cy, d / 2, THIN))
    prims += _hexagon(cx, cy, s)
    _center_h(prims, cx - dc / 2 - gap * 0.6, cx + dc / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - dc / 2 - gap * 0.6, cy + dc / 2 + gap * 0.6)
    hx = s / math.sqrt(3.0)
    dim_v(prims, cy - s / 2, cy + s / 2, cx + hx, cx + dc / 2 + gap, f"s {num(s)}", text)
    head_region = (cx - dc / 2 - gap, cy - dc / 2 - gap, cx + dc / 2 + gap * 3.6, cy + dc / 2 + gap)
    return _finish(prims, [side, head_region], (("Вид сбоку", "слева"), ("Вид на головку (под ключ)", "справа")))


def draw_cap_screw(dims, length):
    return draw_screw(dims, length, "cap")


def draw_csk_screw(dims, length):
    return draw_screw(dims, length, "csk")


def draw_button_screw(dims, length):
    return draw_screw(dims, length, "button")


def draw_flange_screw(dims, length):
    return draw_screw(dims, length, "flange")


def _arc_points(cx: float, cy: float, r: float, a0: float, a1: float, steps: int = 48) -> list[tuple[float, float]]:
    return [(cx + r * math.cos(a0 + (a1 - a0) * i / steps), cy + r * math.sin(a0 + (a1 - a0) * i / steps))
            for i in range(steps + 1)]


def draw_spring_washer(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Пружинная шайба: вид сбоку (кольцо) и вид сверху с разрывом справа."""
    d1, b, s = dims["d1"], dims["b"], dims["s"]
    d2 = d1 + 2 * b
    r_in, r_out, gap_w = d1 / 2, d2 / 2, dims.get("gap", s)     # ширина разрыва условная (по умолчанию s)
    gap = 0.18 * d2
    text = 0.03 * d2 + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * r_in, 0), (sign * r_out, 0), (sign * r_out, -s), (sign * r_in, -s)])
    prims += [Line(-r_in, 0, r_in, 0, THIN), Line(-r_in, -s, r_in, -s, THIN)]
    _center_v(prims, 0, gap * 0.5, -s - gap * 0.5)
    dim_h(prims, -r_out, r_out, 0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -r_in, r_in, -s, -s - gap, f"d1 {num(d1)}", text)
    dim_v(prims, -s, 0, r_out, r_out + gap, f"s {num(s)}", text)
    side = (-r_out - gap * 0.6, -s - gap * 1.8, r_out + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + r_out
    cy = -s / 2
    half = gap_w / 2
    for r in (r_out, r_in):                           # окружности с разрывом справа
        a = math.asin(half / r)
        prims += _poly([(cx + x, cy + y) for x, y in _arc_points(0, 0, r, a, 2 * math.pi - a)], close=False)
    for z in (half, -half):                           # торцы разрыва
        prims.append(Line(cx + math.sqrt(r_in ** 2 - half ** 2), cy + z, cx + math.sqrt(r_out ** 2 - half ** 2), cy + z))
    _center_h(prims, cx - r_out - gap * 0.5, cx + r_out + gap * 0.5, cy)
    _center_v(prims, cx, cy - r_out - gap * 0.5, cy + r_out + gap * 0.5)
    dim_v(prims, cy - half, cy + half, cx + r_out, cx + r_out + gap * 0.9, f"разрыв {num(gap_w)}", text)
    top = (cx - r_out - gap * 0.6, cy - r_out - gap * 0.6, cx + r_out + gap * 3.4, cy + r_out + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез по оси", "слева"), ("Вид сверху (разрыв условный)", "справа")))


def draw_washer(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d1, d2, h = dims["d1"], dims["d2"], dims["h"]
    gap = 0.18 * d2
    text = 0.03 * d2 + 0.3
    prims: list = []
    # вид сбоку (разрез по оси): два прямоугольника стенок
    for sign in (-1, 1):
        x_in, x_out = sign * d1 / 2, sign * d2 / 2
        prims += _poly([(x_in, 0), (x_out, 0), (x_out, -h), (x_in, -h)])
    prims += [Line(-d1 / 2, 0, d1 / 2, 0, THIN), Line(-d1 / 2, -h, d1 / 2, -h, THIN)]
    _center_v(prims, 0, gap * 0.5, -h - gap * 0.5)
    dim_h(prims, -d2 / 2, d2 / 2, 0, gap, f"d2 {num(d2)}", text)
    dim_h(prims, -d1 / 2, d1 / 2, -h, -h - gap, f"d1 {num(d1)}", text)
    dim_v(prims, -h, 0, d2 / 2, d2 / 2 + gap, f"h {num(h)}", text)
    side = (-d2 / 2 - gap * 0.6, -h - gap * 1.8, d2 / 2 + gap * 2.8, gap * 1.8)
    # вид сверху
    cx = side[2] + gap + d2 / 2
    cy = -h / 2
    prims += [Circle(cx, cy, d2 / 2), Circle(cx, cy, d1 / 2)]
    _center_h(prims, cx - d2 / 2 - gap * 0.5, cx + d2 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - d2 / 2 - gap * 0.5, cy + d2 / 2 + gap * 0.5)
    top = (cx - d2 / 2 - gap * 0.6, cy - d2 / 2 - gap * 0.6, cx + d2 / 2 + gap * 0.6, cy + d2 / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез по оси", "слева"), ("Вид сверху", "справа")))


def draw_nut_hex(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d, p, s, m, dw = (dims[x] for x in ("d", "P", "s", "m", "dw"))
    bore = d - 1.082532 * p
    corner = s / math.sqrt(3.0)
    gap = 0.2 * s
    text = 0.035 * s + 0.3
    prims: list = []
    tan30 = math.tan(math.radians(30))
    drop = (s / 2 - dw / 2) * tan30
    half = m / 2
    # вид сбоку: контур со скосами фаски по краям, отверстие и резьба
    prims += _poly([(-dw / 2, half), (dw / 2, half), (s / 2, half - drop), (s / 2, -half + drop), (dw / 2, -half),
                    (-dw / 2, -half), (-s / 2, -half + drop), (-s / 2, half - drop)])
    prims += [Line(-bore / 2, half, -bore / 2, -half, HIDDEN), Line(bore / 2, half, bore / 2, -half, HIDDEN),
              Line(-d / 2, half, -d / 2, -half, HIDDEN), Line(d / 2, half, d / 2, -half, HIDDEN)]
    _center_v(prims, 0, half + gap * 0.6, -half - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, half, half + gap, f"s {num(s)}", text)
    dim_v(prims, -half, half, s / 2, s / 2 + gap, f"m {num(m)}", text)
    dim_h(prims, -d / 2, d / 2, -half, -half - gap, f"d {num(d)}", text)
    side = (-s / 2 - gap * 0.6, -half - gap * 1.8, s / 2 + gap * 2.8, half + gap * 1.8)
    # вид сверху
    cx = side[2] + gap + corner
    cy = 0.0
    prims += _hexagon(cx, cy, s)
    prims += [Circle(cx, cy, dw / 2, THIN), Circle(cx, cy, bore / 2), Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - corner - gap * 0.6, cx + corner + gap * 0.6, cy)
    _center_v(prims, cx, cy - corner - gap * 0.6, cy + corner + gap * 0.6)
    top = (cx - corner - gap * 0.6, cy - corner - gap * 0.6, cx + corner + gap * 0.6, cy + corner + gap * 0.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_hex_bolt(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Болт с шестигранной головкой: вид сбоку (головка с фаской, резьба) и вид сверху."""
    from .shapes import hex_bolt_thread_length
    d, p, s, k, dw = (dims[x] for x in ("d", "P", "s", "k", "dw"))
    length = float(length)
    b = hex_bolt_thread_length(dims, length)
    corner = s / math.sqrt(3.0)
    big = max(s, length)
    gap = 0.07 * big
    text = 0.012 * big + 0.5
    prims: list = []
    drop = (corner - dw / 2) * math.tan(math.radians(30))     # срез фаски у угла шестигранника
    tip = -k - length
    prims += _poly([(-dw / 2, 0.0), (dw / 2, 0.0), (s / 2, -drop), (s / 2, -k), (d / 2, -k), (d / 2, tip + p),
                    (d / 2 - p, tip), (-d / 2 + p, tip), (-d / 2, tip + p), (-d / 2, -k), (-s / 2, -k), (-s / 2, -drop)])
    minor = d - 1.082532 * p
    full = b is None
    y_end = tip + (length if full else b)
    y_top = min(y_end, -k)
    prims += [Line(-minor / 2, tip, -minor / 2, y_top, THIN), Line(minor / 2, tip, minor / 2, y_top, THIN)]
    if not full:
        prims.append(Line(-d / 2, y_end, d / 2, y_end, OUTLINE))
    _center_v(prims, 0, gap * 0.6, tip - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, 0.0, gap, f"s {num(s)}", text)
    dim_v(prims, -k, 0.0, s / 2, s / 2 + gap, f"k {num(k)}", text)
    dim_v(prims, tip, -k, -s / 2, -s / 2 - gap, f"l {num(length)}", text)
    if not full:
        dim_v(prims, tip, y_end, d / 2, d / 2 + gap * 1.8, f"b {num(b)}", text)
    dim_h(prims, -d / 2, d / 2, tip, tip - gap, f"d {num(d)}", text)
    side = (-s / 2 - gap * 2.6, tip - gap * 2.0, s / 2 + gap * 3.6, gap * 1.8)
    cx = side[2] + gap * 1.2 + corner + gap
    cy = -k / 2
    prims += _hexagon(cx, cy, s)
    prims += [Circle(cx, cy, dw / 2, THIN), Circle(cx, cy, d / 2, HIDDEN)]
    _center_h(prims, cx - corner - gap * 0.6, cx + corner + gap * 0.6, cy)
    _center_v(prims, cx, cy - corner - gap * 0.6, cy + corner + gap * 0.6)
    dim_v(prims, cy - s / 2, cy + s / 2, cx + corner, cx + corner + gap, f"s {num(s)}", text)
    top = (cx - corner - gap, cy - corner - gap, cx + corner + gap * 3.6, cy + corner + gap)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_nut_nyloc(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Самоконтрящаяся гайка: шестигранник с фаской снизу и цилиндрический буртик сверху."""
    d, p, s, m, h, dw = (dims[x] for x in ("d", "P", "s", "m", "h", "dw"))
    bore = d - 1.082532 * p
    corner = s / math.sqrt(3.0)
    gap = 0.2 * s
    text = 0.035 * s + 0.3
    prims: list = []
    drop = (s / 2 - dw / 2) * math.tan(math.radians(30))
    bottom, hex_top, top = 0.0, m, h
    prims += _poly([(-dw / 2, bottom), (dw / 2, bottom), (s / 2, bottom + drop), (s / 2, hex_top), (dw / 2, hex_top),
                    (dw / 2, top), (-dw / 2, top), (-dw / 2, hex_top), (-s / 2, hex_top), (-s / 2, bottom + drop)])
    prims += [Line(-bore / 2, bottom, -bore / 2, top, HIDDEN), Line(bore / 2, bottom, bore / 2, top, HIDDEN),
              Line(-d / 2, bottom, -d / 2, top, HIDDEN), Line(d / 2, bottom, d / 2, top, HIDDEN)]
    _center_v(prims, 0, top + gap * 0.6, bottom - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, top, top + gap, f"s {num(s)}", text)
    dim_v(prims, bottom, hex_top, s / 2, s / 2 + gap, f"m {num(m)}", text)
    dim_v(prims, bottom, top, -s / 2, -s / 2 - gap, f"h {num(h)}", text)
    dim_h(prims, -d / 2, d / 2, bottom, bottom - gap, f"d {num(d)}", text)
    side = (-s / 2 - gap * 2.6, bottom - gap * 1.8, s / 2 + gap * 2.8, top + gap * 1.8)
    cx = side[2] + gap + corner
    cy = h / 2
    prims += _hexagon(cx, cy, s)
    prims += [Circle(cx, cy, dw / 2), Circle(cx, cy, bore / 2), Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - corner - gap * 0.6, cx + corner + gap * 0.6, cy)
    _center_v(prims, cx, cy - corner - gap * 0.6, cy + corner + gap * 0.6)
    top_view = (cx - corner - gap * 0.6, cy - corner - gap * 0.6, cx + corner + gap * 0.6, cy + corner + gap * 0.6)
    return _finish(prims, [side, top_view], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_set_screw(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Установочный винт: вид сбоку (углубление невидимой линией) и вид сверху с шестигранником."""
    d, p, dp, s, t = (dims[x] for x in ("d", "P", "dp", "s", "t"))
    length = float(length)
    c = (d - dp) / 2.0
    big = max(d, length)
    gap = 0.18 * big
    text = 0.03 * big + 0.3
    prims: list = []
    end = -length
    prims += _poly([(-d / 2, 0.0), (d / 2, 0.0), (d / 2, end + c), (dp / 2, end), (-dp / 2, end), (-d / 2, end + c)])
    prims += [Line(-s / 2, 0.0, -s / 2, -t, HIDDEN), Line(s / 2, 0.0, s / 2, -t, HIDDEN), Line(-s / 2, -t, s / 2, -t, HIDDEN)]
    minor = d - 1.082532 * p
    prims += [Line(-minor / 2, 0.0, -minor / 2, end + c, THIN), Line(minor / 2, 0.0, minor / 2, end + c, THIN)]
    _center_v(prims, 0, gap * 0.6, end - gap * 0.6)
    dim_h(prims, -d / 2, d / 2, 0.0, gap * 0.8, f"d {num(d)}", text)
    dim_v(prims, end, 0.0, d / 2, d / 2 + gap, f"l {num(length)}", text)
    dim_v(prims, -t, 0.0, -d / 2, -d / 2 - gap, f"t {num(t)}", text)
    dim_h(prims, -dp / 2, dp / 2, end, end - gap * 0.8, f"dp {num(dp)}", text)
    side = (-d / 2 - gap * 2.4, end - gap * 1.8, d / 2 + gap * 3.4, gap * 1.6)
    cx = side[2] + gap + d / 2
    cy = -length / 2 if length < 3 * d else -d
    prims += [Circle(cx, cy, d / 2), Circle(cx, cy, minor / 2, THIN)] + _hexagon(cx, cy, s)
    _center_h(prims, cx - d / 2 - gap * 0.6, cx + d / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - d / 2 - gap * 0.6, cy + d / 2 + gap * 0.6)
    dim_v(prims, cy - s / 2, cy + s / 2, cx + s / math.sqrt(3.0), cx + d / 2 + gap, f"s {num(s)}", text)
    top = (cx - d / 2 - gap, cy - d / 2 - gap, cx + d / 2 + gap * 3.2, cy + d / 2 + gap)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_pin(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Цилиндрический штифт: вид сбоку с фасками и вид с торца."""
    d, c = dims["d"], dims["c"]
    length = float(length)
    big = max(d, length)
    gap = 0.14 * big
    text = 0.025 * big + 0.3
    prims: list = []
    prims += _poly([(-d / 2 + c, 0.0), (d / 2 - c, 0.0), (d / 2, -c), (d / 2, -length + c), (d / 2 - c, -length),
                    (-d / 2 + c, -length), (-d / 2, -length + c), (-d / 2, -c)])
    prims += [Line(-d / 2, -c, d / 2, -c, THIN), Line(-d / 2, -length + c, d / 2, -length + c, THIN)]
    _center_v(prims, 0, gap * 0.6, -length - gap * 0.6)
    dim_h(prims, -d / 2, d / 2, 0.0, gap, f"d {num(d)}", text)
    dim_v(prims, -length, 0.0, d / 2, d / 2 + gap, f"l {num(length)}", text)
    dim_v(prims, -c, 0.0, -d / 2, -d / 2 - gap, f"c {num(c)}", text)
    side = (-d / 2 - gap * 2.6, -length - gap * 1.8, d / 2 + gap * 3.4, gap * 1.8)
    cx = side[2] + gap + d / 2
    cy = -min(length, 2 * d) / 2
    prims += [Circle(cx, cy, d / 2), Circle(cx, cy, d / 2 - c, THIN)]
    _center_h(prims, cx - d / 2 - gap * 0.6, cx + d / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - d / 2 - gap * 0.6, cy + d / 2 + gap * 0.6)
    end = (cx - d / 2 - gap, cy - d / 2 - gap, cx + d / 2 + gap, cy + d / 2 + gap)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


def _recess_lines(cx: float, cy: float, dims: Mapping[str, float]) -> list:
    """Шлиц (прямоугольник) или крест (два перекрытых прямоугольника) на виде сверху."""
    n, lc = dims["n"], dims["lc"]
    if not dims.get("cross"):
        return _poly([(cx - lc / 2, cy - n / 2), (cx + lc / 2, cy - n / 2), (cx + lc / 2, cy + n / 2), (cx - lc / 2, cy + n / 2)])
    h, w = lc / 2, n / 2
    return _poly([(cx - h, cy - w), (cx - w, cy - w), (cx - w, cy - h), (cx + w, cy - h), (cx + w, cy - w), (cx + h, cy - w),
                  (cx + h, cy + w), (cx + w, cy + w), (cx + w, cy + h), (cx - w, cy + h), (cx - w, cy + w), (cx - h, cy + w)])


def draw_recess_screw(dims: Mapping[str, float], length: float, head: str = "cyl") -> Drawing:
    """Винт со шлицем или крестом: вид сбоку (рисунок под головкой) и вид сверху."""
    d, p, dk, k, t = (dims[x] for x in ("d", "P", "dk", "k", "t"))
    length = float(length)
    csk = head == "csk"
    shank_end = -length if csk else -(k + length)
    big = max(dk, abs(shank_end))
    gap = 0.07 * big
    text = 0.012 * big + 0.5
    prims: list = []
    if csk:
        rim = k - (dk - d) / 2.0
        half = [(dk / 2, 0.0)] + ([(dk / 2, -rim)] if rim > 1e-9 else []) + [(d / 2, -k)]
    else:
        half = [(dk / 2, 0.0), (dk / 2, -k), (d / 2, -k)]
    half += [(d / 2, shank_end + p), (d / 2 - p, shank_end)]
    prims += _poly([(-x, y) for x, y in reversed(half)] + half)
    lc = dims["lc"]
    prims += [Line(-lc / 2, 0.0, -lc / 2, -t, HIDDEN), Line(lc / 2, 0.0, lc / 2, -t, HIDDEN),
              Line(-lc / 2, -t, lc / 2, -t, HIDDEN)]
    minor = d - 1.082532 * p
    b = dims.get("b")
    full = b is None or b >= length
    y_end = shank_end + (length if full else b)
    y_top = min(y_end, -k)
    prims += [Line(-minor / 2, shank_end, -minor / 2, y_top, THIN), Line(minor / 2, shank_end, minor / 2, y_top, THIN)]
    if not full:
        prims.append(Line(-d / 2, y_end, d / 2, y_end, OUTLINE))
    _center_v(prims, 0, gap * 0.6, shank_end - gap * 0.6)
    dim_h(prims, -dk / 2, dk / 2, 0.0, gap, f"dk {num(dk)}", text)
    dim_v(prims, -k, 0.0, dk / 2, dk / 2 + gap, f"k {num(k)}", text)
    dim_v(prims, shank_end, 0.0 if csk else -k, -dk / 2, -dk / 2 - gap, f"l {num(length)}", text)
    dim_h(prims, -d / 2, d / 2, shank_end, shank_end - gap, f"d {num(d)}", text)
    side = (-dk / 2 - gap * 2.6, shank_end - gap * 2.0, dk / 2 + gap * 3.6, gap * 1.8)
    cx = side[2] + gap * 1.2 + dk / 2 + gap
    cy = -k / 2
    prims.append(Circle(cx, cy, dk / 2))
    prims += _recess_lines(cx, cy, dims)
    _center_h(prims, cx - dk / 2 - gap * 0.6, cx + dk / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - dk / 2 - gap * 0.6, cy + dk / 2 + gap * 0.6)
    dim_h(prims, cx - dims["n"] / 2, cx + dims["n"] / 2, cy + dims["lc"] / 2, cy + dk / 2 + gap * 0.8, f"n {num(dims['n'])}", text)
    top = (cx - dk / 2 - gap, cy - dk / 2 - gap, cx + dk / 2 + gap, cy + dk / 2 + gap * 2.0)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху (шлиц или крест)", "справа")))


def draw_cyl_slot_screw(dims, length):
    return draw_recess_screw(dims, length, "cyl")


def draw_csk_slot_screw(dims, length):
    return draw_recess_screw(dims, length, "csk")


def draw_nut_square(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d, p, s, m = (dims[x] for x in ("d", "P", "s", "m"))
    bore = d - 1.082532 * p
    gap = 0.2 * s
    text = 0.035 * s + 0.3
    prims: list = []
    prims += _poly([(-s / 2, m / 2), (s / 2, m / 2), (s / 2, -m / 2), (-s / 2, -m / 2)])
    prims += [Line(-bore / 2, m / 2, -bore / 2, -m / 2, HIDDEN), Line(bore / 2, m / 2, bore / 2, -m / 2, HIDDEN),
              Line(-d / 2, m / 2, -d / 2, -m / 2, HIDDEN), Line(d / 2, m / 2, d / 2, -m / 2, HIDDEN)]
    _center_v(prims, 0, m / 2 + gap * 0.6, -m / 2 - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, m / 2, m / 2 + gap, f"s {num(s)}", text)
    dim_v(prims, -m / 2, m / 2, s / 2, s / 2 + gap, f"m {num(m)}", text)
    dim_h(prims, -d / 2, d / 2, -m / 2, -m / 2 - gap, f"d {num(d)}", text)
    side = (-s / 2 - gap * 0.6, -m / 2 - gap * 1.8, s / 2 + gap * 2.8, m / 2 + gap * 1.8)
    cx = side[2] + gap + s / 2
    prims += _poly([(cx - s / 2, -s / 2), (cx + s / 2, -s / 2), (cx + s / 2, s / 2), (cx - s / 2, s / 2)])
    prims += [Circle(cx, 0.0, bore / 2), Circle(cx, 0.0, d / 2, THIN)]
    _center_h(prims, cx - s / 2 - gap * 0.6, cx + s / 2 + gap * 0.6, 0.0)
    _center_v(prims, cx, -s / 2 - gap * 0.6, s / 2 + gap * 0.6)
    top = (cx - s / 2 - gap * 0.6, -s / 2 - gap * 0.6, cx + s / 2 + gap * 0.6, s / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def _rect(x1, y1, x2, y2, kind=OUTLINE) -> list[Line]:
    return _poly([(x1, y1), (x2, y1), (x2, y2), (x1, y2)], kind)


def draw_insert(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Вплавляемая вставка: разрез по оси (стенки кольца) и вид сверху."""
    d, p, od = dims["d"], dims["P"], dims["od"]
    length = float(dims["l"])
    bore = d - 1.082532 * p
    big = max(od, length)
    gap = 0.22 * big
    text = 0.04 * big + 0.3
    prims: list = []
    prims += _rect(-od / 2, 0.0, od / 2, -length)
    prims += [Line(-bore / 2, 0.0, -bore / 2, -length, HIDDEN), Line(bore / 2, 0.0, bore / 2, -length, HIDDEN),
              Line(-d / 2, 0.0, -d / 2, -length, THIN), Line(d / 2, 0.0, d / 2, -length, THIN)]
    _center_v(prims, 0, gap * 0.5, -length - gap * 0.5)
    dim_h(prims, -od / 2, od / 2, 0.0, gap, f"od {num(od)}", text)
    dim_v(prims, -length, 0.0, od / 2, od / 2 + gap, f"l {num(length)}", text)
    dim_h(prims, -d / 2, d / 2, -length, -length - gap, f"d {num(d)}", text)
    side = (-od / 2 - gap * 0.6, -length - gap * 1.8, od / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + od / 2
    cy = -length / 2
    prims += [Circle(cx, cy, od / 2), Circle(cx, cy, bore / 2), Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - od / 2 - gap * 0.5, cx + od / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - od / 2 - gap * 0.5, cy + od / 2 + gap * 0.5)
    top = (cx - od / 2 - gap * 0.6, cy - od / 2 - gap * 0.6, cx + od / 2 + gap * 0.6, cy + od / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез по оси", "слева"), ("Вид сверху", "справа")))


def draw_standoff(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Шестигранная стойка: вид сбоку (корпус, штифт, невидимые отверстия) и вид сверху."""
    from .shapes import _standoff_depths
    d, p, s_, tlo = dims["d"], dims["P"], dims["s"], dims.get("tlo", 0.0)
    length = float(length)
    bore = d - 1.082532 * p
    top, bottom = _standoff_depths(dims, length)
    big = max(s_, length + tlo)
    gap = 0.12 * big
    text = 0.02 * big + 0.4
    prims: list = []
    prims += _rect(-s_ / 2, 0.0, s_ / 2, -length)
    if tlo > 0:
        prims += _poly([(-d / 2, -length), (-d / 2, -length - tlo), (d / 2, -length - tlo), (d / 2, -length)], close=False)
    for x in (-bore / 2, bore / 2):
        prims.append(Line(x, 0.0, x, -top, HIDDEN))
        if bottom > 0:
            prims.append(Line(x, -length, x, -length + bottom, HIDDEN))
    _center_v(prims, 0, gap * 0.5, -length - tlo - gap * 0.5)
    dim_h(prims, -s_ / 2, s_ / 2, 0.0, gap, f"s {num(s_)}", text)
    dim_v(prims, -length, 0.0, s_ / 2, s_ / 2 + gap, f"L {num(length)}", text)
    dim_v(prims, -top, 0.0, -s_ / 2, -s_ / 2 - gap, f"гл. {num(top)}", text)
    if tlo > 0:
        dim_v(prims, -length - tlo, -length, d / 2 + gap * 0.3, s_ / 2 + gap, f"lo {num(tlo)}", text)
    side = (-s_ / 2 - gap * 2.4, -length - tlo - gap * 1.4, s_ / 2 + gap * 3.4, gap * 1.8)
    cx = side[2] + gap + s_ / math.sqrt(3.0)
    cy = -length / 2
    corner = s_ / math.sqrt(3.0)
    prims += _hexagon(cx, cy, s_) + [Circle(cx, cy, bore / 2, HIDDEN), Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - corner - gap * 0.5, cx + corner + gap * 0.5, cy)
    _center_v(prims, cx, cy - corner - gap * 0.5, cy + corner + gap * 0.5)
    topv = (cx - corner - gap * 0.6, cy - corner - gap * 0.6, cx + corner + gap * 0.6, cy + corner + gap * 0.6)
    return _finish(prims, [side, topv], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_t_nut(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d, p, l, w, h = (dims[x] for x in ("d", "P", "l", "w", "h"))
    bore = d - 1.082532 * p
    gap = 0.22 * max(l, w)
    text = 0.04 * max(l, w) + 0.3
    prims: list = []
    prims += _rect(-l / 2, -h / 2, l / 2, h / 2)
    prims += [Line(-bore / 2, h / 2, -bore / 2, -h / 2, HIDDEN), Line(bore / 2, h / 2, bore / 2, -h / 2, HIDDEN)]
    _center_v(prims, 0, h / 2 + gap * 0.5, -h / 2 - gap * 0.5)
    dim_h(prims, -l / 2, l / 2, h / 2, h / 2 + gap, f"l {num(l)}", text)
    dim_v(prims, -h / 2, h / 2, l / 2, l / 2 + gap, f"h {num(h)}", text)
    side = (-l / 2 - gap * 0.6, -h / 2 - gap * 1.2, l / 2 + gap * 2.8, h / 2 + gap * 1.8)
    cx = side[2] + gap + l / 2
    prims += _rect(cx - l / 2, -w / 2, cx + l / 2, w / 2) + [Circle(cx, 0.0, bore / 2), Circle(cx, 0.0, d / 2, THIN)]
    _center_h(prims, cx - l / 2 - gap * 0.5, cx + l / 2 + gap * 0.5, 0.0)
    _center_v(prims, cx, -w / 2 - gap * 0.5, w / 2 + gap * 0.5)
    dim_v(prims, -w / 2, w / 2, cx + l / 2, cx + l / 2 + gap, f"w {num(w)}", text)
    top = (cx - l / 2 - gap * 0.6, -w / 2 - gap * 0.6, cx + l / 2 + gap * 2.4, w / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_romb_nut(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d, p, l, w, h, sh = (dims[x] for x in ("d", "P", "l", "w", "h", "sh"))
    bore = d - 1.082532 * p
    total = l + sh
    gap = 0.2 * max(total, w)
    text = 0.04 * max(total, w) + 0.3
    prims: list = []
    off = total / 2
    top = [(-off, -w / 2), (-off + l, -w / 2), (off, w / 2), (off - l, w / 2)]
    prims += _poly(top) + [Circle(0.0, 0.0, bore / 2), Circle(0.0, 0.0, d / 2, THIN)]
    _center_h(prims, -off - gap * 0.4, off + gap * 0.4, 0.0)
    _center_v(prims, 0.0, -w / 2 - gap * 0.4, w / 2 + gap * 0.4)
    dim_h(prims, -off, off, w / 2, w / 2 + gap, f"{num(total)}", text)
    dim_v(prims, -w / 2, w / 2, off, off + gap, f"w {num(w)}", text)
    plan = (-off - gap * 0.6, -w / 2 - gap * 0.6, off + gap * 2.4, w / 2 + gap * 1.8)
    cy = plan[1] - gap * 1.6 - h / 2
    prims += _rect(-off, cy - h / 2, off, cy + h / 2)
    dim_v(prims, cy - h / 2, cy + h / 2, off, off + gap, f"h {num(h)}", text)
    side = (-off - gap * 0.6, cy - h / 2 - gap * 0.6, off + gap * 2.4, cy + h / 2 + gap * 0.6)
    return _finish(prims, [plan, side], (("Вид сверху", "вверху"), ("Вид сбоку", "внизу")))


def draw_plate_nut2(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    d, p, l, w, h, s = (dims[x] for x in ("d", "P", "l", "w", "h", "s"))
    bore = d - 1.082532 * p
    gap = 0.2 * max(l, w * 2)
    text = 0.03 * max(l, w * 2) + 0.3
    prims: list = []
    prims += _rect(-l / 2, -w / 2, l / 2, w / 2)
    for sx in (-s / 2, s / 2):
        prims += [Circle(sx, 0.0, bore / 2), Circle(sx, 0.0, d / 2, THIN)]
        _center_v(prims, sx, -w / 2 - gap * 0.3, w / 2 + gap * 0.3)
    _center_h(prims, -l / 2 - gap * 0.3, l / 2 + gap * 0.3, 0.0)
    dim_h(prims, -l / 2, l / 2, w / 2, w / 2 + gap, f"l {num(l)}", text)
    dim_h(prims, -s / 2, s / 2, -w / 2, -w / 2 - gap, f"s {num(s)}", text)
    dim_v(prims, -w / 2, w / 2, l / 2, l / 2 + gap, f"w {num(w)}", text)
    plan = (-l / 2 - gap * 0.5, -w / 2 - gap * 1.8, l / 2 + gap * 2.4, w / 2 + gap * 1.8)
    cy = plan[1] - gap * 1.0 - h / 2
    prims += _rect(-l / 2, cy - h / 2, l / 2, cy + h / 2)
    dim_v(prims, cy - h / 2, cy + h / 2, l / 2, l / 2 + gap, f"h {num(h)}", text)
    side = (-l / 2 - gap * 0.5, cy - h / 2 - gap * 0.6, l / 2 + gap * 2.4, cy + h / 2 + gap * 0.6)
    return _finish(prims, [plan, side], (("Вид сверху", "вверху"), ("Вид сбоку", "внизу")))


def draw_hammer_nut(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Т-гайка «молоток»: профиль (скосы, шейка), вид сверху с отверстием."""
    from .shapes import _hnut_points

    d, p, l, w, h = (dims[x] for x in ("d", "P", "l", "w", "h"))
    bore = d - 1.082532 * p
    gap = 0.22 * max(l, w)
    text = 0.04 * max(l, w) + 0.3
    pts = _hnut_points(dims)
    prims: list = [Poly(tuple((x, y - h / 2.0) for x, y in pts), "#C4C7CB")]
    prims += [Line(-bore / 2, h / 2, -bore / 2, -h / 2, HIDDEN), Line(bore / 2, h / 2, bore / 2, -h / 2, HIDDEN)]
    _center_v(prims, 0, h / 2 + gap * 0.5, -h / 2 - gap * 0.5)
    dim_h(prims, -l / 2, l / 2, h / 2, h / 2 + gap, f"l {num(l)}", text)
    dim_v(prims, -h / 2, h / 2, l / 2, l / 2 + gap, f"h {num(h)}", text)
    side = (-l / 2 - gap * 0.6, -h / 2 - gap * 1.2, l / 2 + gap * 2.8, h / 2 + gap * 1.8)
    cx = side[2] + gap + l / 2
    prims += _rect(cx - l / 2, -w / 2, cx + l / 2, w / 2) + [Circle(cx, 0.0, bore / 2), Circle(cx, 0.0, d / 2, THIN)]
    _center_h(prims, cx - l / 2 - gap * 0.5, cx + l / 2 + gap * 0.5, 0.0)
    _center_v(prims, cx, -w / 2 - gap * 0.5, w / 2 + gap * 0.5)
    dim_v(prims, -w / 2, w / 2, cx + l / 2, cx + l / 2 + gap, f"w {num(w)}", text)
    top = (cx - l / 2 - gap * 0.6, -w / 2 - gap * 0.6, cx + l / 2 + gap * 2.4, w / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Профиль", "слева"), ("Вид сверху", "справа")))


def draw_t_bolt(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    from .shapes import _tbolt_points

    d, hl, hw, hh = (dims[x] for x in ("d", "hl", "hw", "hh"))
    hb = dims.get("hb", 0.0)
    big_l = float(length or 20.0)
    total = hh + big_l
    gap = 0.12 * max(total, hl)
    text = 0.03 * max(total, hl) + 0.3
    prims: list = [Poly(tuple((u, y - hh) for u, y in _tbolt_points(dims)), "#C4C7CB")]    # верх головки на y = 0
    prims += _rect(-d / 2, -hh - big_l, d / 2, -hh - hb)                                   # стержень под шейкой
    _center_v(prims, 0.0, gap * 0.4, -total - gap * 0.4)
    dim_h(prims, -hl / 2, hl / 2, 0.0, gap, f"hl {num(hl)}", text)
    dim_v(prims, -hh, 0.0, hl / 2, hl / 2 + gap, f"hh {num(hh)}", text)
    dim_v(prims, -total, -hh, d / 2, hl / 2 + gap * 1.6, f"L {num(big_l)}", text)
    side = (-hl / 2 - gap * 0.5, -total - gap * 0.6, hl / 2 + gap * 3.2, gap * 1.8)
    cx = side[2] + gap + hl / 2
    cy = -hh / 2
    prims += _rect(cx - hl / 2, cy - hw / 2, cx + hl / 2, cy + hw / 2) + [Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - hl / 2 - gap * 0.4, cx + hl / 2 + gap * 0.4, cy)
    dim_v(prims, cy - hw / 2, cy + hw / 2, cx + hl / 2, cx + hl / 2 + gap, f"hw {num(hw)}", text)
    top = (cx - hl / 2 - gap * 0.5, cy - hw / 2 - gap * 0.6, cx + hl / 2 + gap * 2.4, cy + hw / 2 + gap * 0.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид на головку", "справа")))


def draw_fitting_male(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Штуцер push-in: резьба внизу, шестигранник, корпус и гнездо под трубку вверху."""
    dt, a, s_, hh, db, l, tube, ts = (dims[x] for x in ("dt", "a", "s", "hh", "db", "l", "tube", "ts"))
    gap = 0.18 * max(s_, l)
    text = 0.03 * max(s_, l) + 0.3
    body_h = l - a - hh
    prims: list = []
    # снизу вверх: резьба (от 0 до a), шестигранник (a..a+hh), корпус (до l)
    y_hex0, y_hex1 = a, a + hh
    prims += _poly([(-dt / 2, 0.0), (dt / 2, 0.0), (dt / 2, y_hex0), (s_ / 2, y_hex0), (s_ / 2, y_hex1), (db / 2, y_hex1),
                    (db / 2, l), (-db / 2, l), (-db / 2, y_hex1), (-s_ / 2, y_hex1), (-s_ / 2, y_hex0), (-dt / 2, y_hex0)])
    prims += _rect(-tube / 2, l - ts, tube / 2, l, HIDDEN)
    prims += [Line(-s_ / 2, y_hex0, s_ / 2, y_hex0, THIN), Line(-s_ / 2, y_hex1, s_ / 2, y_hex1, THIN)]
    _center_v(prims, 0, -gap * 0.5, l + gap * 0.5)
    dim_h(prims, -s_ / 2, s_ / 2, y_hex1, l + gap, f"s {num(s_)}", text)
    dim_v(prims, 0.0, l, s_ / 2, s_ / 2 + gap, f"l {num(l)}", text)
    dim_v(prims, 0.0, a, -s_ / 2, -s_ / 2 - gap, f"a {num(a)}", text)
    dim_h(prims, -dt / 2, dt / 2, 0.0, -gap, f"d {num(dt)}", text)
    side = (-s_ / 2 - gap * 2.4, -gap * 1.8, s_ / 2 + gap * 3.4, l + gap * 2.4)
    cx = side[2] + gap + s_ / math.sqrt(3.0)
    cy = l / 2
    corner = s_ / math.sqrt(3.0)
    prims += _hexagon(cx, cy, s_) + [Circle(cx, cy, db / 2, THIN), Circle(cx, cy, tube / 2, HIDDEN)]
    _center_h(prims, cx - corner - gap * 0.5, cx + corner + gap * 0.5, cy)
    _center_v(prims, cx, cy - corner - gap * 0.5, cy + corner + gap * 0.5)
    dim_h(prims, cx - tube / 2, cx + tube / 2, cy, cy + corner + gap * 0.3, f"трубка {num(tube)}", text)
    topv = (cx - corner - gap * 0.6, cy - corner - gap * 0.6, cx + corner + gap * 0.6, cy + corner + gap * 1.2)
    return _finish(prims, [side, topv], (("Вид сбоку (резьба внизу)", "слева"), ("Вид сверху", "справа")))


def draw_fitting_union(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    tube, db, l, ts = (dims[x] for x in ("tube", "db", "l", "ts"))
    gap = 0.2 * max(db, l)
    text = 0.03 * max(db, l) + 0.3
    prims: list = []
    prims += _rect(-db / 2, 0.0, db / 2, -l)
    prims += _rect(-tube / 2, 0.0, tube / 2, -ts, HIDDEN) + _rect(-tube / 2, -l, tube / 2, -l + ts, HIDDEN)
    _center_v(prims, 0, gap * 0.5, -l - gap * 0.5)
    dim_h(prims, -db / 2, db / 2, 0.0, gap, f"D {num(db)}", text)
    dim_v(prims, -l, 0.0, db / 2, db / 2 + gap, f"l {num(l)}", text)
    side = (-db / 2 - gap * 0.6, -l - gap * 0.8, db / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + db / 2
    cy = -l / 2
    prims += [Circle(cx, cy, db / 2), Circle(cx, cy, tube / 2, HIDDEN)]
    _center_h(prims, cx - db / 2 - gap * 0.5, cx + db / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - db / 2 - gap * 0.5, cy + db / 2 + gap * 0.5)
    dim_h(prims, cx - tube / 2, cx + tube / 2, cy, cy + db / 2 + gap * 0.5, f"трубка {num(tube)}", text)
    topv = (cx - db / 2 - gap * 0.6, cy - db / 2 - gap * 0.6, cx + db / 2 + gap * 0.6, cy + db / 2 + gap * 1.2)
    return _finish(prims, [side, topv], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


def draw_tslot_profile(dims: Mapping[str, float], length: float | None, fill: str | None = None) -> Drawing:
    """Сечение алюминиевого профиля с размерами (длина профиля указана в расшифровке, а не на чертеже)."""
    sec = _ps.section(dims)
    p, nx, ny = dims["p"], int(dims["nx"]), int(dims["ny"])
    w, h = nx * p, ny * p
    gap = 0.16 * max(w, h)
    text = gap * 0.28
    prims: list = [Poly(tuple(_ps.path_points(sec.outer, 24)), fill or "#C4C7CB")]
    for v in sec.voids:
        if isinstance(v, _ps.Circle):
            pts = [(v.cx + v.r * math.cos(t * math.pi / 36), v.cy + v.r * math.sin(t * math.pi / 36)) for t in range(72)]
        else:
            pts = _ps.path_points(v, 24)
        prims.append(Poly(tuple(pts), None, True, THIN))
    _center_h(prims, -w / 2 - gap * 0.5, w / 2 + gap * 0.5, 0.0)
    _center_v(prims, 0.0, -h / 2 - gap * 0.5, h / 2 + gap * 0.5)
    dim_h(prims, -w / 2, w / 2, h / 2, h / 2 + gap, f"{num(w)}", text)
    dim_v(prims, -h / 2, h / 2, w / 2, w / 2 + gap, f"{num(h)}", text)
    sw, depth = dims["sw"], dims["D"]
    sm = int(dims.get("sm", 15))                       # у профилей R и T пазы не на всех сторонах: размеры только у сторон с пазом
    if sm & 1:
        dim_h(prims, -sw / 2, sw / 2, -h / 2, -h / 2 - gap, f"sw {num(sw)}", text)
    if sm == 15:
        dim_v(prims, h / 2 - depth, h / 2, -w / 2, -w / 2 - gap, f"D {num(depth)}", text)
    elif sm & 1:
        dim_v(prims, -h / 2, -h / 2 + depth, -w / 2, -w / 2 - gap, f"D {num(depth)}", text)
    region = (-w / 2 - gap * 2.6, -h / 2 - gap * 1.9, w / 2 + gap * 2.6, h / 2 + gap * 1.9)
    return _finish(prims, [region], (("Сечение профиля", f"{num(w)} х {num(h)}"),))


def draw_angle_profile(dims: Mapping[str, float], length: float | None = None, fill: str | None = None) -> Drawing:
    """Сечение алюминиевого уголка с размерами (длина указана в расшифровке)."""
    a, b, t = dims["a"], dims["b"], dims["t"]
    gap = 0.2 * max(a, b)
    text = gap * 0.25
    prims: list = [Poly(((0, 0), (a, 0), (a, t), (t, t), (t, b), (0, b)), fill or "#C4C7CB")]
    dim_h(prims, 0.0, a, 0.0, -gap, f"a {num(a)}", text)
    dim_v(prims, 0.0, b, 0.0, -gap, f"b {num(b)}", text)
    dim_h(prims, a - t, a, t, t + gap * 0.9, f"t {num(t)}", text)
    region = (-gap * 2.2, -gap * 1.9, a + gap * 1.2, b + gap * 0.6)
    return _finish(prims, [region], (("Сечение уголка", f"{num(a)} х {num(b)} х {num(t)}"),))


def draw_plate_poly(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Пластина-соединитель в плане: контур, отверстия, габаритные размеры."""
    from .shapes import _plate_section, _indexed_points

    sec = _plate_section(dims)
    pts = _ps.path_points(sec.outer, 12)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = x1 - x0, y1 - y0
    gap = 0.14 * max(w, h)
    text = gap * 0.3
    prims: list = [Poly(tuple(pts), "#C4C7CB")]
    for hx, hy in _indexed_points(dims, "h"):
        prims.append(Circle(hx, hy, dims["hd"] / 2.0))
    dim_h(prims, x0, x1, y1, y1 + gap, f"{num(w)}", text)
    dim_v(prims, y0, y1, x1, x1 + gap, f"{num(h)}", text)
    region = (x0 - gap * 0.6, y0 - gap * 0.6, x1 + gap * 2.0, y1 + gap * 1.6)
    return _finish(prims, [region], (("Вид сверху", f"толщина {num(dims['t'])}, отверстия Ø{num(dims['hd'])}"),))


def draw_angle_bracket(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    from .shapes import _bracket_section, _bracket_holes

    w, a, b, t = dims["w"], dims["a"], dims["b"], dims["t"]
    hd = dims["hd"]
    xs, ya, yb = _bracket_holes(dims)
    gap = 0.16 * max(a, b, w)
    text = gap * 0.28
    prims: list = [Poly(tuple(_ps.path_points(_bracket_section(dims).outer, 14)), "#C4C7CB")]
    dim_h(prims, 0.0, a, 0.0, -gap, f"a {num(a)}", text)
    dim_v(prims, 0.0, b, 0.0, -gap, f"b {num(b)}", text)
    dim_h(prims, a - t, a, t, t + gap * 0.9, f"t {num(t)}", text)
    side = (-gap * 2.2, -gap * 1.9, a + gap * 1.2, b + gap * 1.2)
    # вид на полку a: ширина w по вертикали, отверстия на расстояниях ya от наружного угла
    ox = side[2] + gap * 2.0
    cy = b / 2.0
    prims += _rect(ox, cy - w / 2.0, ox + a, cy + w / 2.0)
    for x in ya:
        for z in xs:
            prims.append(Circle(ox + x, cy + z, hd / 2.0))
    dim_v(prims, cy - w / 2.0, cy + w / 2.0, ox + a, ox + a + gap, f"w {num(w)}", text)
    plan = (ox - gap * 0.4, cy - w / 2.0 - gap * 0.6, ox + a + gap * 2.4, cy + w / 2.0 + gap * 0.6)
    return _finish(prims, [side, plan], (("Вид сбоку", "слева"), ("Вид на полку a", "справа")))


def draw_leveling_foot(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    from .shapes import _foot_points

    d, big_f, big_l = dims["d"], dims["F"], dims["L"]
    pts = _foot_points(dims)
    gap = 0.14 * max(big_f, big_l)
    text = gap * 0.28
    prims: list = [Poly(tuple([(x, y) for x, y in pts[1:-1]] + [(-x, y) for x, y in reversed(pts[1:-1])]), "#C4C7CB")]
    _center_v(prims, 0.0, gap * 0.4, -big_l - gap * 0.4)
    dim_h(prims, -big_f / 2.0, big_f / 2.0, -big_l, -big_l - gap, f"F {num(big_f)}", text)
    dim_v(prims, -big_l, 0.0, big_f / 2.0, big_f / 2.0 + gap, f"L {num(big_l)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, 0.0, gap, f"M{num(d)}", text)
    side = (-big_f / 2.0 - gap * 0.6, -big_l - gap * 1.8, big_f / 2.0 + gap * 3.0, gap * 1.8)
    cx = side[2] + gap * 0.8 + big_f / 2.0
    cy = -big_l / 2.0
    prims += [Circle(cx, cy, big_f / 2.0), Circle(cx, cy, dims["dn"] / 2.0, THIN), Circle(cx, cy, d / 2.0)]
    _center_h(prims, cx - big_f / 2.0 - gap * 0.4, cx + big_f / 2.0 + gap * 0.4, cy)
    _center_v(prims, cx, cy - big_f / 2.0 - gap * 0.4, cy + big_f / 2.0 + gap * 0.4)
    top = (cx - big_f / 2.0 - gap * 0.6, cy - big_f / 2.0 - gap * 0.6, cx + big_f / 2.0 + gap * 0.6, cy + big_f / 2.0 + gap * 0.6)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_pulley(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Шкив: разрез по оси слева (контур и размеры) и вид с торца справа."""
    from .shapes import _pulley_points, _pulley_total

    big_d = max(dims["fd"], dims["od"], dims.get("hd", 0.0))
    total = _pulley_total(dims)
    gap = 0.16 * max(big_d, total)
    text = gap * 0.28
    pts = _pulley_points(dims)
    right = [(x, y) for x, y in pts]
    prims: list = [Poly(tuple(right), "#C4C7CB"), Poly(tuple((-x, y) for x, y in right), "#C4C7CB")]
    _center_v(prims, 0.0, gap * 0.4, -total - gap * 0.4)
    dim_h(prims, -dims["od"] / 2.0, dims["od"] / 2.0, -total, -total - gap, f"Ø{num(dims['od'])}", text)
    dim_v(prims, -total, 0.0, big_d / 2.0, big_d / 2.0 + gap, f"{num(total)}", text)
    dim_h(prims, -dims["bore"] / 2.0, dims["bore"] / 2.0, 0.0, gap, f"Ø{num(dims['bore'])}", text)
    side = (-big_d / 2.0 - gap * 0.6, -total - gap * 1.8, big_d / 2.0 + gap * 2.6, gap * 1.8)
    cx = side[2] + gap * 0.8 + big_d / 2.0
    cy = -total / 2.0
    prims += [Circle(cx, cy, big_d / 2.0), Circle(cx, cy, dims["od"] / 2.0, THIN), Circle(cx, cy, dims["bore"] / 2.0)]
    _center_h(prims, cx - big_d / 2.0 - gap * 0.4, cx + big_d / 2.0 + gap * 0.4, cy)
    _center_v(prims, cx, cy - big_d / 2.0 - gap * 0.4, cy + big_d / 2.0 + gap * 0.4)
    top = (cx - big_d / 2.0 - gap * 0.6, cy - big_d / 2.0 - gap * 0.6, cx + big_d / 2.0 + gap * 0.6, cy + big_d / 2.0 + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез", "слева"), ("Вид с торца", "справа")))


def draw_lead_screw(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Трапецеидальный винт: вид сбоку; длинный винт рисуется укороченным с линией обрыва (размер L настоящий)."""
    d = dims["d"]
    big_l = float(length or 100.0)
    shown = min(big_l, 12.0 * d)
    gap = 0.9 * d
    text = 0.3 * d
    prims: list = []
    prims += _rect(0.0, -d / 2.0, shown, d / 2.0)
    if shown < big_l:                                           # линия обрыва: зигзаг в двух местах
        x = shown * 0.55
        prims += [Line(x - 0.3 * d, d / 2.0, x, -0.2 * d, THIN), Line(x, -0.2 * d, x + 0.3 * d, d / 2.0 - d, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, 0.0)
    dim_h(prims, 0.0, shown, d / 2.0, d / 2.0 + gap, f"L {num(big_l)}", text)
    dim_v(prims, -d / 2.0, d / 2.0, shown, shown + gap, f"Tr{num(d)}", text)
    region = (-gap * 0.6, -d / 2.0 - gap * 0.6, shown + gap * 3.0, d / 2.0 + gap * 1.8)
    return _finish(prims, [region], (("Вид сбоку", "шаг резьбы P " + num(dims["P"])),))


def draw_roller_wheel(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Колесо ролика: разрез по оси слева (профиль с V-канавкой или гладкий) и вид с торца справа."""
    from .shapes import _wheel_points

    d, w, bore = dims["D"], dims["W"], dims["bore"]
    pts = _wheel_points(dims)
    gap = 0.16 * max(d, w)
    text = gap * 0.28
    half = [(x, y + w / 2.0) for x, y in pts]
    prims: list = [Poly(tuple(half), "#C4C7CB"), Poly(tuple((-x, y) for x, y in half), "#C4C7CB")]
    _center_v(prims, 0.0, w / 2.0 + gap * 0.4, -w / 2.0 - gap * 0.4)
    dim_h(prims, -d / 2.0, d / 2.0, -w / 2.0, -w / 2.0 - gap, f"Ø{num(d)}", text)
    dim_v(prims, -w / 2.0, w / 2.0, d / 2.0, d / 2.0 + gap, f"{num(w)}", text)
    side = (-d / 2.0 - gap * 0.6, -w / 2.0 - gap * 1.8, d / 2.0 + gap * 2.6, w / 2.0 + gap * 0.8)
    cx = side[2] + gap * 0.8 + d / 2.0
    prims += [Circle(cx, 0.0, d / 2.0), Circle(cx, 0.0, dims["rf"], THIN), Circle(cx, 0.0, bore / 2.0)]
    if dims.get("rg", 0.0) > 0:
        prims.append(Circle(cx, 0.0, dims["rg"], THIN))
    _center_h(prims, cx - d / 2.0 - gap * 0.4, cx + d / 2.0 + gap * 0.4, 0.0)
    _center_v(prims, cx, -d / 2.0 - gap * 0.4, d / 2.0 + gap * 0.4)
    top = (cx - d / 2.0 - gap * 0.6, -d / 2.0 - gap * 0.6, cx + d / 2.0 + gap * 0.6, d / 2.0 + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез", "слева"), ("Вид с торца", "справа")))


DRAWERS = {"cap_screw": draw_cap_screw, "csk_screw": draw_csk_screw, "button_screw": draw_button_screw, "flange_button_screw": draw_flange_screw,
           "washer_flat": draw_washer, "washer_spring": draw_spring_washer, "nut_hex": draw_nut_hex,
           "hex_bolt": draw_hex_bolt, "nut_nyloc": draw_nut_nyloc, "set_screw": draw_set_screw, "pin_dowel": draw_pin,
           "cyl_slot_screw": draw_cyl_slot_screw, "csk_slot_screw": draw_csk_slot_screw, "nut_square": draw_nut_square,
           "insert_knurled": draw_insert, "standoff_hex": draw_standoff, "t_nut": draw_t_nut,
           "romb_nut": draw_romb_nut, "hammer_nut": draw_hammer_nut, "plate_nut2": draw_plate_nut2, "t_bolt": draw_t_bolt,
           "roller_wheel": draw_roller_wheel, "pulley": draw_pulley, "lead_screw": draw_lead_screw, "angle_profile": draw_angle_profile, "plate_poly": draw_plate_poly, "angle_bracket": draw_angle_bracket,
           "leveling_foot": draw_leveling_foot, "fitting_male": draw_fitting_male, "fitting_union": draw_fitting_union, "tslot_profile": draw_tslot_profile}

# расшифровка букв размеров для подсказки в окне (буква, что это, ключ в таблице)
LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "cap_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр головки", "dk"),
                  ("k", "высота головки", "k"), ("s", "размер под ключ", "s"),
                  ("t", "глубина под ключ", "t"), ("b", "длина резьбы от конца", "b"),
                  ("l", "длина под головкой", "")],
    "csk_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр головки", "dk"),
                  ("k", "высота головки", "k"), ("s", "размер под ключ", "s"), ("t", "глубина под ключ", "t"),
                  ("b", "длина резьбы от конца", "b"), ("l", "длина с головкой", "")],
    "button_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр головки", "dk"),
                     ("k", "высота головки", "k"), ("s", "размер под ключ", "s"), ("t", "глубина под ключ", "t"),
                     ("b", "длина резьбы от конца", "b"), ("l", "длина под головкой", "")],
    "flange_button_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр купола", "dk"),
                            ("dc", "диаметр фланца", "dc"), ("k", "высота головки", "k"), ("c", "толщина фланца", "c"),
                            ("s", "размер под ключ", "s"), ("t", "глубина под ключ", "t"),
                            ("b", "длина резьбы от конца", "b"), ("l", "длина под головкой", "")],
    "washer_spring": [("d1", "внутренний диаметр", "d1"), ("b", "ширина кольца", "b"), ("s", "толщина (и разрыв)", "s")],
    "washer_flat": [("d1", "внутренний диаметр", "d1"), ("d2", "наружный диаметр", "d2"), ("h", "толщина", "h")],
    "hex_bolt": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("s", "размер под ключ", "s"),
                 ("k", "высота головки", "k"), ("dw", "начало фаски (диаметр)", "dw"), ("b", "длина резьбы от конца", "b"),
                 ("l", "длина под головкой", "")],
    "cyl_slot_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр головки", "dk"),
                       ("k", "высота головки", "k"), ("n", "ширина шлица или луча креста", "n"),
                       ("lc", "длина шлица или луча", "lc"), ("t", "глубина шлица", "t"), ("l", "длина под головкой", "")],
    "csk_slot_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dk", "диаметр головки", "dk"),
                       ("k", "высота головки", "k"), ("n", "ширина шлица или луча креста", "n"),
                       ("lc", "длина шлица или луча", "lc"), ("t", "глубина шлица", "t"), ("l", "длина с головкой", "")],
    "insert_knurled": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("od", "наружный диаметр", "od"), ("l", "длина", "l")],
    "standoff_hex": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("s", "размер под ключ", "s"),
                     ("tli", "наибольшая глубина резьбы в торце", "tli"), ("tlo", "длина штифта (0: гайка-гайка)", "tlo"),
                     ("L", "длина корпуса", "")],
    "t_nut": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("l", "длина", "l"), ("w", "ширина", "w"), ("h", "высота", "h")],
    "fitting_male": [("dt", "наружный диаметр резьбы", "dt"), ("P", "шаг резьбы", "P"), ("a", "длина резьбы", "a"),
                     ("s", "размер под ключ", "s"), ("hh", "высота шестигранника", "hh"), ("db", "диаметр корпуса", "db"),
                     ("l", "общая длина", "l"), ("tube", "наружный диаметр трубки", "tube"), ("ts", "глубина гнезда под трубку", "ts")],
    "fitting_union": [("tube", "наружный диаметр трубки", "tube"), ("db", "диаметр корпуса", "db"), ("l", "общая длина", "l"),
                      ("ts", "глубина гнезда под трубку", "ts")],
    "nut_square": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("s", "сторона квадрата", "s"),
                   ("m", "высота гайки", "m")],
    "set_screw": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("dp", "диаметр конца (торца или вершины)", "dp"),
                  ("s", "размер под ключ", "s"), ("t", "глубина под ключ", "t"), ("l", "длина", "")],
    "pin_dowel": [("d", "диаметр", "d"), ("c", "фаска на торцах", "c"), ("l", "длина", "")],
    "nut_nyloc": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("s", "размер под ключ", "s"),
                  ("m", "высота шестигранника", "m"), ("h", "полная высота", "h"), ("dw", "диаметр буртика и фаски", "dw")],
    "nut_hex": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("s", "размер под ключ", "s"),
                ("m", "высота гайки", "m"), ("dw", "начало фаски (диаметр)", "dw")],
    "romb_nut": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("l", "сторона вдоль длины", "l"), ("w", "ширина", "w"),
                 ("sh", "сдвиг сторон", "sh"), ("h", "толщина", "h")],
    "plate_nut2": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("l", "длина", "l"), ("w", "ширина", "w"),
                   ("s", "шаг отверстий", "s"), ("h", "толщина", "h")],
    "t_bolt": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("hl", "длина головки", "hl"), ("hw", "ширина головки", "hw"),
               ("hh", "высота тела головки", "hh"), ("hb", "высота шейки", "hb"), ("bw", "ширина шейки", "bw"),
               ("tp", "скос торца по ширине", "tp"), ("th", "высота скоса", "th"), ("L", "длина стержня", "")],
    "hammer_nut": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("l", "ширина", "l"), ("w", "глубина вдоль паза", "w"),
                   ("h", "полная высота", "h"), ("hb", "высота шейки", "hb"), ("bw", "ширина шейки", "bw"),
                   ("tp", "скос торца по ширине", "tp"), ("th", "высота скоса", "th")],
    "angle_profile": [("a", "полка a", "a"), ("b", "полка b", "b"), ("t", "толщина", "t"), ("L", "длина", "")],
    "plate_poly": [("t", "толщина", "t"), ("hd", "диаметр отверстий", "hd"), ("rc", "радиус скругления углов", "rc")],
    "angle_bracket": [("w", "ширина", "w"), ("a", "полка a", "a"), ("b", "полка b", "b"), ("t", "толщина листа", "t"),
                      ("ri", "внутренний радиус изгиба", "ri"), ("hd", "диаметр отверстий", "hd"), ("hp", "шаг отверстий", "hp"),
                      ("h0", "первое отверстие от угла", "h0")],
    "leveling_foot": [("d", "резьба", "d"), ("P", "шаг резьбы", "P"), ("F", "диаметр основания", "F"), ("L", "длина стержня", "L"),
                      ("hp", "высота диска", "hp"), ("hc", "высота конуса", "hc"), ("dn", "диаметр шейки", "dn")],
    "pulley": [("bore", "диаметр отверстия", "bore"), ("od", "диаметр вершин зубьев", "od"), ("tw", "ширина зубьев", "tw"),
               ("fd", "диаметр бортов", "fd"), ("ft1", "толщина борта у ступицы", "ft1"), ("ft2", "толщина дальнего борта", "ft2"),
               ("hd", "диаметр ступицы", "hd"), ("hl", "длина ступицы", "hl")],
    "lead_screw": [("d", "наружный диаметр", "d"), ("P", "шаг резьбы", "P"), ("L", "длина", "")],
    "roller_wheel": [("bore", "диаметр отверстия", "bore"), ("D", "диаметр протектора", "D"), ("W", "ширина", "W"),
                     ("rf", "радиус у торца", "rf"), ("xp", "вершина протектора от середины", "xp"), ("rg", "радиус дна V-канавки", "rg")],
    "tslot_profile": [("p", "шаг пазов (серия)", "p"), ("sw", "ширина горловины паза", "sw"), ("D", "глубина паза", "D"),
                      ("cw", "ширина полости паза", "cw"), ("rc", "радиус наружных углов", "rc"), ("L", "длина профиля", "")],
}


def draw(shape_id: str, dims: Mapping[str, float], length: float | None, fill: str | None = None) -> Drawing:
    """Чертёж формы. fill: цвет заливки (#RRGGBB) для форм с сечением (профиль), у остальных не используется."""
    if shape_id not in DRAWERS:
        raise KeyError(f"для формы {shape_id} нет чертежа")
    if shape_id in FILLABLE:
        return DRAWERS[shape_id](dims, length, fill=fill)
    return DRAWERS[shape_id](dims, length)


FILLABLE = {"tslot_profile", "angle_profile"}


def legend(shape_id: str, dims: Mapping[str, float], length: float | None) -> list[tuple[str, str, str]]:
    """Строки «буква, смысл, значение» для таблицы рядом с чертежом."""
    rows = []
    for letter, meaning, key in LEGENDS.get(shape_id, []):
        if key and key not in dims:        # необязательный размер (например длина резьбы b у винта с резьбой на всю длину)
            continue
        value = length if (letter in ("l", "L") and not key) else dims.get(key)
        rows.append((letter, meaning, "" if value is None else num(value)))
    return rows


# --- вывод: SVG (самопроверка) и Tk ---------------------------------------------------------------------
_SVG_STYLE = {OUTLINE: ("#1B1F27", 1.6, ""), THIN: ("#667085", 0.8, ""), CENTER: ("#667085", 0.6, "10 2 2 2"),
              HIDDEN: ("#667085", 0.8, "4 3"), DIM: ("#2563EB", 0.8, "")}


def to_svg(drawing: Drawing, width_px: int = 760) -> str:
    """Чертёж как SVG-текст (для проверки глазами и для документации)."""
    x0, y0, x1, y1 = drawing.bounds
    margin = 0.04 * max(drawing.width, drawing.height)
    w, h = drawing.width + 2 * margin, drawing.height + 2 * margin
    scale = width_px / w
    sx = lambda x: (x - x0 + margin) * scale
    sy = lambda y: (y1 - y + margin) * scale
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{int(h * scale)}">',
           '<rect width="100%" height="100%" fill="white"/>']
    for pr in drawing.prims:
        if isinstance(pr, Line):
            color, wd, dash = _SVG_STYLE[pr.kind]
            d = f' stroke-dasharray="{dash}"' if dash else ""
            out.append(f'<line x1="{sx(pr.x1):.1f}" y1="{sy(pr.y1):.1f}" x2="{sx(pr.x2):.1f}" y2="{sy(pr.y2):.1f}" '
                       f'stroke="{color}" stroke-width="{wd * 1.5}"{d}/>')
        elif isinstance(pr, Poly):
            color, wd, dash = _SVG_STYLE[pr.kind]
            pts = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pr.points)
            fill = "white" if pr.hole else (pr.fill or "none")
            out.append(f'<polygon points="{pts}" fill="{fill}" stroke="{color}" stroke-width="{wd * 1.5}"/>')
        elif isinstance(pr, Circle):
            color, wd, dash = _SVG_STYLE[pr.kind]
            out.append(f'<circle cx="{sx(pr.cx):.1f}" cy="{sy(pr.cy):.1f}" r="{pr.r * scale:.1f}" fill="none" '
                       f'stroke="{color}" stroke-width="{wd * 1.5}"/>')
        elif isinstance(pr, Arrow):
            a = 0.016 * max(drawing.width, drawing.height)
            nx, ny = -pr.dy, pr.dx
            p1 = (pr.x + pr.dx * a * 1.6 + nx * a * 0.45, pr.y + pr.dy * a * 1.6 + ny * a * 0.45)
            p2 = (pr.x + pr.dx * a * 1.6 - nx * a * 0.45, pr.y + pr.dy * a * 1.6 - ny * a * 0.45)
            pts = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in ((pr.x, pr.y), p1, p2))
            out.append(f'<polygon points="{pts}" fill="#2563EB"/>')
        elif isinstance(pr, Text):
            anchor = {"s": "middle", "n": "middle", "w": "start", "e": "end"}[pr.anchor]
            base = {"s": "baseline", "n": "hanging", "w": "middle", "e": "middle"}[pr.anchor]
            out.append(f'<text x="{sx(pr.x):.1f}" y="{sy(pr.y):.1f}" font-size="14" font-family="Segoe UI, sans-serif" '
                       f'fill="#2563EB" text-anchor="{anchor}" dominant-baseline="{base}">{pr.text}</text>')
    out.append("</svg>")
    return "\n".join(out)


def render_tk(canvas, drawing: Drawing, palette, font, width: int, height: int, dpi_scale: float = 1.0) -> None:
    """Нарисовать чертёж на Canvas с учётом палитры темы; масштаб подбирается под размер холста."""
    canvas.delete("all")
    x0, y0, x1, y1 = drawing.bounds
    margin_px = 26 * dpi_scale        # место под подписи размеров: в пикселях, не в миллиметрах
    scale = max(0.01, min((width - 2 * margin_px) / drawing.width, (height - 2 * margin_px) / drawing.height))
    ox = (width - drawing.width * scale) / 2
    oy = (height - drawing.height * scale) / 2
    sx = lambda x: ox + (x - x0) * scale
    sy = lambda y: oy + (y1 - y) * scale
    style = {OUTLINE: (palette.text, 2.0 * dpi_scale, None), THIN: (palette.muted, 1.0 * dpi_scale, None),
             CENTER: (palette.muted, 1.0 * dpi_scale, (10, 3, 2, 3)), HIDDEN: (palette.muted, 1.0 * dpi_scale, (5, 4)),
             DIM: (palette.accent, 1.0 * dpi_scale, None)}
    arrow = 0.016 * max(drawing.width, drawing.height)
    for pr in drawing.prims:
        if isinstance(pr, Line):
            color, wd, dash = style[pr.kind]
            kw = {"dash": dash} if dash else {}
            canvas.create_line(sx(pr.x1), sy(pr.y1), sx(pr.x2), sy(pr.y2), fill=color, width=wd, **kw)
        elif isinstance(pr, Poly):
            color, wd, _ = style[pr.kind]
            coords = [c for x, y in pr.points for c in (sx(x), sy(y))]
            canvas.create_polygon(coords, fill=palette.surface if pr.hole else (pr.fill or ""), outline=color, width=wd)
        elif isinstance(pr, Circle):
            color, wd, _ = style[pr.kind]
            r = pr.r * scale
            canvas.create_oval(sx(pr.cx) - r, sy(pr.cy) - r, sx(pr.cx) + r, sy(pr.cy) + r, outline=color, width=wd)
        elif isinstance(pr, Arrow):
            nx, ny = -pr.dy, pr.dx
            a = arrow
            pts = [(pr.x, pr.y),
                   (pr.x + pr.dx * a * 1.6 + nx * a * 0.45, pr.y + pr.dy * a * 1.6 + ny * a * 0.45),
                   (pr.x + pr.dx * a * 1.6 - nx * a * 0.45, pr.y + pr.dy * a * 1.6 - ny * a * 0.45)]
            canvas.create_polygon([c for x, y in pts for c in (sx(x), sy(y))], fill=palette.accent, outline="")
        elif isinstance(pr, Text):
            canvas.create_text(sx(pr.x), sy(pr.y), text=pr.text, anchor=pr.anchor, fill=palette.accent, font=font)
