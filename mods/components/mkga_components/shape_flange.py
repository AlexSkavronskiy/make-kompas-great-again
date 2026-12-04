"""Формы C04: болт DIN 6921 и гайка DIN 6923 с шестигранной головкой и фланцем.

Фланец это цилиндр dc толщиной c у опорного торца (снизу головки болта, снизу гайки), шестигранник s над ним.
Полная высота головки болта k и гайки m включает фланец. Фаски на шестиграннике нет, край фланца гладкий цилиндр
(упрощения, поэтому объём сверяется с допуском 1e-6). Резьба только условным изображением.
"""

from __future__ import annotations

import math

from .shapes import (Point, Shape, ShapeError, _need, _positive, _revolve_profile, hex_bolt_thread_length,
                     hexagon_area, internal_minor_diameter, revolved_volume)


# --- болт с шестигранной головкой и фланцем (DIN 6921, EN 1665) ----------------------------------------------
def _flange_bolt_profile(dims, length: float) -> list[Point]:
    """Профиль фланца и стержня ниже шестигранника (y от -(k-c) вниз)."""
    d, p, k, dc, c = dims["d"], dims["P"], dims["k"], dims["dc"], dims["c"]
    base = -(k - c)
    return [(0.0, base), (dc / 2.0, base), (dc / 2.0, -k), (d / 2.0, -k),
            (d / 2.0, -(k + length - p)), (d / 2.0 - p, -(k + length)), (0.0, -(k + length))]


def _flange_bolt_check(dims, length):
    _need(dims, ("d", "P", "s", "k", "dc", "c"), "болт с фланцем")
    _positive(dims, ("d", "P", "s", "k", "dc", "c"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина болта должна быть больше шага резьбы")
    if dims["P"] >= dims["d"] / 2.0:
        raise ShapeError("шаг резьбы должен быть меньше радиуса стержня")
    if dims["c"] >= dims["k"]:
        raise ShapeError("толщина фланца c должна быть меньше высоты головки k")
    if dims["dc"] <= dims["s"] / math.cos(math.radians(30)):
        raise ShapeError("диаметр фланца dc должен быть больше описанной окружности шестигранника")


def _flange_bolt_volume(dims, length):
    head = hexagon_area(dims["s"]) * (dims["k"] - dims["c"])
    return head + revolved_volume(_flange_bolt_profile(dims, length))


def _flange_bolt_build(part, dims, length):
    s, d, p, k, c = dims["s"], dims["d"], dims["P"], dims["k"], dims["c"]
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, k - c, direction="reverse")                 # шестигранник под головкой с y = 0 вниз
    _revolve_profile(part, _flange_bolt_profile(dims, length))   # фланец и стержень, тело ниже -k
    b = hex_bolt_thread_length(dims, length)
    tip = (d / 2.0, -(k + length - p), 0.0)
    part.thread(d / 2.0, b, start_near=tip)


# --- гайка шестигранная с фланцем (DIN 6923, EN 1661) ---------------------------------------------------------
def _flange_nut_profile(dims) -> list[Point]:
    """Диск фланца ниже шестигранника (y от -(m-c) до -m)."""
    m, dc, c = dims["m"], dims["dc"], dims["c"]
    base = -(m - c)
    return [(0.0, base), (dc / 2.0, base), (dc / 2.0, -m), (0.0, -m)]


def _flange_nut_check(dims, length):
    _need(dims, ("d", "P", "s", "m", "dc", "c"), "гайка с фланцем")
    _positive(dims, ("d", "P", "s", "m", "dc", "c"))
    if dims["c"] >= dims["m"]:
        raise ShapeError("толщина фланца c должна быть меньше высоты гайки m")
    if dims["dc"] <= dims["s"] / math.cos(math.radians(30)):
        raise ShapeError("диаметр фланца dc должен быть больше описанной окружности шестигранника")
    bore = internal_minor_diameter(dims["d"], dims["P"])
    if bore <= 0 or bore >= dims["s"]:
        raise ShapeError("отверстие под резьбу не помещается в шестигранник")


def _flange_nut_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    head = hexagon_area(dims["s"]) * (dims["m"] - dims["c"])
    flange = math.pi * (dims["dc"] / 2.0) ** 2 * dims["c"]
    return head + flange - math.pi * (bore / 2.0) ** 2 * dims["m"]


def _flange_nut_build(part, dims, length):
    s, m, c = dims["s"], dims["m"], dims["c"]
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, m - c, direction="reverse")                 # шестигранник под гайкой с y = 0 вниз
    _revolve_profile(part, _flange_nut_profile(dims))            # фланец, тело ниже -(m-c)
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")                     # сквозное отверстие
    part.thread(bore / 2.0)


