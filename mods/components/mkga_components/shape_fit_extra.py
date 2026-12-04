"""Формы пневматических push-in фитингов C07: Y-фитинг с наружной резьбой и проходной с внутренней резьбой.

Контракт: fittings_contract.md и shape_contract.md. Модель упрощена по габаритам каталога: шестигранник,
цилиндры корпуса и резьбы, гнёзда под трубку и резьбовые отверстия; резьба только условным изображением.
Цанга, кольцо, уплотнения, крепёжная гайка и скругления не моделируются. Объём считается точно по построению.

Ось детали OY, верх в плоскости XOZ (y = 0). Эскизы есть только на плоскостях через начало координат, поэтому
все выдавливания на XOZ начинаются от y = 0: шестигранник идёт вниз (direction="reverse"), выходы Y-фитинга
вверх (direction="normal").
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, hexagon_area


# --- общие помощники ---------------------------------------------------------------------------------
def _thread_pair(prims, minor_diameter: float, y1: float, y2: float, line_cls, thin: str) -> None:
    """Две тонкие линии условной резьбы по внутреннему диаметру (шаг неизвестен: диаметр условный 0,85·d)."""
    r = minor_diameter / 2.0
    prims.append(line_cls(-r, y1, -r, y2, thin))
    prims.append(line_cls(r, y1, r, y2, thin))


def _lens_area(r: float, p: float) -> float:
    """Площадь пересечения двух окружностей радиуса r с центрами на расстоянии p."""
    if p >= 2.0 * r:
        return 0.0
    return 2.0 * r * r * math.acos(p / (2.0 * r)) - (p / 2.0) * math.sqrt(4.0 * r * r - p * p)


# --- Y-фитинг с наружной резьбой ----------------------------------------------------------------------
def _y_male_height(dims: Mapping[str, float]) -> float:
    """Высота двух выходных цилиндров: H = L - tl - hk (стержень между шестигранником и выходами слит с ними)."""
    return dims["L"] - dims["tl"] - dims["hk"]


def _y_male_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "p", "L", "th", "tl", "s", "hk"), "Y-фитинг с наружной резьбой")
    _positive(dims, ("t", "D", "p", "L", "th", "tl", "s", "hk"))
    if dims["th"] >= dims["s"]:
        raise ShapeError("диаметр резьбы th должен быть меньше размера под ключ s")
    if dims["t"] >= dims["D"]:
        raise ShapeError("диаметр гнезда t должен быть меньше диаметра выходов D")
    if dims["p"] <= dims["t"]:
        raise ShapeError("расстояние между осями выходов p должно быть больше диаметра гнезда t: "
                         "иначе гнёзда выходов касаются")
    if _y_male_height(dims) <= 0.0:
        raise ShapeError("высота выходов должна быть больше нуля: L - tl > hk")


def _y_male_volume(dims: Mapping[str, float], length: float | None) -> float:
    r, a, H = dims["D"] / 2.0, dims["t"] / 2.0, _y_male_height(dims)
    volume = (hexagon_area(dims["s"]) * dims["hk"]
              + math.pi * (dims["th"] / 2.0) ** 2 * dims["tl"]
              + 2.0 * math.pi * r * r * H)
    volume -= _lens_area(r, dims["p"]) * H
    return volume - 2.0 * math.pi * a * a * H


def _y_male_build(part, dims: Mapping[str, float], length: float | None) -> None:
    hk, th, tl, s, p = dims["hk"], dims["th"], dims["tl"], dims["s"], dims["p"]
    r, a, H = dims["D"] / 2.0, dims["t"] / 2.0, _y_male_height(dims)
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="reverse")                       # шестигранник y от 0 до -hk
    _revolve_profile(part, [(0.0, -hk), (th / 2.0, -hk), (th / 2.0, -hk - tl), (0.0, -hk - tl)])
    for cx in (-p / 2.0, p / 2.0):                                  # два выхода y от 0 до H
        with part.sketch("XOZ") as outlet:
            outlet.circle(cx, 0.0, r)
        part.extrude(outlet, H, direction="normal")
    for cx in (-p / 2.0, p / 2.0):                                  # гнёзда насквозь от плоскости шестигранника
        with part.sketch("XOZ") as socket:
            socket.circle(cx, 0.0, a)
        part.cut_extrude(socket, H + 1.0, direction="normal")        # за верхний торец, чтобы вырез был чистым
    part.thread(th / 2.0, None, start_near=(th / 2.0, -hk - tl, 0.0))


# --- проходной соединитель с внутренней резьбой --------------------------------------------------------
def _bulkhead_female_top(dims: Mapping[str, float]) -> float:
    """Верх резьбового цилиндра T: L - hb (шестигранник занимает y от -hb до 0)."""
    return dims["L"] - dims["hb"]


def _bulkhead_female_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "L", "s", "hb", "T", "ins", "dh", "fl", "c"), "проходной соединитель с внутренней резьбой")
    _positive(dims, ("t", "L", "s", "hb", "T", "ins", "dh", "fl", "c"))
    if dims["T"] >= dims["s"]:
        raise ShapeError("наружный диаметр резьбы T должен быть меньше размера под ключ s")
    if dims["t"] >= dims["T"]:
        raise ShapeError("диаметр гнезда t должен быть меньше наружного диаметра резьбы T")
    if dims["dh"] >= dims["s"]:
        raise ShapeError("диаметр отверстия dh должен быть меньше размера под ключ s")
    if dims["c"] >= dims["t"]:
        raise ShapeError("диаметр канала c должен быть меньше диаметра гнезда t")
    if dims["c"] >= dims["dh"]:
        raise ShapeError("диаметр канала c должен быть меньше диаметра отверстия dh")
    if dims["ins"] + dims["fl"] >= dims["L"]:
        raise ShapeError("гнездо и отверстие не должны встречаться: ins + fl < L")
    if dims["ins"] >= _bulkhead_female_top(dims):
        raise ShapeError("глубина гнезда ins должна быть меньше L - hb: гнездо должно оставаться в резьбовой части")


def _bulkhead_female_volume(dims: Mapping[str, float], length: float | None) -> float:
    rt, a, rh, rc = dims["T"] / 2.0, dims["t"] / 2.0, dims["dh"] / 2.0, dims["c"] / 2.0
    cylinder = _bulkhead_female_top(dims)
    return (hexagon_area(dims["s"]) * dims["hb"]
            + math.pi * rt * rt * cylinder
            - math.pi * a * a * dims["ins"]
            - math.pi * rh * rh * dims["fl"]
            - math.pi * rc * rc * (dims["L"] - dims["ins"] - dims["fl"]))


def _bulkhead_female_build(part, dims: Mapping[str, float], length: float | None) -> None:
    hb, s, T, ins, dh, fl, c = (dims[k] for k in ("hb", "s", "T", "ins", "dh", "fl", "c"))
    top = _bulkhead_female_top(dims)
    rt, a, rh, rc = T / 2.0, dims["t"] / 2.0, dh / 2.0, c / 2.0
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hb, direction="reverse")                      # шестигранник y от 0 до -hb
    _revolve_profile(part, [(0.0, 0.0), (rt, 0.0), (rt, top), (0.0, top)])   # резьбовой цилиндр T
    _revolve_profile(part, [(0.0, top + 1.0), (a, top + 1.0), (a, top - ins), (0.0, top - ins)], cut=True)
    _revolve_profile(part, [(0.0, -hb - 1.0), (rh, -hb - 1.0), (rh, -hb + fl), (0.0, -hb + fl)], cut=True)
    _revolve_profile(part, [(0.0, top + 1.0), (rc, top + 1.0), (rc, -hb - 1.0), (0.0, -hb - 1.0)], cut=True)
    part.thread(rt, None, start_near=(rt, top, 0.0))               # наружная резьба на цилиндре T
    part.thread(rh)                                                # внутренняя резьба в отверстии снизу


# --- чертежи ---------------------------------------------------------------------------------------------
def draw_fit_y_male(dims: Mapping[str, float], length: float | None = None):
    """Вид спереди Y-фитинга: шестигранник и резьба снизу, два выхода сверху, видны оба гнезда."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, p, big_l, th, tl, s, hk = (dims[k] for k in ("t", "D", "p", "L", "th", "tl", "s", "hk"))
    r, a, H = D / 2.0, t / 2.0, _y_male_height(dims)
    bottom = -hk - tl
    big = max(big_l, D, p, s)
    gap, text = 0.09 * big, 0.018 * big + 0.4
    prims: list = []
    for cx in (-p / 2.0, p / 2.0):                                   # два выхода
        prims += _poly([(cx - r, 0.0), (cx + r, 0.0), (cx + r, H), (cx - r, H)])
        prims += [Line(cx - a, 0.0, cx - a, H, HIDDEN), Line(cx + a, 0.0, cx + a, H, HIDDEN)]
        _center_v(prims, cx, -gap * 0.6, H + gap * 0.6)
    prims += _poly([(-s / 2.0, 0.0), (s / 2.0, 0.0), (s / 2.0, -hk), (-s / 2.0, -hk)])   # шестигранник
    prims += _poly([(-th / 2.0, -hk), (th / 2.0, -hk), (th / 2.0, bottom), (-th / 2.0, bottom)])
    _thread_pair(prims, th * 0.85, bottom, -hk, Line, THIN)
    _center_v(prims, 0.0, bottom - gap * 0.6, H + gap * 0.6)
    dim_h(prims, -p / 2.0, p / 2.0, H, H + gap, f"p {num(p)}", text)
    dim_h(prims, -p / 2.0 - r, -p / 2.0 + r, H, H + gap * 2.2, f"D {num(D)}", text)
    dim_h(prims, -p / 2.0 - a, -p / 2.0 + a, H, H + gap * 3.4, f"t {num(t)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, -hk, -hk - gap * 0.8, f"s {num(s)}", text)
    dim_h(prims, -th / 2.0, th / 2.0, bottom, bottom - gap, f"th {num(th)}", text)
    dim_v(prims, bottom, H, p / 2.0 + r, p / 2.0 + r + gap, f"L {num(big_l)}", text)
    dim_v(prims, -hk, 0.0, max(s / 2.0, r), max(s / 2.0, r) + gap, f"hk {num(hk)}", text)
    dim_v(prims, bottom, -hk, max(s / 2.0, r), max(s / 2.0, r) + gap * 2.2, f"tl {num(tl)}", text)
    side = (-p / 2.0 - r - gap * 3.6, bottom - gap * 2.0, p / 2.0 + r + gap * 3.6, H + gap * 4.4)
    return _finish(prims, [side], (("Вид спереди", "слева"), ("Видны оба выхода и резьба", "справа")))


def draw_fit_bulkhead_female(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку проходного соединителя: шестигранник, резьба T, гнездо сверху и резьбовое отверстие снизу."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, big_l, s, hb, T, ins, dh, fl, c = (dims[k] for k in ("t", "L", "s", "hb", "T", "ins", "dh", "fl", "c"))
    top = _bulkhead_female_top(dims)
    bottom = -hb
    rt, a, rh, rc = T / 2.0, t / 2.0, dh / 2.0, c / 2.0
    big = max(big_l, T, s)
    gap, text = 0.09 * big, 0.018 * big + 0.4
    prims: list = []
    prims += _poly([(-s / 2.0, bottom), (s / 2.0, bottom), (s / 2.0, 0.0), (-s / 2.0, 0.0)])   # шестигранник
    prims += _poly([(-rt, 0.0), (rt, 0.0), (rt, top), (-rt, top)])                              # резьба T
    _thread_pair(prims, T * 0.85, 0.0, top, Line, THIN)
    prims += [Line(-a, top, -a, top - ins, HIDDEN), Line(a, top, a, top - ins, HIDDEN),
              Line(-a, top - ins, a, top - ins, HIDDEN)]                                        # гнездо сверху
    prims += [Line(-rh, bottom, -rh, bottom + fl, HIDDEN), Line(rh, bottom, rh, bottom + fl, HIDDEN),
              Line(-rh, bottom + fl, rh, bottom + fl, HIDDEN)]                                  # отверстие снизу
    _thread_pair(prims, dh * 0.85, bottom, bottom + fl, Line, THIN)
    prims += [Line(-rc, bottom, -rc, top, HIDDEN), Line(rc, bottom, rc, top, HIDDEN)]            # канал насквозь
    _center_v(prims, 0.0, bottom - gap * 0.6, top + gap * 0.6)
    dim_h(prims, -rt, rt, top, top + gap, f"T {num(T)}", text)
    dim_h(prims, -a, a, top, top + gap * 2.2, f"t {num(t)}", text)
    dim_h(prims, -rh, rh, bottom, bottom - gap, f"dh {num(dh)}", text)
    dim_h(prims, -rc, rc, bottom, bottom - gap * 2.2, f"c {num(c)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, bottom, bottom - gap * 3.4, f"s {num(s)}", text)
    dim_v(prims, bottom, top, max(s / 2.0, rt), max(s / 2.0, rt) + gap, f"L {num(big_l)}", text)
    dim_v(prims, bottom, 0.0, max(s / 2.0, rt), max(s / 2.0, rt) + gap * 2.2, f"hb {num(hb)}", text)
    dim_v(prims, top - ins, top, max(s / 2.0, rt), max(s / 2.0, rt) + gap * 3.4, f"ins {num(ins)}", text)
    dim_v(prims, bottom, bottom + fl, max(s / 2.0, rt), max(s / 2.0, rt) + gap * 4.6, f"fl {num(fl)}", text)
    side = (-max(s / 2.0, rt) - gap * 3.6, bottom - gap * 5.2, max(s / 2.0, rt) + gap * 6.0, top + gap * 3.4)
    return _finish(prims, [side], (("Вид сбоку", "слева"), ("Резьба условная", "справа")))


SHAPES = {
    "fit_y_male": Shape(
        "fit_y_male", "Фитинг цанговый Y-образный с наружной резьбой",
        ("t", "D", "p", "L", "th", "tl", "s", "hk"), False, "external",
        _y_male_check, _y_male_volume, _y_male_build),
    "fit_bulkhead_female": Shape(
        "fit_bulkhead_female", "Соединитель проходной с внутренней резьбой",
        ("t", "L", "s", "hb", "T", "ins", "dh", "fl", "c"), False, "internal",
        _bulkhead_female_check, _bulkhead_female_volume, _bulkhead_female_build),
}

DRAWERS = {
    "fit_y_male": draw_fit_y_male,
    "fit_bulkhead_female": draw_fit_bulkhead_female,
}

LEGENDS = {
    "fit_y_male": [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса выхода", "D"),
        ("p", "между осями выходов", "p"),
        ("L", "общая длина", "L"),
        ("th", "наружный диаметр резьбы", "th"),
        ("tl", "длина резьбы", "tl"),
        ("s", "размер под ключ", "s"),
        ("hk", "высота шестигранника", "hk"),
    ],
    "fit_bulkhead_female": [
        ("t", "наружный диаметр трубки", "t"),
        ("L", "общая длина", "L"),
        ("s", "размер под ключ", "s"),
        ("hb", "длина шестигранника", "hb"),
        ("T", "диаметр резьбы панели", "T"),
        ("ins", "глубина гнезда от торца", "ins"),
        ("dh", "диаметр отверстия резьбы", "dh"),
        ("fl", "глубина внутренней резьбы", "fl"),
        ("c", "диаметр сквозного канала", "c"),
    ],
}
