"""Формы C04: гайка шарико-винтовой передачи (ШВП) и опора ШВП BK/BF.

Контракт: mkga_components/shape_contract.md. Ось деталей OY, верх в плоскости XOZ (y = 0), тело ниже.

Упрощения (подробно в notes таблиц):
- гайка ШВП это тело вращения: цилиндр D длиной L со сквозным отверстием d и фланцем D1 толщиной T на торце.
  Отверстие принято по номинальному диаметру винта (условно, в таблицах дан диаметр по дну резьбы dk). Винтовая
  канавка не моделируется. Крепёжные отверстия фланца не строятся, потому что в черновиках нет числа отверстий.
  У исполнения DIN 69051 две лыски на фланце шириной B срезаются прямоугольниками на XOZ.
- опора BK/BF это ступенчатый брусок: основание B x L высотой H - H1 и верхняя часть B1 x L высотой H1, сквозное
  отверстие под подшипник d на высоте h и два крепёжных отверстия s в основании на расстоянии b. Зенковки и
  отверстия крышки не моделируются.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile

BALLSCREW_KEYS = ("d", "D", "D1", "T", "L")
SUPPORT_KEYS = ("B", "H", "L", "B1", "H1", "d", "h", "b", "s")


# --- гайка ШВП: цилиндр D x L, фланец D1 x T, сквозное отверстие d ------------------------------------------
def _ballscrew_profile(dims: Mapping[str, float]) -> list[Point]:
    r_in, r_body, r_flange = dims["d"] / 2.0, dims["D"] / 2.0, dims["D1"] / 2.0
    return [(r_in, 0.0), (r_flange, 0.0), (r_flange, -dims["T"]), (r_body, -dims["T"]),
            (r_body, -dims["L"]), (r_in, -dims["L"])]


def _segment_area(radius: float, distance: float) -> float:
    """Площадь сегмента круга, отсечённого прямой x = distance (distance >= 0)."""
    if distance >= radius:
        return 0.0
    return radius * radius * math.acos(distance / radius) - distance * math.sqrt(radius * radius - distance * distance)


def _flats(dims: Mapping[str, float]) -> bool:
    """Есть ли лыски: ключ B дан и ширина меньше диаметра фланца."""
    return "B" in dims and dims["B"] < dims["D1"]


def _ballscrew_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, BALLSCREW_KEYS, "гайка ШВП")
    _positive(dims, BALLSCREW_KEYS)
    if dims["D"] <= dims["d"]:
        raise ShapeError("наружный диаметр D должен быть больше отверстия d")
    if dims["D1"] <= dims["D"]:
        raise ShapeError("диаметр фланца D1 должен быть больше диаметра корпуса D")
    if dims["T"] >= dims["L"]:
        raise ShapeError("толщина фланца T должна быть меньше полной длины L")
    if "B" in dims:
        _positive(dims, ("B",))
        if dims["B"] < dims["D"]:
            raise ShapeError("ширина лысок B не может быть меньше диаметра корпуса D")


def _ballscrew_volume(dims: Mapping[str, float], length: float | None) -> float:
    r_in, r_body, r_flange = dims["d"] / 2.0, dims["D"] / 2.0, dims["D1"] / 2.0
    body = math.pi * (r_body * r_body - r_in * r_in) * (dims["L"] - dims["T"])
    flange = math.pi * r_flange * r_flange
    if _flats(dims):
        flange -= 2.0 * _segment_area(r_flange, dims["B"] / 2.0)
    return body + (flange - math.pi * r_in * r_in) * dims["T"]


def _ballscrew_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _ballscrew_profile(dims))
    if _flats(dims):
        r_flange, half = dims["D1"] / 2.0, dims["B"] / 2.0
        with part.sketch("XOZ") as flats:                 # на XOZ x это +X, y это −Z
            flats.polyline([(half, -r_flange), (r_flange, -r_flange), (r_flange, r_flange), (half, r_flange)])
            flats.polyline([(-r_flange, -r_flange), (-half, -r_flange), (-half, r_flange), (-r_flange, r_flange)])
        part.cut_extrude(flats, dims["T"], direction="reverse")     # вниз на толщину фланца


# --- опора ШВП BK/BF: ступенчатый брусок с отверстием под подшипник и двумя крепёжными отверстиями ------------
def _support_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, SUPPORT_KEYS, "опора ШВП")
    _positive(dims, SUPPORT_KEYS)
    if dims["B1"] > dims["B"]:
        raise ShapeError("ширина верхней части B1 не может быть больше ширины основания B")
    if dims["H1"] >= dims["H"]:
        raise ShapeError("высота верхней части H1 должна быть меньше полной высоты H")
    if dims["d"] >= dims["B1"]:
        raise ShapeError("отверстие под подшипник d должно быть меньше ширины верхней части B1")
    if dims["h"] - dims["d"] / 2.0 < dims["H"] - dims["H1"]:
        raise ShapeError("отверстие под подшипник заходит в основание: нужно h - d/2 >= H - H1")
    if dims["h"] + dims["d"] / 2.0 >= dims["H"]:
        raise ShapeError("отверстие под подшипник выходит за верх корпуса: нужно h + d/2 < H")
    if dims["b"] <= dims["s"]:
        raise ShapeError("крепёжные отверстия пересекаются: нужно b > s")
    if dims["s"] >= dims["L"]:
        raise ShapeError("крепёжное отверстие длиннее корпуса: нужно s < L")
    if dims["b"] + dims["s"] >= dims["B"]:
        raise ShapeError("крепёжные отверстия выходят за ширину основания: нужно b + s < B")


def _support_volume(dims: Mapping[str, float], length: float | None) -> float:
    base = dims["B"] * (dims["H"] - dims["H1"]) * dims["L"]
    upper = dims["B1"] * dims["H1"] * dims["L"]
    bore = math.pi * (dims["d"] / 2.0) ** 2 * dims["L"]
    mounts = 2.0 * math.pi * (dims["s"] / 2.0) ** 2 * (dims["H"] - dims["H1"])
    return base + upper - bore - mounts


def _support_build(part, dims: Mapping[str, float], length: float | None) -> None:
    b, h, big_l, b1, h1, d, axis_h, pitch_b, s = (dims[k] for k in SUPPORT_KEYS)
    base_h = h - h1
    with part.sketch("XOZ") as sk:                        # x это +X, y это −Z; низ корпуса z = 0
        sk.polyline([(-b / 2.0, 0.0), (b / 2.0, 0.0), (b / 2.0, -base_h), (b1 / 2.0, -base_h),
                     (b1 / 2.0, -h), (-b1 / 2.0, -h), (-b1 / 2.0, -base_h), (-b / 2.0, -base_h)])
    part.extrude(sk, big_l, direction="reverse")                       # от y = 0 вниз на L
    with part.sketch("XOZ") as bore:
        bore.circle(0.0, -axis_h, d / 2.0)
    part.cut_extrude(bore, direction="both")                            # отверстие под подшипник вдоль OY
    with part.sketch("XOY") as mounts:                                  # отверстия в основании идут вдоль Z
        for x in (-pitch_b / 2.0, pitch_b / 2.0):
            mounts.circle(x, -big_l / 2.0, s / 2.0)
    part.cut_extrude(mounts, base_h, direction="normal")


# --- чертежи -------------------------------------------------------------------------------------------------
def draw_ballscrew_nut(dims: Mapping[str, float], length: float | None = None):
    """Гайка ШВП: разрез по оси (слева) и вид с торца со стороны фланца (справа)."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d, big_d, big_d1, thick, big_l = dims["d"], dims["D"], dims["D1"], dims["T"], dims["L"]
    gap = 0.18 * max(big_d1, big_l)
    text = 0.03 * max(big_d1, big_l) + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * d / 2, 0), (sign * big_d1 / 2, 0), (sign * big_d1 / 2, -thick),
                        (sign * big_d / 2, -thick), (sign * big_d / 2, -big_l), (sign * d / 2, -big_l)])
    prims += [Line(-d / 2, 0, d / 2, 0, THIN), Line(-d / 2, -big_l, d / 2, -big_l, THIN)]
    _center_v(prims, 0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -big_d1 / 2, big_d1 / 2, 0, gap, f"D1 {num(big_d1)}", text)
    dim_h(prims, -big_d / 2, big_d / 2, -thick, -thick - gap, f"D {num(big_d)}", text)
    dim_h(prims, -d / 2, d / 2, -big_l, -big_l - gap, f"d {num(d)}", text)
    dim_v(prims, -thick, 0, big_d1 / 2, big_d1 / 2 + gap, f"T {num(thick)}", text)
    dim_v(prims, -big_l, 0, -big_d1 / 2, -big_d1 / 2 - gap, f"L {num(big_l)}", text)

    side = (-big_d1 / 2 - gap * 1.8, -big_l - gap * 2.4, big_d1 / 2 + gap * 2.0, gap * 1.8)
    cx, cy = side[2] + gap + big_d1 / 2, -big_l / 2
    prims += [Circle(cx, cy, big_d1 / 2), Circle(cx, cy, big_d / 2, THIN), Circle(cx, cy, d / 2)]
    if "B" in dims and dims["B"] < big_d1:
        half = dims["B"] / 2
        dy = math.sqrt((big_d1 / 2) ** 2 - half ** 2)
        prims += [Line(cx - half, cy - dy, cx - half, cy + dy), Line(cx + half, cy - dy, cx + half, cy + dy)]
        dim_h(prims, cx - half, cx + half, cy + big_d1 / 2, cy + big_d1 / 2 + gap, f"B {num(dims['B'])}", text)
    _center_h(prims, cx - big_d1 / 2 - gap * 0.5, cx + big_d1 / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - big_d1 / 2 - gap * 0.5, cy + big_d1 / 2 + gap * 0.5)
    end = (cx - big_d1 / 2 - gap * 0.6, cy - big_d1 / 2 - gap * 0.6,
           cx + big_d1 / 2 + gap * 0.6, cy + big_d1 / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид со стороны фланца", "справа")))


def draw_screw_support(dims: Mapping[str, float], length: float | None = None):
    """Опора ШВП: вид со стороны вала (слева) и вид сбоку по длине L (справа)."""
    from .drawing import Circle, HIDDEN, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    b, h, big_l, b1, h1, d, axis_h, pitch_b, s = (dims[k] for k in SUPPORT_KEYS)
    base_h = h - h1
    gap = 0.14 * max(b, h, big_l)
    text = 0.025 * max(b, h, big_l) + 0.3
    prims: list = []
    prims += _poly([(-b / 2.0, 0.0), (b / 2.0, 0.0), (b / 2.0, base_h), (b1 / 2.0, base_h),
                    (b1 / 2.0, h), (-b1 / 2.0, h), (-b1 / 2.0, base_h), (-b / 2.0, base_h)])
    prims.append(Circle(0.0, axis_h, d / 2.0))
    for x in (-pitch_b / 2.0, pitch_b / 2.0):                           # крепёжные отверстия в основании
        prims += [Line(x - s / 2.0, 0.0, x - s / 2.0, base_h, HIDDEN),
                  Line(x + s / 2.0, 0.0, x + s / 2.0, base_h, HIDDEN)]
        _center_v(prims, x, -gap * 0.3, base_h + gap * 0.3)
    _center_v(prims, 0.0, -gap * 0.5, h + gap * 0.5)
    _center_h(prims, -b / 2.0 - gap * 0.5, b / 2.0 + gap * 0.5, axis_h)
    dim_h(prims, -b / 2.0, b / 2.0, 0.0, -gap, f"B {num(b)}", text)
    dim_h(prims, -b1 / 2.0, b1 / 2.0, h, h + gap, f"B1 {num(b1)}", text)
    dim_v(prims, 0.0, h, b / 2.0, b / 2.0 + gap * 1.2, f"H {num(h)}", text)
    dim_v(prims, base_h, h, b / 2.0, b / 2.0 + gap * 2.6, f"H1 {num(h1)}", text)
    dim_v(prims, 0.0, axis_h, -b / 2.0, -b / 2.0 - gap * 1.2, f"h {num(axis_h)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, axis_h, axis_h + gap * 0.8, f"d {num(d)}", text)
    dim_h(prims, -pitch_b / 2.0, pitch_b / 2.0, 0.0, -gap * 2.2, f"b {num(pitch_b)}", text)
    dim_h(prims, pitch_b / 2.0 - s / 2.0, pitch_b / 2.0 + s / 2.0, 0.0, -gap * 3.4, f"s {num(s)}", text)

    x0 = b / 2.0 + gap * 3.8                                            # вид сбоку: длина вдоль оси
    prims += _poly([(x0, 0.0), (x0 + big_l, 0.0), (x0 + big_l, h), (x0, h)])
    prims += [Line(x0, axis_h - d / 2.0, x0 + big_l, axis_h - d / 2.0, HIDDEN),
              Line(x0, axis_h + d / 2.0, x0 + big_l, axis_h + d / 2.0, HIDDEN)]
    _center_h(prims, x0 - gap * 0.5, x0 + big_l + gap * 0.5, axis_h)
    dim_h(prims, x0, x0 + big_l, 0.0, -gap, f"L {num(big_l)}", text)
    front = (-b / 2.0 - gap * 1.8, -gap * 4.5, b / 2.0 + gap * 3.4, h + gap * 1.6)
    side = (x0 - gap * 0.5, -gap * 4.5, x0 + big_l + gap * 1.4, h + gap * 1.6)
    return _finish(prims, [front, side], (("Вид со стороны вала", "слева"), ("Вид сбоку (длина L)", "справа")))


SHAPES: dict[str, Shape] = {
    "ballscrew_nut": Shape("ballscrew_nut", "Гайка шарико-винтовой передачи фланцевая",
                           BALLSCREW_KEYS, False, "", _ballscrew_check, _ballscrew_volume, _ballscrew_build),
    "screw_support_bk": Shape("screw_support_bk", "Опора шарико-винтовой передачи BK/BF (блок с отверстием)",
                              SUPPORT_KEYS, False, "", _support_check, _support_volume, _support_build),
}

DRAWERS: dict = {"ballscrew_nut": draw_ballscrew_nut, "screw_support_bk": draw_screw_support}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "ballscrew_nut": [("d", "диаметр винта (отверстие)", "d"), ("D", "наружный диаметр гайки", "D"),
                      ("D1", "диаметр фланца", "D1"), ("T", "толщина фланца", "T"),
                      ("L", "полная длина гайки", "L"), ("B", "размер по лыскам", "B")],
    "screw_support_bk": [("B", "ширина основания", "B"), ("H", "полная высота", "H"),
                         ("L", "длина корпуса", "L"), ("B1", "ширина верхней части", "B1"),
                         ("H1", "высота верхней части", "H1"), ("d", "диаметр подшипника", "d"),
                         ("h", "высота оси над основанием", "h"), ("b", "расстояние между отверстиями", "b"),
                         ("s", "диаметр крепёжных отверстий", "s")],
}