# --- чертежи -------------------------------------------------------------------------------------------------
def _hex_lines(cx: float, cy: float, across_flats: float, kind: str | None = None) -> list:
    from .drawing import OUTLINE, Line
    kind = OUTLINE if kind is None else kind
    r = across_flats / math.sqrt(3.0)
    pts = [(cx + r * math.cos(math.radians(60 * i)), cy + r * math.sin(math.radians(60 * i))) for i in range(6)]
    return [Line(*pts[i], *pts[(i + 1) % 6], kind) for i in range(6)]


def draw_hex_flange_bolt(dims, length=None):
    """Вид сбоку (шестигранник, фланец, стержень) и вид на головку."""
    from .drawing import HIDDEN, Circle, Line, OUTLINE, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num
    d, p, s, k, dc, c = (dims[x] for x in ("d", "P", "s", "k", "dc", "c"))
    length = float(length)
    b = hex_bolt_thread_length(dims, length)
    corner = s / math.sqrt(3.0)
    base = -(k - c)
    tip = -k - length
    y_end = tip + (length if b is None else b)
    gap = 0.07 * max(dc, length)
    text = 0.012 * max(dc, length) + 0.5
    prims: list = []
    prims += _poly([(-s / 2, 0.0), (s / 2, 0.0), (s / 2, base), (dc / 2, base), (dc / 2, -k), (d / 2, -k),
                    (d / 2, tip + p), (d / 2 - p, tip), (-d / 2 + p, tip), (-d / 2, tip + p),
                    (-d / 2, -k), (-dc / 2, -k), (-dc / 2, base), (-s / 2, base)])
    minor = d - 1.082532 * p
    y_top = min(y_end, -k)
    prims += [Line(-minor / 2, tip, -minor / 2, y_top, THIN), Line(minor / 2, tip, minor / 2, y_top, THIN)]
    if b is not None:
        prims.append(Line(-d / 2, y_end, d / 2, y_end, OUTLINE))
    _center_v(prims, 0, gap * 0.6, tip - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, 0.0, gap, f"s {num(s)}", text)
    dim_v(prims, -k, 0.0, dc / 2, dc / 2 + gap * 2.3, f"k {num(k)}", text)
    dim_v(prims, -k, base, dc / 2, dc / 2 + gap * 0.9, f"c {num(c)}", text)
    dim_h(prims, -dc / 2, dc / 2, -k, -k - gap * 1.6, f"dc {num(dc)}", text)
    dim_v(prims, tip, -k, -dc / 2, -dc / 2 - gap, f"l {num(length)}", text)
    if b is not None:
        dim_v(prims, tip, y_end, d / 2, d / 2 + gap * 1.8, f"b {num(b)}", text)
    dim_h(prims, -d / 2, d / 2, tip, tip - gap, f"d {num(d)}", text)
    side = (-dc / 2 - gap * 2.6, tip - gap * 2.0, dc / 2 + gap * 3.6, gap * 1.8)
    cx = side[2] + gap * 1.2 + dc / 2 + gap
    cy = -k / 2.0
    prims += [Circle(cx, cy, dc / 2)] + _hex_lines(cx, cy, s) + [Circle(cx, cy, d / 2, HIDDEN)]
    _center_h(prims, cx - dc / 2 - gap * 0.6, cx + dc / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - dc / 2 - gap * 0.6, cy + dc / 2 + gap * 0.6)
    dim_v(prims, cy - s / 2, cy + s / 2, cx + corner, cx + dc / 2 + gap, f"s {num(s)}", text)
    top = (cx - dc / 2 - gap, cy - dc / 2 - gap, cx + dc / 2 + gap * 3.6, cy + dc / 2 + gap)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид на головку (под ключ)", "справа")))


