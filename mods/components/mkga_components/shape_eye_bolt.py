"""Рым-болт DIN 580 (C04): упрощённое кольцо-тор, бурт и резьбовой стержень.

Кольцо лежит в плоскости XOY (ось кольца OZ), поэтому его сечение строится на плоскости YOZ:
она содержит ось OZ. Стержень и бурт — тела вращения вокруг OY. Объём считается точно:
тор + шейка + бурт + стержень (части только касаются).
"""

from __future__ import annotations

from typing import Mapping

import math

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile

# Обозначения размеров: d — резьба (в источнике d1), d2 — бурт, d3/d4 — наружный/внутренний диаметр
# кольца, e — высота бурта, h — высота до верха кольца, k — диаметр сечения кольца, l — длина резьбы,
# m — ширина шейки, P — шаг резьбы (условно по ISO 261).


def _eye_h(dims: Mapping[str, float]) -> float:
    return dims.get("h", dims["d3"])


def _ring_radii(dims: Mapping[str, float]) -> tuple[float, float]:
    """Средний радиус тора и радиус его сечения (мм)."""
    return (dims["d3"] + dims["d4"]) / 4.0, dims["k"] / 2.0


def _neck_length(dims: Mapping[str, float]) -> float:
    """Шейка есть только если кольцо поднято над буртом (h > d3); иначе кольцо стоит на бурте."""
    return max(0.0, _eye_h(dims) - dims["d3"])


def _support_y(dims: Mapping[str, float]) -> float:
    """Верх бурта (опорная плоскость модели): низ кольца или ниже на длину шейки."""
    return -dims["d3"] / 2.0 - _neck_length(dims)


def _body_profile(dims: Mapping[str, float]) -> list[tuple[float, float]]:
    """Профиль вращения вокруг OY: шейка (если есть), бурт, стержень с фаской 45° на конце."""
    d, d2, e, l, m, p = (dims[k] for k in ("d", "d2", "e", "l", "m", "P"))
    support = _support_y(dims)
    top = -dims["d3"] / 2.0
    r = d / 2.0
    if _neck_length(dims) > 1e-12:
        points = [(0.0, top), (m / 2.0, top), (m / 2.0, support)]
    else:
        points = [(0.0, support)]
    points += [(d2 / 2.0, support), (d2 / 2.0, support - e), (r, support - e),
               (r, support - e - (l - p)), (r - p, support - e - l), (0.0, support - e - l)]
    return points


def _eye_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "P", "d2", "d3", "d4", "e", "h", "k", "l", "m"), "рым-болт")
    _positive(dims, ("d", "P", "d2", "d3", "d4", "e", "h", "k", "l", "m"))
    if dims["d3"] <= dims["d4"]:
        raise ShapeError("наружный диаметр кольца d3 должен быть больше внутреннего d4")
    if abs(dims["k"] - (dims["d3"] - dims["d4"]) / 2.0) > 1e-6:
        raise ShapeError("диаметр сечения кольца k должен быть равен (d3 − d4)/2")
    if dims["m"] >= dims["d4"]:
        raise ShapeError("шейка m не помещается в отверстие кольца d4")
    if dims["d2"] <= dims["m"]:
        raise ShapeError("диаметр бурта d2 должен быть больше ширины шейки m")
    if dims["d"] >= dims["d2"]:
        raise ShapeError("диаметр резьбы d должен быть меньше диаметра бурта d2")
    if dims["P"] >= dims["d"]:
        raise ShapeError("шаг резьбы P должен быть меньше диаметра резьбы d")
    if dims["l"] <= dims["P"]:
        raise ShapeError("длина резьбы l должна быть больше шага P")


def _eye_volume(dims: Mapping[str, float], length: float | None = None) -> float:
    rm, rr = _ring_radii(dims)
    torus = 2.0 * math.pi ** 2 * rm * rr ** 2
    neck = math.pi * (dims["m"] / 2.0) ** 2 * _neck_length(dims)
    collar = math.pi * (dims["d2"] / 2.0) ** 2 * dims["e"]
    r, p, l = dims["d"] / 2.0, dims["P"], dims["l"]
    shank = math.pi * r ** 2 * (l - p) + math.pi * p / 3.0 * (r ** 2 + r * (r - p) + (r - p) ** 2)
    return torus + neck + collar + shank


def _eye_build(part, dims: Mapping[str, float], length: float | None = None) -> None:
    _revolve_profile(part, _body_profile(dims))
    rm, rr = _ring_radii(dims)
    with part.sketch("YOZ") as sk:                 # плоскость содержит ось кольца OZ
        sk.circle(0.0, rm, rr)                     # ось эскиза y это −Y, поэтому центр на Y = −rm
    part.revolve(sk, axis="OZ")
    part.thread(dims["d"] / 2.0)                   # условная резьба по всей длине l


