"""Формы C04: линейный подшипник SAMICK LM, фланцевый LMF и вал SF.

Контракт: mkga_components/shape_contract.md. Ось деталей OY, верх в плоскости XOZ (y = 0), тело ниже.

Упрощения (подробно в notes таблиц): подшипники это гладкие тела вращения без шариков, сепаратора, уплотнений и
канавок под стопорные кольца. У фланцевого подшипника фланец D1 толщиной H на торце входит в полную длину L;
крепёжные отверстия d1 сквозные, зенковка d2/h не моделируется. Вал это гладкий цилиндр без фасок.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile

HOLE_COUNT = 4      # по чертежу SAMICK LMF: четыре отверстия под 0/90/180/270


# --- линейный подшипник LM: трубка D x L с отверстием d --------------------------------------------------------
def _bushing_profile(dims: Mapping[str, float]) -> list[Point]:
    r_in, r_out, length = dims["d"] / 2.0, dims["D"] / 2.0, dims["L"]
    return [(r_in, 0.0), (r_out, 0.0), (r_out, -length), (r_in, -length)]


def _bushing_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "D", "L"), "линейный подшипник")
    _positive(dims, ("d", "D", "L"))
    if dims["D"] <= dims["d"]:
        raise ShapeError("наружный диаметр D должен быть больше диаметра отверстия d")


def _bushing_volume(dims: Mapping[str, float], length: float | None) -> float:
    return math.pi / 4.0 * (dims["D"] ** 2 - dims["d"] ** 2) * dims["L"]


def _bushing_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _bushing_profile(dims))


# --- фланцевый линейный подшипник LMF: корпус D x L, фланец D1 x H, четыре отверстия d1 на PCD ---------------
FLANGE_KEYS = ("d", "D", "L", "D1", "H", "PCD", "d1")


def _flange_profile(dims: Mapping[str, float]) -> list[Point]:
    r_in, r_out, r_fl, big_l, flange = (dims["d"] / 2.0, dims["D"] / 2.0, dims["D1"] / 2.0, dims["L"], dims["H"])
    return [(r_in, 0.0), (r_fl, 0.0), (r_fl, -flange), (r_out, -flange), (r_out, -big_l), (r_in, -big_l)]


def _flange_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, FLANGE_KEYS, "фланцевый линейный подшипник")
    _positive(dims, FLANGE_KEYS)
    if dims["D"] <= dims["d"]:
        raise ShapeError("диаметр корпуса D должен быть больше диаметра отверстия d")
    if dims["D1"] <= dims["D"]:
        raise ShapeError("диаметр фланца D1 должен быть больше диаметра корпуса D")
    if dims["H"] >= dims["L"]:
        raise ShapeError("толщина фланца H должна быть меньше полной длины L")
    if dims["PCD"] + dims["d1"] >= dims["D1"]:
        raise ShapeError("крепёжные отверстия выходят за фланец: нужно PCD + d1 < D1")
    if dims["PCD"] - dims["d1"] <= dims["D"]:
        raise ShapeError("крепёжные отверстия заходят на корпус: нужно PCD − d1 > D")


def _flange_holes_volume(dims: Mapping[str, float]) -> float:
    return HOLE_COUNT * math.pi / 4.0 * dims["d1"] ** 2 * dims["H"]


def _flange_volume(dims: Mapping[str, float], length: float | None) -> float:
    tube = math.pi / 4.0 * (dims["D"] ** 2 - dims["d"] ** 2) * dims["L"]
    ring = math.pi / 4.0 * (dims["D1"] ** 2 - dims["D"] ** 2) * dims["H"]
    return tube + ring - _flange_holes_volume(dims)


def _flange_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _flange_profile(dims))
    radius, r_hole = dims["PCD"] / 2.0, dims["d1"] / 2.0
    with part.sketch("XOZ") as holes:
        for angle in (0.0, 90.0, 180.0, 270.0):
            holes.circle(radius * math.cos(math.radians(angle)), radius * math.sin(math.radians(angle)), r_hole)
    part.cut_extrude(holes, direction="both")             # отверстия вне корпуса: режут только фланец


# --- вал линейный SF: гладкий цилиндр d свободной длины --------------------------------------------------------
def _shaft_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d",), "линейный вал")
    _positive(dims, ("d",))
    if length is None or length <= 0:
        raise ShapeError("длина вала должна быть больше нуля")


def _shaft_volume(dims: Mapping[str, float], length: float | None) -> float:
    return math.pi / 4.0 * dims["d"] ** 2 * float(length)


def _shaft_build(part, dims: Mapping[str, float], length: float | None) -> None:
    r, big_l = dims["d"] / 2.0, float(length)
    _revolve_profile(part, [(0.0, 0.0), (r, 0.0), (r, -big_l), (0.0, -big_l)])


# --- чертежи ---------------------------------------------------------------------------------------------------
def draw_linear_bushing(dims: Mapping[str, float], length: float | None = None):
    """Подшипник LM: вид сбоку (отверстие невидимой линией) и вид с торца."""
    d, big_d, big_l = dims["d"], dims["D"], dims["L"]
    gap = 0.18 * max(big_d, big_l)
    text = 0.03 * max(big_d, big_l) + 0.3
    prims: list = []
    prims += _rect(-big_d / 2.0, 0.0, big_d / 2.0, -big_l)
    prims += [Line(-d / 2.0, 0.0, -d / 2.0, -big_l, HIDDEN), Line(d / 2.0, 0.0, d / 2.0, -big_l, HIDDEN)]
    _center_v(prims, 0.0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -big_d / 2.0, big_d / 2.0, 0.0, gap, f"D {num(big_d)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, -big_l, -big_l - gap, f"d {num(d)}", text)
    dim_v(prims, -big_l, 0.0, big_d / 2.0, big_d / 2.0 + gap, f"L {num(big_l)}", text)
    side = (-big_d / 2.0 - gap * 0.6, -big_l - gap * 1.8, big_d / 2.0 + gap * 2.8, gap * 1.8)
    cx, cy = side[2] + gap + big_d / 2.0, -big_l / 2.0
    prims += [Circle(cx, cy, big_d / 2.0), Circle(cx, cy, d / 2.0)]
    _center_h(prims, cx - big_d / 2.0 - gap * 0.5, cx + big_d / 2.0 + gap * 0.5, cy)
    _center_v(prims, cx, cy - big_d / 2.0 - gap * 0.5, cy + big_d / 2.0 + gap * 0.5)
    end = (cx - big_d / 2.0 - gap * 0.6, cy - big_d / 2.0 - gap * 0.6,
           cx + big_d / 2.0 + gap * 0.6, cy + big_d / 2.0 + gap * 0.6)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


def draw_linear_bushing_flange(dims: Mapping[str, float], length: float | None = None):
    """Фланцевый подшипник: вид сбоку с фланцем и вид с торца с четырьмя отверстиями."""
    d, big_d, big_l = dims["d"], dims["D"], dims["L"]
    big_d1, flange, pcd, d1 = dims["D1"], dims["H"], dims["PCD"], dims["d1"]
    gap = 0.16 * max(big_d1, big_l)
    text = 0.03 * max(big_d1, big_l) + 0.3
    prims: list = []
    prims += _poly([(-big_d1 / 2.0, 0.0), (big_d1 / 2.0, 0.0), (big_d1 / 2.0, -flange), (big_d / 2.0, -flange),
                    (big_d / 2.0, -big_l), (-big_d / 2.0, -big_l), (-big_d / 2.0, -flange), (-big_d1 / 2.0, -flange)])
    prims += [Line(-d / 2.0, 0.0, -d / 2.0, -big_l, HIDDEN), Line(d / 2.0, 0.0, d / 2.0, -big_l, HIDDEN)]
    for x in (-pcd / 2.0, pcd / 2.0):
        prims.append(Line(x, 0.0, x, -flange, HIDDEN))
    _center_v(prims, 0.0, gap * 0.5, -big_l - gap * 0.5)
    dim_h(prims, -big_d1 / 2.0, big_d1 / 2.0, 0.0, gap, f"D1 {num(big_d1)}", text)
    dim_v(prims, -flange, 0.0, big_d1 / 2.0, big_d1 / 2.0 + gap, f"H {num(flange)}", text)
    dim_v(prims, -big_l, 0.0, -big_d1 / 2.0, -big_d1 / 2.0 - gap, f"L {num(big_l)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, -big_l, -big_l - gap, f"d {num(d)}", text)
    side = (-big_d1 / 2.0 - gap * 0.6, -big_l - gap * 1.8, big_d1 / 2.0 + gap * 2.8, gap * 1.8)
    cx, cy = side[2] + gap + big_d1 / 2.0, -big_l / 2.0
    prims += [Circle(cx, cy, big_d1 / 2.0), Circle(cx, cy, big_d / 2.0), Circle(cx, cy, d / 2.0),
              Circle(cx, cy, pcd / 2.0, THIN)]
    for angle in (0.0, 90.0, 180.0, 270.0):
        prims.append(Circle(cx + pcd / 2.0 * math.cos(math.radians(angle)),
                            cy + pcd / 2.0 * math.sin(math.radians(angle)), d1 / 2.0))
    _center_h(prims, cx - big_d1 / 2.0 - gap * 0.5, cx + big_d1 / 2.0 + gap * 0.5, cy)
    _center_v(prims, cx, cy - big_d1 / 2.0 - gap * 0.5, cy + big_d1 / 2.0 + gap * 0.5)
    dim_h(prims, cx - pcd / 2.0, cx + pcd / 2.0, cy + big_d1 / 2.0, cy + big_d1 / 2.0 + gap, f"PCD {num(pcd)}", text)
    end = (cx - big_d1 / 2.0 - gap * 0.6, cy - big_d1 / 2.0 - gap * 0.6,
           cx + big_d1 / 2.0 + gap * 0.6, cy + big_d1 / 2.0 + gap * 1.6)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


def draw_shaft_round(dims: Mapping[str, float], length: float | None = None):
    """Линейный вал: вид сбоку (длинный вал с линией обрыва, размер L настоящий) и вид с торца."""
    d = dims["d"]
    real_length = float(length or 1000.0)
    shown = min(real_length, 12.0 * d)
    r = d / 2.0
    gap = 0.9 * d
    text = 0.3 * d
    prims: list = list(_rect(0.0, -r, shown, r))
    if shown < real_length:                       # линия обрыва, как у ходового винта
        x = shown * 0.55
        prims += [Line(x - 0.3 * d, r, x, -0.2 * d, THIN), Line(x, -0.2 * d, x + 0.3 * d, -r, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, 0.0)
    dim_h(prims, 0.0, shown, -r, -r - gap, f"L {num(real_length)}", text)
    dim_v(prims, -r, r, shown, shown + gap, f"d {num(d)}", text)
    side = (-gap * 0.6, -r - gap * 1.8, shown + gap * 3.0, r + gap * 1.8)
    cx, cy = shown + gap * 1.8 + r, 0.0
    prims.append(Circle(cx, cy, r))
    _center_h(prims, cx - r - gap * 0.5, cx + r + gap * 0.5, cy)
    _center_v(prims, cx, cy - r - gap * 0.5, cy + r + gap * 0.5)
    end = (cx - r - gap * 0.6, cy - r - gap * 0.6, cx + r + gap * 0.6, cy + r + gap * 0.6)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "linear_bushing": Shape("linear_bushing", "Линейный подшипник (трубка с отверстием)",
                            ("d", "D", "L"), False, "", _bushing_check, _bushing_volume, _bushing_build),
    "linear_bushing_flange": Shape("linear_bushing_flange", "Фланцевый линейный подшипник (трубка с фланцем)",
                                   FLANGE_KEYS, False, "", _flange_check, _flange_volume, _flange_build),
    "shaft_round": Shape("shaft_round", "Вал линейный цилиндрический", ("d",), True, "",
                         _shaft_check, _shaft_volume, _shaft_build),
}

DRAWERS: dict = {
    "linear_bushing": draw_linear_bushing,
    "linear_bushing_flange": draw_linear_bushing_flange,
    "shaft_round": draw_shaft_round,
}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "linear_bushing": [("d", "диаметр вала (отверстие)", "d"), ("D", "наружный диаметр", "D"), ("L", "длина", "L")],
    "linear_bushing_flange": [("d", "диаметр вала (отверстие)", "d"), ("D", "диаметр корпуса", "D"),
                              ("L", "полная длина", "L"), ("D1", "диаметр фланца", "D1"),
                              ("H", "толщина фланца", "H"), ("PCD", "диаметр центров отверстий", "PCD"),
                              ("d1", "диаметр отверстий", "d1")],
    "shaft_round": [("d", "диаметр вала", "d"), ("L", "длина", "")],
}

# drawing импортируется после словарей: shapes и drawing подгружают модули форм друг из друга, и такой порядок
# не оставляет этот модуль без DRAWERS/LEGENDS в момент, когда drawing обходит EXTRA_MODULES.
from .drawing import Circle, HIDDEN, Line, THIN, _center_h, _center_v, _finish, _poly, _rect, dim_h, dim_v, num  # noqa: E402