def draw_nut_hex_flange(dims, length=None):
    """Вид сбоку (шестигранник с фланцем, отверстие) и вид сверху."""
    from .drawing import HIDDEN, Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num
    d, p, s, m, dc, c = (dims[x] for x in ("d", "P", "s", "m", "dc", "c"))
    bore = internal_minor_diameter(d, p)
    corner = s / math.sqrt(3.0)
    base = -(m - c)
    gap = 0.2 * s
    text = 0.035 * s + 0.3
    prims: list = []
    prims += _poly([(-s / 2, 0.0), (s / 2, 0.0), (s / 2, base), (dc / 2, base), (dc / 2, -m),
                    (-dc / 2, -m), (-dc / 2, base), (-s / 2, base)])
    prims += [Line(-bore / 2, 0.0, -bore / 2, -m, HIDDEN), Line(bore / 2, 0.0, bore / 2, -m, HIDDEN),
              Line(-d / 2, 0.0, -d / 2, -m, HIDDEN), Line(d / 2, 0.0, d / 2, -m, HIDDEN)]
    _center_v(prims, 0, gap * 0.6, -m - gap * 0.6)
    dim_h(prims, -s / 2, s / 2, 0.0, gap, f"s {num(s)}", text)
    dim_v(prims, -m, 0.0, dc / 2, dc / 2 + gap * 2.3, f"m {num(m)}", text)
    dim_v(prims, -m, base, dc / 2, dc / 2 + gap * 0.9, f"c {num(c)}", text)
    dim_h(prims, -dc / 2, dc / 2, -m, -m - gap, f"dc {num(dc)}", text)
    dim_h(prims, -d / 2, d / 2, -m, -m - gap * 1.8, f"d {num(d)}", text)
    side = (-dc / 2 - gap * 1.6, -m - gap * 2.6, dc / 2 + gap * 3.6, gap * 1.8)
    cx = side[2] + gap + dc / 2
    cy = -m / 2.0
    prims += [Circle(cx, cy, dc / 2)] + _hex_lines(cx, cy, s) + [Circle(cx, cy, bore / 2), Circle(cx, cy, d / 2, THIN)]
    _center_h(prims, cx - dc / 2 - gap * 0.6, cx + dc / 2 + gap * 0.6, cy)
    _center_v(prims, cx, cy - dc / 2 - gap * 0.6, cy + dc / 2 + gap * 0.6)
    dim_v(prims, cy - s / 2, cy + s / 2, cx + corner, cx + dc / 2 + gap, f"s {num(s)}", text)
    top = (cx - dc / 2 - gap, cy - dc / 2 - gap, cx + dc / 2 + gap * 3.6, cy + dc / 2 + gap)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


SHAPES: dict = {
    "hex_flange_bolt": Shape("hex_flange_bolt", "Болт с шестигранной головкой и фланцем",
                             ("d", "P", "s", "k", "dc", "c"), True, "external",
                             _flange_bolt_check, _flange_bolt_volume, _flange_bolt_build),
    "nut_hex_flange": Shape("nut_hex_flange", "Гайка шестигранная с фланцем",
                            ("d", "P", "s", "m", "dc", "c"), False, "internal",
                            _flange_nut_check, _flange_nut_volume, _flange_nut_build),
}
DRAWERS: dict = {"hex_flange_bolt": draw_hex_flange_bolt, "nut_hex_flange": draw_nut_hex_flange}
LEGENDS: dict = {
    "hex_flange_bolt": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"),
                        ("s", "размер под ключ", "s"), ("k", "высота головки с фланцем", "k"),
                        ("dc", "диаметр фланца", "dc"), ("c", "толщина фланца", "c"),
                        ("b", "длина резьбы от конца", "b"), ("l", "длина под головкой", "")],
    "nut_hex_flange": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"),
                       ("s", "размер под ключ", "s"), ("m", "высота гайки с фланцем", "m"),
                       ("dc", "диаметр фланца", "dc"), ("c", "толщина фланца", "c")],
}
