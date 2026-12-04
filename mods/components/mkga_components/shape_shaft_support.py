"""Формы C04: опоры вала SK (Т-образная) и SHF (фланцевая). Контракт: mkga_components/shape_contract.md.

Ось вала OY, тело ниже плоскости XOZ (y < 0). У SK основание W x G и корпус P x (F - G) это призмы в XOZ,
отверстие вала D на высоте h и два крепёжных отверстия S (вертикально через основание). У SHF фланец W x F
толщиной T и ступица-цилиндр G длиной L; крепёжные отверстия S идут вдоль OY через фланец. Прорезь зажима и
зажимной винт не моделируются, скругления и фаски тоже.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive

SK_KEYS = ("D", "h", "W", "L", "F", "G", "P", "B", "S")
SHF_KEYS = ("D", "W", "L", "T", "F", "G", "B", "S")


# --- опора вала SK: основание с двумя отверстиями и корпус с отверстием вала --------------------------------
def _sk_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, SK_KEYS, "опора вала SK")
    _positive(dims, SK_KEYS)
    if dims["D"] >= dims["P"]:
        raise ShapeError("диаметр отверстия вала D должен быть меньше ширины корпуса P")
    if dims["F"] <= dims["G"]:
        raise ShapeError("полная высота F должна быть больше высоты подошвы G")
    if dims["h"] + dims["D"] / 2.0 >= dims["F"]:
        raise ShapeError("отверстие вала выходит за верх корпуса: нужно h + D/2 < F")
    if dims["h"] - dims["D"] / 2.0 < dims["G"]:
        raise ShapeError("отверстие вала заходит в основание: нужно h - D/2 >= G")
    if dims["B"] + dims["S"] >= dims["W"]:
        raise ShapeError("крепёжные отверстия выходят за ширину основания: нужно B + S < W")
    if dims["B"] - dims["S"] < dims["P"]:
        raise ShapeError("крепёжные отверстия заходят под корпус: нужно B/2 - S/2 >= P/2")


def _sk_volume(dims: Mapping[str, float], length: float | None) -> float:
    base = dims["W"] * dims["G"] * dims["L"]
    body = dims["P"] * (dims["F"] - dims["G"]) * dims["L"]
    shaft = math.pi * (dims["D"] / 2.0) ** 2 * dims["L"]
    mounts = 2.0 * math.pi * (dims["S"] / 2.0) ** 2 * dims["G"]
    return base + body - shaft - mounts


def _sk_build(part, dims: Mapping[str, float], length: float | None) -> None:
    w, g, p, big_f, big_l, d, h, s, b = (dims[k] for k in ("W", "G", "P", "F", "L", "D", "h", "S", "B"))
    # Эскиз XOZ: y эскиза это -Z, поэтому основание Z 0..G и корпус G..F идут вниз по y.
    with part.sketch("XOZ") as sk:
        sk.polyline([(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, -g), (p / 2.0, -g),
                     (p / 2.0, -big_f), (-p / 2.0, -big_f), (-p / 2.0, -g), (-w / 2.0, -g)])
    part.extrude(sk, big_l, direction="reverse")                       # от y = 0 вниз на L
    with part.sketch("XOZ") as hole:
        hole.circle(0.0, -h, d / 2.0)
    part.cut_extrude(hole, direction="both")                            # отверстие вала сквозное вдоль OY
    with part.sketch("XOY") as mounts:
        for x in (-b / 2.0, b / 2.0):
            mounts.circle(x, -big_l / 2.0, s / 2.0)
    part.cut_extrude(mounts, direction="both")                          # два крепёжных отверстия через основание


# --- опора вала SHF: фланец с двумя отверстиями и ступица с отверстием вала ---------------------------------
def _shf_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, SHF_KEYS, "опора вала SHF")
    _positive(dims, SHF_KEYS)
    if dims["D"] >= dims["G"]:
        raise ShapeError("диаметр отверстия вала D должен быть меньше диаметра ступицы G")
    if dims["G"] > min(dims["F"], dims["W"]):
        raise ShapeError("фланец W x F должен вмещать ступицу диаметром G")
    if dims["T"] >= dims["L"]:
        raise ShapeError("толщина фланца T должна быть меньше длины ступицы L")
    if dims["B"] + dims["S"] >= dims["W"]:
        raise ShapeError("крепёжные отверстия выходят за ширину фланца: нужно B + S < W")
    if dims["B"] - dims["S"] < dims["G"]:
        raise ShapeError("крепёжные отверстия заходят в ступицу: нужно B/2 - S/2 >= G/2")
    if dims["S"] >= dims["F"]:
        raise ShapeError("крепёжные отверстия выходят за высоту фланца")


def _shf_volume(dims: Mapping[str, float], length: float | None) -> float:
    flange = dims["W"] * dims["F"] * dims["T"]
    hub = math.pi * (dims["G"] / 2.0) ** 2 * (dims["L"] - dims["T"])
    hole = math.pi * (dims["D"] / 2.0) ** 2 * dims["L"]
    mounts = 2.0 * math.pi * (dims["S"] / 2.0) ** 2 * dims["T"]
    return flange + hub - hole - mounts


def _shf_build(part, dims: Mapping[str, float], length: float | None) -> None:
    w, big_f, t, g, big_l, d, b, s = (dims[k] for k in ("W", "F", "T", "G", "L", "D", "B", "S"))
    with part.sketch("XOZ") as flange:
        flange.rect(-w / 2.0, -big_f / 2.0, w, big_f)                  # фланец по центру оси вала
    part.extrude(flange, t, direction="reverse")                        # толщина T от y = 0 вниз
    with part.sketch("XOZ") as hub:
        hub.circle(0.0, 0.0, g / 2.0)
    part.extrude(hub, big_l, direction="reverse")                       # ступица длиной L от y = 0 вниз
    with part.sketch("XOZ") as hole:
        hole.circle(0.0, 0.0, d / 2.0)
    part.cut_extrude(hole, direction="both")                            # отверстие вала сквозное вдоль OY
    with part.sketch("XOZ") as mounts:
        for x in (-b / 2.0, b / 2.0):
            mounts.circle(x, 0.0, s / 2.0)
    part.cut_extrude(mounts, direction="both")                          # два отверстия через фланец вдоль OY


# --- чертежи -------------------------------------------------------------------------------------------------
def draw_shaft_support_sk(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Вид со стороны вала (основание, корпус, отверстия) и вид сбоку (длина L)."""
    d, h, w, big_l, big_f, g, p, b, s = (dims[k] for k in SK_KEYS)
    gap = 0.07 * max(w, big_f)
    text = 0.015 * max(w, big_f) + 0.5
    prims: list = []
    prims += _poly([(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, g), (p / 2.0, g),
                    (p / 2.0, big_f), (-p / 2.0, big_f), (-p / 2.0, g), (-w / 2.0, g)])
    prims.append(Circle(0.0, h, d / 2.0))
    for x in (-b / 2.0, b / 2.0):                                      # крепёжные отверстия видны сбоку
        prims += [Line(x - s / 2.0, 0.0, x - s / 2.0, g, HIDDEN),
                  Line(x + s / 2.0, 0.0, x + s / 2.0, g, HIDDEN)]
    _center_v(prims, 0.0, -gap * 0.5, big_f + gap * 0.5)
    _center_h(prims, -w / 2.0 - gap * 0.5, w / 2.0 + gap * 0.5, h)
    for x in (-b / 2.0, b / 2.0):
        _center_v(prims, x, -gap * 0.3, g + gap * 0.3)
    dim_h(prims, -w / 2.0, w / 2.0, 0.0, -gap, f"W {num(w)}", text)
    dim_h(prims, -p / 2.0, p / 2.0, big_f, big_f + gap, f"P {num(p)}", text)
    dim_v(prims, 0.0, big_f, w / 2.0, w / 2.0 + gap * 1.2, f"F {num(big_f)}", text)
    dim_v(prims, 0.0, g, w / 2.0, w / 2.0 + gap * 2.6, f"G {num(g)}", text)
    dim_v(prims, 0.0, h, -w / 2.0, -w / 2.0 - gap * 1.2, f"h {num(h)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, h, h + gap * 0.8, f"D {num(d)}", text)
    dim_h(prims, -b / 2.0, b / 2.0, 0.0, -gap * 2.2, f"B {num(b)}", text)
    dim_h(prims, b / 2.0 - s / 2.0, b / 2.0 + s / 2.0, 0.0, -gap * 3.4, f"S {num(s)}", text)
    x0 = w / 2.0 + gap * 4.2                                          # вид сбоку: длина по оси вала
    prims += _poly([(x0, 0.0), (x0 + big_l, 0.0), (x0 + big_l, big_f), (x0, big_f)])
    prims += [Line(x0, h - d / 2.0, x0 + big_l, h - d / 2.0, HIDDEN),
              Line(x0, h + d / 2.0, x0 + big_l, h + d / 2.0, HIDDEN)]
    _center_h(prims, x0 - gap * 0.5, x0 + big_l + gap * 0.5, h)
    dim_h(prims, x0, x0 + big_l, 0.0, -gap, f"L {num(big_l)}", text)
    front = (-w / 2.0 - gap * 1.8, -gap * 4.5, w / 2.0 + gap * 3.4, big_f + gap * 1.6)
    side = (x0 - gap * 0.5, -gap * 4.5, x0 + big_l + gap * 1.4, big_f + gap * 1.6)
    return _finish(prims, [front, side], (("Вид со стороны вала", "слева"), ("Вид сбоку (длина L)", "справа")))


def draw_shaft_support_shf(dims: Mapping[str, float], length: float | None = None) -> Drawing:
    """Вид со стороны вала (фланец, ступица, отверстия) и вид сбоку (длина L, толщина фланца T)."""
    d, w, big_l, t, big_f, g, b, s = (dims[k] for k in SHF_KEYS)
    gap = 0.07 * max(w, big_f)
    text = 0.015 * max(w, big_f) + 0.5
    prims: list = []
    prims += _poly([(-w / 2.0, -big_f / 2.0), (w / 2.0, -big_f / 2.0),
                    (w / 2.0, big_f / 2.0), (-w / 2.0, big_f / 2.0)])
    prims += [Circle(0.0, 0.0, g / 2.0), Circle(0.0, 0.0, d / 2.0)]
    for x in (-b / 2.0, b / 2.0):
        prims.append(Circle(x, 0.0, s / 2.0))
        _center_v(prims, x, -s / 2.0 - gap * 0.3, s / 2.0 + gap * 0.3)
        _center_h(prims, x - s / 2.0 - gap * 0.3, x + s / 2.0 + gap * 0.3, 0.0)
    _center_v(prims, 0.0, -big_f / 2.0 - gap * 0.5, big_f / 2.0 + gap * 0.5)
    _center_h(prims, -w / 2.0 - gap * 0.5, w / 2.0 + gap * 0.5, 0.0)
    dim_h(prims, -w / 2.0, w / 2.0, -big_f / 2.0, -big_f / 2.0 - gap, f"W {num(w)}", text)
    dim_v(prims, -big_f / 2.0, big_f / 2.0, w / 2.0, w / 2.0 + gap * 1.2, f"F {num(big_f)}", text)
    dim_v(prims, -g / 2.0, g / 2.0, w / 2.0, w / 2.0 + gap * 2.6, f"G {num(g)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, d / 2.0, d / 2.0 + gap * 0.8, f"D {num(d)}", text)
    dim_h(prims, -b / 2.0, b / 2.0, 0.0, -big_f / 2.0 - gap * 2.2, f"B {num(b)}", text)
    dim_h(prims, b / 2.0 - s / 2.0, b / 2.0 + s / 2.0, s / 2.0, s / 2.0 + gap * 0.8, f"S {num(s)}", text)
    x0 = w / 2.0 + gap * 4.2                                          # вид сбоку: длина и толщина фланца
    prims += _poly([(x0, -big_f / 2.0), (x0 + t, -big_f / 2.0), (x0 + t, big_f / 2.0), (x0, big_f / 2.0)])
    prims += _poly([(x0, -g / 2.0), (x0 + big_l, -g / 2.0), (x0 + big_l, g / 2.0), (x0, g / 2.0)])
    prims += [Line(x0, -d / 2.0, x0 + big_l, -d / 2.0, HIDDEN),
              Line(x0, d / 2.0, x0 + big_l, d / 2.0, HIDDEN)]
    _center_h(prims, x0 - gap * 0.5, x0 + big_l + gap * 0.5, 0.0)
    dim_h(prims, x0, x0 + big_l, -g / 2.0, -g / 2.0 - gap, f"L {num(big_l)}", text)
    dim_h(prims, x0, x0 + t, big_f / 2.0, big_f / 2.0 + gap, f"T {num(t)}", text)
    front = (-w / 2.0 - gap * 1.8, -big_f / 2.0 - gap * 2.8, w / 2.0 + gap * 3.4, big_f / 2.0 + gap * 1.6)
    side = (x0 - gap * 0.5, -big_f / 2.0 - gap * 2.8, x0 + big_l + gap * 1.4, big_f / 2.0 + gap * 1.6)
    return _finish(prims, [front, side], (("Вид со стороны вала (фланец)", "слева"), ("Вид сбоку (L, T)", "справа")))


SHAPES: dict = {
    "shaft_support_sk": Shape("shaft_support_sk", "Опора вала SK (Т-образная, с зажимом)", SK_KEYS, False, "",
                              _sk_check, _sk_volume, _sk_build),
    "shaft_support_shf": Shape("shaft_support_shf", "Опора вала SHF (фланцевая, с зажимом)", SHF_KEYS, False, "",
                               _shf_check, _shf_volume, _shf_build),
}
DRAWERS: dict = {"shaft_support_sk": draw_shaft_support_sk, "shaft_support_shf": draw_shaft_support_shf}
LEGENDS: dict = {
    "shaft_support_sk": [("D", "диаметр вала (отверстия)", "D"), ("h", "высота оси над основанием", "h"),
                         ("W", "ширина основания", "W"), ("L", "толщина вдоль оси вала", "L"),
                         ("F", "полная высота", "F"), ("G", "высота подошвы основания", "G"),
                         ("P", "ширина корпуса", "P"), ("B", "расстояние между осями", "B"),
                         ("S", "диаметр крепёжных отверстий", "S")],
    "shaft_support_shf": [("D", "диаметр вала", "D"), ("W", "ширина фланца", "W"),
                          ("L", "длина вдоль вала", "L"), ("T", "толщина фланца", "T"),
                          ("F", "высота фланца", "F"), ("G", "диаметр ступицы", "G"),
                          ("B", "расстояние между осями", "B"), ("S", "диаметр отверстий", "S")],
}

# drawing импортируется после словарей: shapes и drawing подгружают модули форм друг из друга, и такой порядок
# не оставляет этот модуль без DRAWERS/LEGENDS в момент, когда drawing обходит EXTRA_MODULES.
from .drawing import (Circle, Drawing, HIDDEN, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v,  # noqa: E402
                      num)
