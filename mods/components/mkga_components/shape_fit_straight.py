"""Формы пневматических push-in фитингов C07: прямые (штуцер, соединитель, проходной) и Y-соединитель.

Контракт: fittings_contract.md и shape_contract.md. Фитинг упрощён по габаритам каталога: корпус из цилиндров
диаметра D с фаской на торцах, у каждого гнезда нажимное кольцо цанги (шейка и буртик, размеры по правилу из
shape_fit_common.py), шестигранник под ключ, наружная резьба только условным изображением. Уплотнения, лепестки
цанги и скругления не моделируются. Объём считается точно по построению (теорема Паппа для тел вращения).

Ось детали OY. У прямого штуцера шестигранник симметричен плоскости XOZ, резьба ниже него, корпус выше.
У остальных форм верх детали в плоскости XOZ (y = 0), тело ниже.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shape_fit_common import (Ring, body_outline, build_port, cylinder, draw_ring, pair_area, paint,
                               port_check, profile_volume, revolve, ring, ring_volume)
from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, hexagon_area


# --- общие помощники ---------------------------------------------------------------------------------
def _optional_positive(dims: Mapping[str, float], names: tuple[str, ...]) -> None:
    """Необязательные размеры: если заданы, должны быть больше нуля."""
    for name in names:
        if name in dims and not dims[name] > 0:
            raise ShapeError(f"размер {name} должен быть больше нуля, получено {dims[name]}")


def _male_top(dims: Mapping[str, float]) -> float:
    """Верх штуцера (торец кольца цанги): top = L - tl - hk/2."""
    return dims["L"] - dims["tl"] - dims["hk"] / 2.0


def _union_second_socket(dims: Mapping[str, float]) -> tuple[float, float]:
    """Диаметр и глубина нижнего гнезда соединителя (по умолчанию такие же, как у верхнего)."""
    return dims.get("t2", dims["t"]), dims.get("ins2", dims["ins"])


def _bulkhead_end_length(dims: Mapping[str, float]) -> float:
    """Длина каждого из двух концов D проходного соединителя вместе с кольцом: (L - tl)/2."""
    return (dims["L"] - dims["tl"]) / 2.0


def _y_inlet_length(dims: Mapping[str, float]) -> float:
    """Длина входного плеча Y-соединителя: L - h."""
    return dims["L"] - dims["h"]


def _y_outlets(dims: Mapping[str, float]) -> tuple[float, float]:
    """Диаметр и глубина гнёзд двух выходов Y-соединителя (по умолчанию как у входа)."""
    return dims.get("t2", dims["t"]), dims.get("ins2", dims["ins"])


# --- прямой штуцер с наружной резьбой -----------------------------------------------------------------
def _male_body(dims: Mapping[str, float]) -> list:
    g = ring(dims["D"], dims["t"])
    return cylinder(dims["hk"] / 2.0, _male_top(dims) - g.hr, g.r, 0.0, g.c)


def _male_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L", "th", "tl", "s", "hk"), "прямой штуцер с наружной резьбой")
    _positive(dims, ("t", "D", "ins", "L", "th", "tl", "s", "hk"))
    if dims["th"] >= dims["s"]:
        raise ShapeError("диаметр резьбы th должен быть меньше размера под ключ s")
    if dims["t"] >= dims["D"]:
        raise ShapeError("диаметр гнезда t должен быть меньше диаметра корпуса D")
    if dims["t"] >= dims["s"]:
        raise ShapeError("диаметр гнезда t должен быть меньше размера под ключ s: гнездо должно помещаться в шестигранник")
    if _male_top(dims) <= dims["hk"] / 2.0:
        raise ShapeError("корпус над шестигранником должен иметь положительную высоту: L - tl > hk")
    if dims["ins"] >= dims["L"] - dims["tl"]:
        raise ShapeError("глубина гнезда ins должна быть меньше L - tl: гнездо не должно доходить до резьбового цилиндра")
    port_check(dims, dims["ins"], _male_top(dims) - dims["hk"] / 2.0, "прямой штуцер")


def _male_volume(dims: Mapping[str, float], length: float | None) -> float:
    g = ring(dims["D"], dims["t"])
    return (hexagon_area(dims["s"]) * dims["hk"]
            + math.pi * (dims["th"] / 2.0) ** 2 * dims["tl"]
            + profile_volume(_male_body(dims)) + ring_volume(g)
            - math.pi * g.a * g.a * dims["ins"])


def _male_build(part, dims: Mapping[str, float], length: float | None) -> None:
    hk, th, tl, s = dims["hk"], dims["th"], dims["tl"], dims["s"]
    g, top = ring(dims["D"], dims["t"]), _male_top(dims)
    paint(part, "brass")
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="middle")                       # шестигранник y от -hk/2 до hk/2
    _revolve_profile(part, [(0.0, -hk / 2.0), (th / 2.0, -hk / 2.0), (th / 2.0, -hk / 2.0 - tl),
                            (0.0, -hk / 2.0 - tl)])                # цилиндр резьбы ниже шестигранника
    paint(part, "body")
    revolve(part, _male_body(dims), "OY")                          # корпус выше шестигранника, фаска сверху
    build_port(part, g, "OY", top, 1.0, dims["ins"])               # кольцо цанги и гнездо сверху
    part.thread(th / 2.0, None, start_near=(th / 2.0, -hk / 2.0 - tl, 0.0))   # резьба от нижнего торца


# --- прямой соединитель трубка-трубка -------------------------------------------------------------------
def _union_rings(dims: Mapping[str, float]) -> tuple[Ring, Ring]:
    t2, _ins2 = _union_second_socket(dims)
    return ring(dims["D"], dims["t"]), ring(dims["D"], t2)


def _union_body(dims: Mapping[str, float]) -> list:
    top, bottom = _union_rings(dims)
    return cylinder(-dims["L"] + bottom.hr, -top.hr, top.r, top.c, top.c)


def _union_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L"), "прямой соединитель")
    _positive(dims, ("t", "D", "ins", "L"))
    _optional_positive(dims, ("t2", "ins2"))
    t2, ins2 = _union_second_socket(dims)
    if dims["t"] >= dims["D"] or t2 >= dims["D"]:
        raise ShapeError("диаметры гнёзд t и t2 должны быть меньше диаметра корпуса D")
    if dims["ins"] + ins2 >= dims["L"]:
        raise ShapeError("гнёзда не должны встречаться: глубина гнезда ins (снизу ins2) меньше L/2")
    port_check(dims, dims["ins"], dims["L"] / 2.0, "прямой соединитель")
    port_check(dict(dims, t=t2), ins2, dims["L"] / 2.0, "прямой соединитель (снизу)")


def _union_volume(dims: Mapping[str, float], length: float | None) -> float:
    t2, ins2 = _union_second_socket(dims)
    top, bottom = _union_rings(dims)
    return (profile_volume(_union_body(dims)) + ring_volume(top) + ring_volume(bottom)
            - math.pi * top.a ** 2 * dims["ins"] - math.pi * bottom.a ** 2 * ins2)


def _union_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _t2, ins2 = _union_second_socket(dims)
    top, bottom = _union_rings(dims)
    paint(part, "body")
    revolve(part, _union_body(dims), "OY")
    build_port(part, top, "OY", 0.0, 1.0, dims["ins"])             # кольцо и гнездо сверху
    build_port(part, bottom, "OY", -dims["L"], -1.0, ins2)         # кольцо и гнездо снизу


# --- проходной соединитель с резьбой посередине ---------------------------------------------------------
def _bulkhead_parts(dims: Mapping[str, float]) -> tuple[list, list, list]:
    g = ring(dims["D"], dims["t"])
    e, tl, big_l = _bulkhead_end_length(dims), dims["tl"], dims["L"]
    upper = cylinder(-e, -g.hr, g.r, 0.0, g.c)
    middle = cylinder(-e - tl, -e, dims["T"] / 2.0)
    lower = cylinder(-big_l + g.hr, -e - tl, g.r, g.c, 0.0)
    return upper, middle, lower


def _bulkhead_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L", "T", "tl"), "проходной соединитель")
    _positive(dims, ("t", "D", "ins", "L", "T", "tl"))
    if dims["tl"] >= dims["L"]:
        raise ShapeError("длина резьбы tl должна быть меньше общей длины L")
    if dims["t"] >= dims["D"] or dims["t"] >= dims["T"]:
        raise ShapeError("диаметр гнезда t должен быть меньше диаметра корпуса D и резьбы T")
    if dims["ins"] >= _bulkhead_end_length(dims) + dims["tl"] / 2.0:
        raise ShapeError("глубина гнезда ins должна быть меньше L/2: иначе гнёзда встречаются")
    port_check(dims, dims["ins"], _bulkhead_end_length(dims), "проходной соединитель")


def _bulkhead_volume(dims: Mapping[str, float], length: float | None) -> float:
    g = ring(dims["D"], dims["t"])
    return (sum(profile_volume(p) for p in _bulkhead_parts(dims)) + 2.0 * ring_volume(g)
            - 2.0 * math.pi * g.a * g.a * dims["ins"])


def _bulkhead_build(part, dims: Mapping[str, float], length: float | None) -> None:
    g = ring(dims["D"], dims["t"])
    upper, middle, lower = _bulkhead_parts(dims)
    rt, e = dims["T"] / 2.0, _bulkhead_end_length(dims)
    paint(part, "brass")
    revolve(part, upper, "OY")                                     # верхний конец D
    revolve(part, middle, "OY")                                    # резьба T
    revolve(part, lower, "OY")                                     # нижний конец D
    build_port(part, g, "OY", 0.0, 1.0, dims["ins"], "brass")
    build_port(part, g, "OY", -dims["L"], -1.0, dims["ins"], "brass")
    part.thread(rt, None, start_near=(rt, -e, 0.0))                # резьба на среднем цилиндре


# --- Y-соединитель ---------------------------------------------------------------------------------------
def _y_inlet_body(dims: Mapping[str, float]) -> list:
    g = ring(dims["D"], dims["t"])
    return cylinder(-dims["L"] + g.hr, -dims["h"], g.r, g.c, 0.0)


def _y_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L", "p", "h"), "Y-соединитель")
    _positive(dims, ("t", "D", "ins", "L", "p", "h"))
    _optional_positive(dims, ("t2", "ins2"))
    t2, ins2 = _y_outlets(dims)
    if dims["t"] >= dims["D"] or t2 >= dims["D"]:
        raise ShapeError("диаметры гнёзд t и t2 должны быть меньше диаметра корпуса D")
    if dims["p"] <= dims["t"] or dims["p"] <= t2:
        raise ShapeError("расстояние между осями выходов p должно быть больше диаметров гнёзд t и t2: "
                         "иначе гнёзда выходов касаются")
    if dims["ins"] >= dims["h"]:
        raise ShapeError("глубина гнезда входа ins должна быть меньше высоты выходов h")
    if dims["ins"] >= _y_inlet_length(dims):
        raise ShapeError("глубина гнезда ins должна быть меньше длины входного плеча L - h")
    if ins2 >= dims["h"]:
        raise ShapeError("глубина гнезда выходов ins2 должна быть меньше высоты выходов h")
    port_check(dims, dims["ins"], _y_inlet_length(dims), "Y-соединитель (вход)")
    port_check(dict(dims, t=t2), ins2, dims["h"], "Y-соединитель (выходы)")


def _y_volume(dims: Mapping[str, float], length: float | None) -> float:
    t2, ins2 = _y_outlets(dims)
    g, go, p, h = ring(dims["D"], dims["t"]), ring(dims["D"], t2), dims["p"], dims["h"]
    outlets = (pair_area(go.r, p) * (h - go.hr) + pair_area(go.rn, p) * (go.hr - go.hl)
               + pair_area(go.rl, p) * go.hl)
    return (outlets - 2.0 * math.pi * go.a ** 2 * ins2
            + profile_volume(_y_inlet_body(dims)) + ring_volume(g) - math.pi * g.a ** 2 * dims["ins"])


def _y_outlet_layer(part, centers, radius: float, depth: float, cut: bool = False) -> None:
    for cx in centers:                                             # каждый выход отдельным эскизом
        with part.sketch("XOZ") as sk:
            sk.circle(cx, 0.0, radius)
        if cut:
            part.cut_extrude(sk, depth, direction="reverse")
        else:
            part.extrude(sk, depth, direction="reverse")


def _y_build(part, dims: Mapping[str, float], length: float | None) -> None:
    t2, ins2 = _y_outlets(dims)
    g, go, h = ring(dims["D"], dims["t"]), ring(dims["D"], t2), dims["h"]
    centers = (-dims["p"] / 2.0, dims["p"] / 2.0)
    paint(part, "body")
    _y_outlet_layer(part, centers, go.r, h)                        # выходы y от 0 до -h
    _y_outlet_layer(part, centers, go.r + 0.5, go.hr, cut=True)    # верхний слой под кольца (круг шире корпуса)
    paint(part, "ring")
    _y_outlet_layer(part, centers, go.rn, go.hr)                   # шейки колец
    _y_outlet_layer(part, centers, go.rl, go.hl)                   # буртики колец
    _y_outlet_layer(part, centers, go.a, ins2, cut=True)           # гнёзда выходов сверху
    paint(part, "body")
    revolve(part, _y_inlet_body(dims), "OY")                       # вход y от -h до -L + hr
    build_port(part, g, "OY", -dims["L"], -1.0, dims["ins"])       # кольцо и гнездо входа снизу


# --- чертежи ---------------------------------------------------------------------------------------------
def _thread_pair(prims, minor_diameter: float, y1: float, y2: float, line_cls, thin: str) -> None:
    """Две тонкие линии условной резьбы по внутреннему диаметру (шаг неизвестен: диаметр условный 0,85·d)."""
    r = minor_diameter / 2.0
    prims.append(line_cls(-r, y1, -r, y2, thin))
    prims.append(line_cls(r, y1, r, y2, thin))


def _socket_lines(prims, a: float, face: float, depth: float, sign: float, line_cls, kind, offset: float = 0.0):
    bottom = face - sign * depth
    prims += [line_cls(offset - a, face, offset - a, bottom, kind), line_cls(offset + a, face, offset + a, bottom, kind),
              line_cls(offset - a, bottom, offset + a, bottom, kind)]


def draw_fit_male_straight(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку прямого штуцера: шестигранник, резьба снизу, корпус, кольцо цанги и гнездо сверху."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, th, tl, s, hk = (dims[k] for k in ("t", "D", "ins", "L", "th", "tl", "s", "hk"))
    g = ring(D, t)
    r, a, top, bottom = g.r, g.a, _male_top(dims), -hk / 2.0 - tl
    big = max(big_l, s)
    gap, text = 0.09 * big, 0.018 * big + 0.4
    prims: list = []
    prims += _poly(body_outline(g, hk / 2.0, top - g.hr, False, True))
    draw_ring(prims, g, top, 1.0)
    prims += _poly([(-s / 2.0, -hk / 2.0), (s / 2.0, -hk / 2.0), (s / 2.0, hk / 2.0), (-s / 2.0, hk / 2.0)])
    prims += _poly([(-th / 2.0, bottom), (th / 2.0, bottom), (th / 2.0, -hk / 2.0), (-th / 2.0, -hk / 2.0)])
    _socket_lines(prims, a, top, ins, 1.0, Line, HIDDEN)
    _thread_pair(prims, th * 0.85, bottom, -hk / 2.0, Line, THIN)
    _center_v(prims, 0.0, top + gap * 0.6, bottom - gap * 0.6)
    side = max(r, s / 2.0)
    dim_h(prims, -r, r, top - g.hr, top + gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, top, top + gap * 2.2, f"t {num(t)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, -hk / 2.0, -hk / 2.0 - gap * 0.8, f"s {num(s)}", text)
    dim_h(prims, -th / 2.0, th / 2.0, bottom, bottom - gap, f"th {num(th)}", text)
    dim_v(prims, bottom, top, -side, -side - gap, f"L {num(big_l)}", text)
    dim_v(prims, -hk / 2.0, hk / 2.0, side, side + gap, f"hk {num(hk)}", text)
    dim_v(prims, bottom, -hk / 2.0, side, side + gap * 2.2, f"tl {num(tl)}", text)
    dim_v(prims, top - ins, top, -side, -side - gap * 2.2, f"ins {num(ins)}", text)
    region = (-side - gap * 3.6, bottom - gap * 2.0, side + gap * 3.6, top + gap * 3.2)
    return _finish(prims, [region], (("Вид сбоку", "слева"), ("Кольцо цанги условно", "справа")))


def draw_fit_union_straight(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку прямого соединителя: корпус, кольца цанги и гнёзда с двух торцов."""
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l = (dims[k] for k in ("t", "D", "ins", "L"))
    t2, ins2 = _union_second_socket(dims)
    top, bottom = _union_rings(dims)
    r = top.r
    gap, text = 0.09 * max(big_l, D), 0.018 * max(big_l, D) + 0.4
    prims: list = []
    prims += _poly(body_outline(top, -big_l + bottom.hr, -top.hr, True, True))
    draw_ring(prims, top, 0.0, 1.0)
    draw_ring(prims, bottom, -big_l, -1.0)
    _socket_lines(prims, top.a, 0.0, ins, 1.0, Line, HIDDEN)
    _socket_lines(prims, bottom.a, -big_l, ins2, -1.0, Line, HIDDEN)
    _center_v(prims, 0.0, gap * 0.6, -big_l - gap * 0.6)
    dim_h(prims, -r, r, -top.hr, gap, f"D {num(D)}", text)
    dim_h(prims, -top.a, top.a, 0.0, gap * 2.2, f"t {num(t)}", text)
    if "t2" in dims or "ins2" in dims:
        dim_h(prims, -bottom.a, bottom.a, -big_l, -big_l - gap, f"t2 {num(t2)}", text)
        dim_v(prims, -big_l, -big_l + ins2, r, r + gap, f"ins2 {num(ins2)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_v(prims, -ins, 0.0, -r, -r - gap * 2.2, f"ins {num(ins)}", text)
    region = (-r - gap * 3.6, -big_l - gap * 2.0, r + gap * 3.6, gap * 3.2)
    return _finish(prims, [region], (("Вид сбоку", "слева"), ("Кольца цанги условно", "справа")))


def draw_fit_bulkhead(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку проходного соединителя: концы D с кольцами, резьбовой цилиндр T посередине, гнёзда с торцов."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, T, tl = (dims[k] for k in ("t", "D", "ins", "L", "T", "tl"))
    g = ring(D, t)
    r, rt, a = g.r, T / 2.0, g.a
    e = _bulkhead_end_length(dims)
    middle_bottom = -e - tl
    gap, text = 0.09 * max(big_l, D), 0.018 * max(big_l, D) + 0.4
    prims: list = []
    prims += _poly(body_outline(g, -e, -g.hr, False, True))
    prims += _poly([(-rt, middle_bottom), (rt, middle_bottom), (rt, -e), (-rt, -e)])
    prims += _poly(body_outline(g, -big_l + g.hr, middle_bottom, True, False))
    draw_ring(prims, g, 0.0, 1.0)
    draw_ring(prims, g, -big_l, -1.0)
    _socket_lines(prims, a, 0.0, ins, 1.0, Line, HIDDEN)
    _socket_lines(prims, a, -big_l, ins, -1.0, Line, HIDDEN)
    _thread_pair(prims, T * 0.85, middle_bottom, -e, Line, THIN)
    _center_v(prims, 0.0, gap * 0.6, -big_l - gap * 0.6)
    side = max(r, rt)
    dim_h(prims, -r, r, -g.hr, gap, f"D {num(D)}", text)
    dim_h(prims, -rt, rt, -e, gap * 2.2, f"T {num(T)}", text)
    dim_h(prims, -a, a, 0.0, gap * 3.4, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -side, -side - gap, f"L {num(big_l)}", text)
    dim_v(prims, middle_bottom, -e, side, side + gap, f"tl {num(tl)}", text)
    dim_v(prims, -ins, 0.0, side, side + gap * 2.2, f"ins {num(ins)}", text)
    region = (-side - gap * 3.6, -big_l - gap * 2.0, side + gap * 3.6, gap * 4.4)
    return _finish(prims, [region], (("Вид сбоку", "слева"), ("Резьба и кольца условно", "справа")))


def draw_fit_y_union(dims: Mapping[str, float], length: float | None = None):
    """Вид спереди Y-соединителя: два выхода и вход с кольцами цанги, видны оба плеча и их оси."""
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, p, h = (dims[k] for k in ("t", "D", "ins", "L", "p", "h"))
    t2, ins2 = _y_outlets(dims)
    g, go = ring(D, t), ring(D, t2)
    r = g.r
    reducer = "t2" in dims or "ins2" in dims
    gap, text = 0.09 * max(big_l, p + D), 0.018 * max(big_l, p + D) + 0.4
    prims: list = []
    for cx in (-p / 2.0, p / 2.0):                                   # два выхода
        prims += _poly([(cx - r, -go.hr), (cx + r, -go.hr), (cx + r, -h), (cx - r, -h)])
        draw_ring(prims, go, 0.0, 1.0, offset=cx)
        _socket_lines(prims, go.a, 0.0, ins2, 1.0, Line, HIDDEN, offset=cx)
        _center_v(prims, cx, gap * 0.6, -h - gap * 0.6)
    prims += _poly(body_outline(g, -big_l + g.hr, -h, True, False))  # вход
    draw_ring(prims, g, -big_l, -1.0)
    _socket_lines(prims, g.a, -big_l, ins, -1.0, Line, HIDDEN)
    _center_v(prims, 0.0, -h + gap * 0.6, -big_l - gap * 0.6)
    dim_h(prims, -p / 2.0, p / 2.0, 0.0, gap, f"p {num(p)}", text)
    dim_h(prims, -p / 2.0 - go.a, -p / 2.0 + go.a, 0.0, gap * 2.2,
          f"{'t2' if reducer else 't'} {num(t2 if reducer else t)}", text)
    dim_h(prims, -r, r, -big_l + g.hr, -big_l - gap, f"D {num(D)}", text)
    dim_v(prims, -h, 0.0, -p / 2.0 - r, -p / 2.0 - r - gap, f"h {num(h)}", text)
    dim_v(prims, -big_l, 0.0, p / 2.0 + r, p / 2.0 + r + gap, f"L {num(big_l)}", text)
    dim_v(prims, -ins2, 0.0, p / 2.0 + r, p / 2.0 + r + gap * 2.2,
          f"{'ins2' if reducer else 'ins'} {num(ins2 if reducer else ins)}", text)
    region = (-p / 2.0 - r - gap * 3.6, -big_l - gap * 2.0, p / 2.0 + r + gap * 3.6, gap * 3.2)
    return _finish(prims, [region], (("Вид спереди", "слева"), ("Кольца цанги условно", "справа")))


SHAPES = {
    "fit_male_straight": Shape(
        "fit_male_straight", "Фитинг цанговый прямой с наружной резьбой",
        ("t", "D", "ins", "L", "th", "tl", "s", "hk"), False, "external",
        _male_check, _male_volume, _male_build),
    "fit_union_straight": Shape(
        "fit_union_straight", "Прямой соединитель труба-труба (push-in)",
        ("t", "D", "ins", "L"), False, "",
        _union_check, _union_volume, _union_build),
    "fit_bulkhead": Shape(
        "fit_bulkhead", "Проходной соединитель с наружной резьбой",
        ("t", "D", "ins", "L", "T", "tl"), False, "external",
        _bulkhead_check, _bulkhead_volume, _bulkhead_build),
    "fit_y_union": Shape(
        "fit_y_union", "Y-образный соединитель push-in",
        ("t", "D", "ins", "L", "p", "h"), False, "",
        _y_check, _y_volume, _y_build),
}

DRAWERS = {
    "fit_male_straight": draw_fit_male_straight,
    "fit_union_straight": draw_fit_union_straight,
    "fit_bulkhead": draw_fit_bulkhead,
    "fit_y_union": draw_fit_y_union,
}

LEGENDS = {
    "fit_male_straight": [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда от торца", "ins"),
        ("L", "общая длина", "L"),
        ("th", "наружный диаметр резьбы", "th"),
        ("tl", "длина резьбы", "tl"),
        ("s", "размер под ключ", "s"),
        ("hk", "высота шестигранника", "hk"),
    ],
    "fit_union_straight": [
        ("t", "трубка (гнездо сверху)", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда сверху", "ins"),
        ("L", "общая длина", "L"),
        ("t2", "трубка снизу", "t2"),
        ("ins2", "глубина гнезда снизу", "ins2"),
    ],
    "fit_bulkhead": [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса у торцов", "D"),
        ("ins", "глубина гнезда от торца", "ins"),
        ("L", "общая длина", "L"),
        ("T", "резьба посередине", "T"),
        ("tl", "длина резьбы", "tl"),
    ],
    "fit_y_union": [
        ("t", "трубка входа", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда входа", "ins"),
        ("L", "общая длина", "L"),
        ("p", "между осями выходов", "p"),
        ("h", "высота выходных плеч", "h"),
        ("t2", "трубка выходов", "t2"),
        ("ins2", "глубина гнёзд выходов", "ins2"),
    ],
}
