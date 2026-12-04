"""Форма C04: болт с полукруглой головкой и квадратным подголовком (DIN 603, ISO 8677).

Головка это шаровой сегмент диаметром dk и высотой k (радиус сферы считается по dk и k), под ней квадратный
подголовок v × v высотой f, дальше круглый стержень d до длины l. Длина l отсчитывается от опорной поверхности
головки и включает квадратный подголовок. На конце стержня фаска 45° глубиной P (условно: отдельного размера
фаски в черновике нет), резьба только условным изображением. Переходы r1/r2/r3 не строятся.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive, revolved_volume

ID = "carriage_bolt"


def _dome_radius(dims: Mapping[str, float], height: float | None = None) -> float:
    """Радиус сферы головки: шаровой сегмент высотой k с основанием диаметром dk."""
    h = dims["k"] if height is None else height
    return ((dims["dk"] / 2.0) ** 2 + h ** 2) / (2.0 * h)


def _shank_profile(dims: Mapping[str, float], length: float) -> list[tuple[float, float]]:
    """Стержень ниже квадратного подголовка: цилиндр d и фаска 45° глубиной P на конце."""
    d, p, k, f = dims["d"], dims["P"], dims["k"], dims["f"]
    base, tip = -(k + f), -(k + length)
    return [(0.0, base), (d / 2.0, base), (d / 2.0, tip + p), (d / 2.0 - p, tip), (0.0, tip)]


def _thread_length(dims: Mapping[str, float], length: float) -> float | None:
    """Длина резьбы от конца: b (l ≤ 125), b2 (125 < l ≤ 200), b3 (l > 200); None: на весь стержень."""
    if dims.get("b") is None:
        return None
    key = "b" if length <= 125 else "b2" if length <= 200 else "b3"
    value = dims.get(key)
    if value is None:
        return None
    shank = length - dims["f"]
    return None if value >= shank else float(value)


def _check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "P", "dk", "k", "f", "v"), "болт с квадратным подголовком")
    _positive(dims, ("d", "P", "dk", "k", "f", "v"))
    if length is None or length <= dims["f"] + dims["P"]:
        raise ShapeError("длина болта должна быть больше высоты квадратного подголовка плюс шаг резьбы")
    if dims["v"] <= dims["d"]:
        raise ShapeError("сторона подголовка v должна быть больше диаметра стержня d")
    if dims["v"] >= dims["dk"]:
        raise ShapeError("сторона подголовка v должна быть меньше диаметра головки dk")


def _volume(dims: Mapping[str, float], length: float | None) -> float:
    # Шаровой сегмент + квадратная призма + стержень ниже подголовка (часть цилиндра внутри квадрата не добавляется).
    cap = math.pi * dims["k"] * (3.0 * (dims["dk"] / 2.0) ** 2 + dims["k"] ** 2) / 6.0
    square = dims["v"] ** 2 * dims["f"]
    return cap + square + revolved_volume(_shank_profile(dims, length))


def _build(part, dims: Mapping[str, float], length: float | None) -> None:
    d, p, dk, k, f, v = (dims[x] for x in ("d", "P", "dk", "k", "f", "v"))
    r = _dome_radius(dims)
    rim_angle = math.degrees(math.atan2(r - k, dk / 2.0))
    # Квадратный подголовок строится от плоскости XOZ вниз, затем верхняя часть (в головке) срезается.
    with part.sketch("XOZ") as sk:
        sk.rect(-v / 2.0, -v / 2.0, v, v)
    part.extrude(sk, k + f, direction="reverse")
    with part.sketch("XOZ") as top:
        top.rect(-v / 2.0, -v / 2.0, v, v)
    part.cut_extrude(top, k, direction="reverse")
    # Головка и стержень: тот же профиль, что у винта с полукруглой головкой, без углубления.
    with part.sketch("XOY") as profile:
        profile.arc(0.0, -r, r, rim_angle, 90.0)                     # купол от кромки к вершине
        profile.polyline([(0.0, 0.0), (0.0, -(k + length)), (d / 2.0 - p, -(k + length)),
                          (d / 2.0, -(k + length - p)), (d / 2.0, -k), (dk / 2.0, -k)], closed=False)
    part.revolve(profile, axis="OY")
    thread = _thread_length(dims, length)
    if thread is not None:
        thread = min(thread, length - f - p)      # резьба не заходит на квадратный подголовок
    tip = (d / 2.0, -(k + length - p), 0.0)
    part.thread(d / 2.0, thread, start_near=tip)


def _dome_points(dk: float, k: float, steps: int = 28) -> list[tuple[float, float]]:
    """Точки купола от вершины (0, 0) до кромки (dk/2, -k) для чертежа."""
    r = ((dk / 2.0) ** 2 + k ** 2) / (2.0 * k)
    end = math.atan2(r - k, dk / 2.0)
    return [(r * math.cos(ang), -r + r * math.sin(ang))
            for ang in (math.pi / 2.0 - (math.pi / 2.0 - end) * i / steps for i in range(steps + 1))]


def draw_carriage(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку (купол, квадратный подголовок, стержень с резьбой) и вид на головку."""
    from .drawing import (OUTLINE, THIN, HIDDEN, Circle, Line, dim_h, dim_v, num, _poly, _rect,
                          _center_h, _center_v, _finish)

    d, p, dk, k, f, v = (dims[x] for x in ("d", "P", "dk", "k", "f", "v"))
    length = float(length)
    b = _thread_length(dims, length)
    big = max(dk, length)
    gap = 0.07 * big
    text = 0.012 * big + 0.5
    prims: list = []
    tip = -(k + length)
    shank_top = -(k + f)
    half = _dome_points(dk, k)[1:] + [(v / 2.0, -k), (v / 2.0, shank_top), (d / 2.0, shank_top),
                                      (d / 2.0, tip + p), (d / 2.0 - p, tip)]
    outline = [(-x, y) for x, y in reversed(half)] + half
    prims += _poly(outline, close=True)
    # Условное изображение резьбы: тонкие линии по внутреннему диаметру от конца стержня.
    minor = d - 1.082532 * p
    y_thread_end = shank_top if b is None else min(tip + b, shank_top)
    prims += [Line(-minor / 2.0, tip, -minor / 2.0, y_thread_end, THIN),
              Line(minor / 2.0, tip, minor / 2.0, y_thread_end, THIN)]
    if b is not None:
        prims.append(Line(-d / 2.0, y_thread_end, d / 2.0, y_thread_end, OUTLINE))
    _center_v(prims, 0.0, gap * 0.6, tip - gap * 0.6)

    # Размеры вида сбоку.
    dim_h(prims, -dk / 2.0, dk / 2.0, 0.0, gap, f"dk {num(dk)}", text)
    dim_v(prims, -k, 0.0, dk / 2.0, dk / 2.0 + gap, f"k {num(k)}", text)
    dim_v(prims, shank_top, -k, v / 2.0, v / 2.0 + gap, f"f {num(f)}", text)
    dim_h(prims, -v / 2.0, v / 2.0, shank_top, shank_top - gap, f"v {num(v)}", text)
    dim_v(prims, tip, -k, -dk / 2.0, -dk / 2.0 - gap, f"l {num(length)}", text)
    if b is not None:
        dim_v(prims, tip, y_thread_end, d / 2.0, d / 2.0 + gap * 1.8, f"b {num(b)}", text)
    dim_h(prims, -d / 2.0, d / 2.0, tip, tip - gap, f"d {num(d)}", text)
    side = (-dk / 2.0 - gap * 2.6, tip - gap * 2.0, dk / 2.0 + gap * 3.6, gap * 1.8)

    # Вид на головку: круг головки и невидимый квадратный подголовок.
    cx = side[2] + gap * 1.2 + dk / 2.0 + gap
    cy = -k / 2.0
    prims.append(Circle(cx, cy, dk / 2.0))
    prims += _rect(cx - v / 2.0, cy - v / 2.0, cx + v / 2.0, cy + v / 2.0, HIDDEN)
    prims.append(Circle(cx, cy, d / 2.0, HIDDEN))
    _center_h(prims, cx - dk / 2.0 - gap * 0.6, cx + dk / 2.0 + gap * 0.6, cy)
    _center_v(prims, cx, cy - dk / 2.0 - gap * 0.6, cy + dk / 2.0 + gap * 0.6)
    dim_v(prims, cy - v / 2.0, cy + v / 2.0, cx + v / 2.0, cx + dk / 2.0 + gap, f"v {num(v)}", text)
    head_region = (cx - dk / 2.0 - gap * 0.6, cy - dk / 2.0 - gap * 0.6,
                   cx + dk / 2.0 + gap * 3.6, cy + dk / 2.0 + gap * 0.6)
    return _finish(prims, [side, head_region], (("Вид сбоку", "слева"), ("Вид на головку", "справа")))


SHAPES = {
    ID: Shape(ID, "Болт с полукруглой головкой и квадратным подголовком",
              ("d", "P", "dk", "k", "f", "v"), True, "external", _check, _volume, _build),
}
DRAWERS = {ID: draw_carriage}
LEGENDS = {
    ID: [
        ("d", "диаметр стержня", "d"),
        ("P", "шаг резьбы", "P"),
        ("dk", "диаметр головки", "dk"),
        ("k", "высота головки", "k"),
        ("f", "высота подголовка", "f"),
        ("v", "сторона подголовка", "v"),
        ("b", "длина резьбы от конца", "b"),
        ("l", "длина под головкой", ""),
    ]
}