def draw_eye_bolt(dims: Mapping[str, float], length: float | None = None):
    """Упрощённый вид сбоку: кольцо, бурт, шейка и стержень с условной резьбой."""
    from .drawing import Circle, Line, THIN, dim_h, dim_v, num, _center_h, _center_v, _finish, _poly
    d, d2, d3, d4, e, l, m = (dims[k] for k in ("d", "d2", "d3", "d4", "e", "l", "m"))
    p, h = dims["P"], _eye_h(dims)
    support = _support_y(dims)
    top, bottom = d3 / 2.0, -d3 / 2.0
    r_out, r_in, r_col, r_sh, r_neck = d3 / 2.0, d4 / 2.0, d2 / 2.0, d / 2.0, m / 2.0
    big = max(d3, h, e + l)
    gap, text = 0.08 * big, 0.012 * big + 0.5
    prims: list = []

    if _neck_length(dims) > 1e-12:
        body = [(-r_neck, bottom), (r_neck, bottom), (r_neck, support), (r_col, support),
                (r_col, support - e), (r_sh, support - e), (r_sh, support - e - (l - p)),
                (r_sh - p, support - e - l), (-r_sh + p, support - e - l), (-r_sh, support - e - (l - p)),
                (-r_sh, support - e), (-r_col, support - e), (-r_col, support), (-r_neck, support)]
    else:
        body = [(-r_col, support), (r_col, support), (r_col, support - e), (r_sh, support - e),
                (r_sh, support - e - (l - p)), (r_sh - p, support - e - l), (-r_sh + p, support - e - l),
                (-r_sh, support - e - (l - p)), (-r_sh, support - e), (-r_col, support - e)]
    prims += _poly(body)
    prims += [Circle(0.0, 0.0, r_out), Circle(0.0, 0.0, r_in)]
    minor = d - 1.082532 * p
    prims += [Line(-minor / 2.0, support - e - l, -minor / 2.0, support - e, THIN),
              Line(minor / 2.0, support - e - l, minor / 2.0, support - e, THIN)]
    _center_v(prims, 0.0, top + gap * 0.8, support - e - l - gap * 0.8)
    _center_h(prims, -r_out - gap * 0.6, r_out + gap * 0.6, 0.0)

    dim_h(prims, -r_out, r_out, top, top + gap, f"d3 {num(d3)}", text)
    dim_h(prims, -r_in, r_in, 0.0, -r_in / 2.0, f"d4 {num(d4)}", text)
    dim_h(prims, r_in, r_out, 0.0, r_in / 2.0, f"k {num(dims['k'])}", text)
    dim_v(prims, support, top, -r_out, -r_out - gap, f"h {num(h)}", text)
    dim_v(prims, support - e, support, -r_col, -r_col - gap, f"e {num(e)}", text)
    dim_v(prims, support - e - l, support - e, r_sh, r_sh + gap, f"l {num(l)}", text)
    dim_h(prims, -r_neck, r_neck, support, support + gap * 0.4, f"m {num(m)}", text)
    dim_h(prims, -r_col, r_col, support - e, support - e - gap * 0.7, f"d2 {num(d2)}", text)
    dim_h(prims, -r_sh + p, r_sh - p, support - e - l, support - e - l - gap * 0.7, f"d {num(d)}", text)
    side = (-r_out - gap * 3.6, support - e - l - gap * 2.2, r_out + gap * 3.6, top + gap * 1.8)
    return _finish(prims, [side], (("Вид сбоку", "слева"),))


SHAPES = {
    "eye_bolt": Shape(
        id="eye_bolt",
        title="Рым-болт",
        required=("d", "P", "d2", "d3", "d4", "e", "h", "k", "l", "m"),
        has_length=False,
        threaded="external",
        check=_eye_check,
        volume=_eye_volume,
        build=_eye_build,
    ),
}

DRAWERS = {"eye_bolt": draw_eye_bolt}

LEGENDS = {
    "eye_bolt": [
        ("d", "диаметр резьбы (d1)", "d"),
        ("P", "шаг резьбы (по ISO 261)", "P"),
        ("d2", "диаметр опорного бурта", "d2"),
        ("d3", "наружный диаметр кольца", "d3"),
        ("d4", "внутренний диаметр кольца", "d4"),
        ("e", "высота бурта", "e"),
        ("h", "высота до верха кольца", "h"),
        ("k", "диаметр сечения кольца", "k"),
        ("l", "длина стержня с резьбой", "l"),
        ("m", "ширина шейки у бурта", "m"),
    ],
}
