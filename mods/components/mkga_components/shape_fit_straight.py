"""Формы пневматических push-in фитингов C07: прямые (штуцер, соединитель, проходной) и Y-соединитель.

Контракт: fittings_contract.md и shape_contract.md. Фитинг упрощён по габаритам каталога: корпус из цилиндров
диаметра D, шестигранник под ключ, наружная резьба только условным изображением, гнёзда под трубку это глухие
отверстия диаметра t. Цанга, кольцо, уплотнения, проушины и скругления не моделируются. Объём считается точно
по формулам контракта (деталь строится ровно так же), поэтому сверяется с допуском 1e-6.

Ось детали OY. У прямого штуцера шестигранник симметричен плоскости XOZ, резьба ниже него, корпус выше.
У остальных форм верх детали в плоскости XOZ (y = 0), тело ниже.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, hexagon_area


# --- общие помощники ---------------------------------------------------------------------------------
def _optional_positive(dims: Mapping[str, float], names: tuple[str, ...]) -> None:
    """Необязательные размеры: если заданы, должны быть больше нуля."""
    for name in names:
        if name in dims and not dims[name] > 0:
            raise ShapeError(f"размер {name} должен быть больше нуля, получено {dims[name]}")


def _male_top(dims: Mapping[str, float]) -> float:
    """Верх корпуса прямого штуцера: top = L - tl - hk/2."""
    return dims["L"] - dims["tl"] - dims["hk"] / 2.0


def _union_second_socket(dims: Mapping[str, float]) -> tuple[float, float]:
    """Диаметр и глубина нижнего гнезда соединителя (по умолчанию такие же, как у верхнего)."""
    return dims.get("t2", dims["t"]), dims.get("ins2", dims["ins"])


def _bulkhead_end_length(dims: Mapping[str, float]) -> float:
    """Длина каждого из двух цилиндров D у торцов проходного соединителя: (L - tl)/2."""
    return (dims["L"] - dims["tl"]) / 2.0


def _y_inlet_length(dims: Mapping[str, float]) -> float:
    """Длина входного плеча Y-соединителя: L - h."""
    return dims["L"] - dims["h"]


def _y_outlets(dims: Mapping[str, float]) -> tuple[float, float]:
    """Диаметр и глубина гнёзд двух выходов Y-соединителя (по умолчанию как у входа)."""
    return dims.get("t2", dims["t"]), dims.get("ins2", dims["ins"])


# --- прямой штуцер с наружной резьбой -----------------------------------------------------------------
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


def _male_volume(dims: Mapping[str, float], length: float | None) -> float:
    top = _male_top(dims)
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    return (hexagon_area(dims["s"]) * dims["hk"]
            + math.pi * (dims["th"] / 2.0) ** 2 * dims["tl"]
            + math.pi * r * r * (top - dims["hk"] / 2.0)
            - math.pi * a * a * dims["ins"])


def _male_build(part, dims: Mapping[str, float], length: float | None) -> None:
    hk, th, tl, s = dims["hk"], dims["th"], dims["tl"], dims["s"]
    r, a, top = dims["D"] / 2.0, dims["t"] / 2.0, _male_top(dims)
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="middle")                       # шестигранник y от -hk/2 до hk/2
    _revolve_profile(part, [(0.0, -hk / 2.0), (th / 2.0, -hk / 2.0), (th / 2.0, -hk / 2.0 - tl),
                            (0.0, -hk / 2.0 - tl)])                # цилиндр резьбы ниже шестигранника
    _revolve_profile(part, [(0.0, hk / 2.0), (r, hk / 2.0), (r, top), (0.0, top)])   # корпус выше шестигранника
    _revolve_profile(part, [(0.0, top + 1.0), (a, top + 1.0), (a, top - dims["ins"]),
                            (0.0, top - dims["ins"])], cut=True)   # глухое гнездо сверху
    tip = (th / 2.0, -hk / 2.0 - tl, 0.0)
    part.thread(th / 2.0, None, start_near=tip)                    # резьба от нижнего торца цилиндра


# --- прямой соединитель трубка-трубка -------------------------------------------------------------------
def _union_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L"), "прямой соединитель")
    _positive(dims, ("t", "D", "ins", "L"))
    _optional_positive(dims, ("t2", "ins2"))
    t2, ins2 = _union_second_socket(dims)
    if dims["t"] >= dims["D"] or t2 >= dims["D"]:
        raise ShapeError("диаметры гнёзд t и t2 должны быть меньше диаметра корпуса D")
    if dims["ins"] + ins2 >= dims["L"]:
        raise ShapeError("гнёзда не должны встречаться: глубина гнезда ins (снизу ins2) меньше L/2")


def _union_volume(dims: Mapping[str, float], length: float | None) -> float:
    t2, ins2 = _union_second_socket(dims)
    r, a, a2 = dims["D"] / 2.0, dims["t"] / 2.0, t2 / 2.0
    return (math.pi * r * r * dims["L"]
            - math.pi * a * a * dims["ins"]
            - math.pi * a2 * a2 * ins2)


def _union_build(part, dims: Mapping[str, float], length: float | None) -> None:
    big_l, r = dims["L"], dims["D"] / 2.0
    a, ins = dims["t"] / 2.0, dims["ins"]
    t2, ins2 = _union_second_socket(dims)
    a2 = t2 / 2.0
    _revolve_profile(part, [(0.0, 0.0), (r, 0.0), (r, -big_l), (0.0, -big_l)])
    _revolve_profile(part, [(0.0, 1.0), (a, 1.0), (a, -ins), (0.0, -ins)], cut=True)          # гнездо сверху
    _revolve_profile(part, [(0.0, -big_l - 1.0), (a2, -big_l - 1.0), (a2, -big_l + ins2),
                            (0.0, -big_l + ins2)], cut=True)                                  # гнездо снизу


# --- проходной соединитель с резьбой посередине ---------------------------------------------------------
def _bulkhead_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("t", "D", "ins", "L", "T", "tl"), "проходной соединитель")
    _positive(dims, ("t", "D", "ins", "L", "T", "tl"))
    if dims["tl"] >= dims["L"]:
        raise ShapeError("длина резьбы tl должна быть меньше общей длины L")
    if dims["t"] >= dims["D"] or dims["t"] >= dims["T"]:
        raise ShapeError("диаметр гнезда t должен быть меньше диаметра корпуса D и резьбы T")
    if dims["ins"] >= _bulkhead_end_length(dims) + dims["tl"] / 2.0:
        raise ShapeError("глубина гнезда ins должна быть меньше L/2: иначе гнёзда встречаются")


def _bulkhead_volume(dims: Mapping[str, float], length: float | None) -> float:
    e = _bulkhead_end_length(dims)
    r, rt, a = dims["D"] / 2.0, dims["T"] / 2.0, dims["t"] / 2.0
    return (2.0 * math.pi * r * r * e
            + math.pi * rt * rt * dims["tl"]
            - 2.0 * math.pi * a * a * dims["ins"])


def _bulkhead_build(part, dims: Mapping[str, float], length: float | None) -> None:
    big_l, tl, r, rt = dims["L"], dims["tl"], dims["D"] / 2.0, dims["T"] / 2.0
    a, ins = dims["t"] / 2.0, dims["ins"]
    e = _bulkhead_end_length(dims)
    middle_bottom = -e - tl
    _revolve_profile(part, [(0.0, 0.0), (r, 0.0), (r, -e), (0.0, -e)])                    # верхний конец D
    _revolve_profile(part, [(0.0, -e), (rt, -e), (rt, middle_bottom), (0.0, middle_bottom)])   # резьба T
    _revolve_profile(part, [(0.0, middle_bottom), (r, middle_bottom), (r, -big_l), (0.0, -big_l)])   # нижний конец D
    _revolve_profile(part, [(0.0, 1.0), (a, 1.0), (a, -ins), (0.0, -ins)], cut=True)      # гнездо сверху
    _revolve_profile(part, [(0.0, -big_l - 1.0), (a, -big_l - 1.0), (a, -big_l + ins),
                            (0.0, -big_l + ins)], cut=True)                                # гнездо снизу
    part.thread(rt, None, start_near=(rt, -e, 0.0))                                       # резьба на среднем цилиндре


# --- Y-соединитель ---------------------------------------------------------------------------------------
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


def _y_volume(dims: Mapping[str, float], length: float | None) -> float:
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    t2, ins2 = _y_outlets(dims)
    a2 = t2 / 2.0
    own_lengths = 2.0 * dims["h"] + _y_inlet_length(dims)      # два выхода по h и вход L - h
    volume = math.pi * r * r * own_lengths
    if dims["p"] < 2.0 * r:                                     # выходы пересекаются: вычесть линзу
        p = dims["p"]
        lens = 2.0 * r * r * math.acos(p / (2.0 * r)) - (p / 2.0) * math.sqrt(4.0 * r * r - p * p)
        volume -= lens * dims["h"]
    return volume - 2.0 * math.pi * a2 * a2 * ins2 - math.pi * a * a * dims["ins"]


def _y_build(part, dims: Mapping[str, float], length: float | None) -> None:
    big_l, h, p = dims["L"], dims["h"], dims["p"]
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    t2, ins2 = _y_outlets(dims)
    a2 = t2 / 2.0
    for cx in (-p / 2.0, p / 2.0):                              # каждый выход отдельным контуром
        with part.sketch("XOZ") as outlet:
            outlet.circle(cx, 0.0, r)
        part.extrude(outlet, h, direction="reverse")             # выход y от 0 до -h
    _revolve_profile(part, [(0.0, -h), (r, -h), (r, -big_l), (0.0, -big_l)])   # вход y от -h до -L
    for cx in (-p / 2.0, p / 2.0):                              # гнёзда выходов сверху
        with part.sketch("XOZ") as socket:
            socket.circle(cx, 0.0, a2)
        part.cut_extrude(socket, ins2, direction="reverse")
    _revolve_profile(part, [(0.0, -big_l - 1.0), (a, -big_l - 1.0), (a, -big_l + dims["ins"]),
                            (0.0, -big_l + dims["ins"])], cut=True)  # гнездо входа снизу


# --- чертежи ---------------------------------------------------------------------------------------------
def _thread_pair(prims, minor_diameter: float, y1: float, y2: float, line_cls, thin: str) -> None:
    """Две тонкие линии условной резьбы по внутреннему диаметру (шаг неизвестен: диаметр условный 0,85·d)."""
    r = minor_diameter / 2.0
    prims.append(line_cls(-r, y1, -r, y2, thin))
    prims.append(line_cls(r, y1, r, y2, thin))


def draw_fit_male_straight(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку прямого штуцера: шестигранник, резьба снизу, корпус и гнездо сверху."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, th, tl, s, hk = (dims[k] for k in ("t", "D", "ins", "L", "th", "tl", "s", "hk"))
    r, a, top, bottom = D / 2.0, t / 2.0, _male_top(dims), -hk / 2.0 - tl
    big = max(big_l, s)
    gap, text = 0.09 * big, 0.018 * big + 0.4
    prims: list = []
    right = [(r, top), (r, hk / 2.0), (s / 2.0, hk / 2.0), (s / 2.0, -hk / 2.0), (th / 2.0, -hk / 2.0),
             (th / 2.0, bottom)]
    prims += _poly([(0.0, top)] + right + [(-x, y) for x, y in reversed(right)])
    prims += [Line(-a, top, -a, top - ins, HIDDEN), Line(a, top, a, top - ins, HIDDEN),
              Line(-a, top - ins, a, top - ins, HIDDEN)]
    _thread_pair(prims, th * 0.85, bottom, -hk / 2.0, Line, THIN)
    _center_v(prims, 0.0, top + gap * 0.6, bottom - gap * 0.6)
    dim_h(prims, -r, r, top, top + gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, top, top + gap * 2.2, f"t {num(t)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, -hk / 2.0, -hk / 2.0 - gap * 0.8, f"s {num(s)}", text)
    dim_h(prims, -th / 2.0, th / 2.0, bottom, bottom - gap, f"th {num(th)}", text)
    dim_v(prims, bottom, top, -max(r, s / 2.0), -max(r, s / 2.0) - gap, f"L {num(big_l)}", text)
    dim_v(prims, -hk / 2.0, hk / 2.0, max(r, s / 2.0), max(r, s / 2.0) + gap, f"hk {num(hk)}", text)
    dim_v(prims, bottom, -hk / 2.0, max(r, s / 2.0), max(r, s / 2.0) + gap * 2.2, f"tl {num(tl)}", text)
    dim_v(prims, top - ins, top, -max(r, s / 2.0), -max(r, s / 2.0) - gap * 2.2, f"ins {num(ins)}", text)
    side = (-max(r, s / 2.0) - gap * 3.6, bottom - gap * 2.0, max(r, s / 2.0) + gap * 3.6, top + gap * 3.2)
    return _finish(prims, [side], (("Вид сбоку", "слева"), ("Резьба условная", "справа")))


def draw_fit_union_straight(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку прямого соединителя: цилиндр и глухие гнёзда с двух торцов."""
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l = (dims[k] for k in ("t", "D", "ins", "L"))
    t2, ins2 = _union_second_socket(dims)
    r, a, a2 = D / 2.0, t / 2.0, t2 / 2.0
    gap, text = 0.09 * max(big_l, D), 0.018 * max(big_l, D) + 0.4
    prims: list = []
    prims += _poly([(-r, 0.0), (r, 0.0), (r, -big_l), (-r, -big_l)])
    prims += [Line(-a, 0.0, -a, -ins, HIDDEN), Line(a, 0.0, a, -ins, HIDDEN),
              Line(-a, -ins, a, -ins, HIDDEN)]
    prims += [Line(-a2, -big_l, -a2, -big_l + ins2, HIDDEN), Line(a2, -big_l, a2, -big_l + ins2, HIDDEN),
              Line(-a2, -big_l + ins2, a2, -big_l + ins2, HIDDEN)]
    _center_v(prims, 0.0, gap * 0.6, -big_l - gap * 0.6)
    dim_h(prims, -r, r, 0.0, gap, f"D {num(D)}", text)
    if "t2" in dims or "ins2" in dims:
        dim_h(prims, -a, a, 0.0, gap * 2.2, f"t {num(t)}", text)
        dim_h(prims, -a2, a2, -big_l, -big_l - gap, f"t2 {num(t2)}", text)
    else:
        dim_h(prims, -a, a, 0.0, gap * 2.2, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_v(prims, -ins, 0.0, -r, -r - gap * 2.2, f"ins {num(ins)}", text)
    if "t2" in dims or "ins2" in dims:
        dim_v(prims, -big_l, -big_l + ins2, r, r + gap, f"ins2 {num(ins2)}", text)
    side = (-r - gap * 3.6, -big_l - gap * 2.0, r + gap * 3.6, gap * 3.2)
    return _finish(prims, [side], (("Вид сбоку", "слева"),))


def draw_fit_bulkhead(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку проходного соединителя: концы D, резьбовой цилиндр T посередине, гнёзда с торцов."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, T, tl = (dims[k] for k in ("t", "D", "ins", "L", "T", "tl"))
    r, rt, a = D / 2.0, T / 2.0, t / 2.0
    e = _bulkhead_end_length(dims)
    middle_bottom = -e - tl
    gap, text = 0.09 * max(big_l, D), 0.018 * max(big_l, D) + 0.4
    prims: list = []
    right = [(r, 0.0), (r, -e), (rt, -e), (rt, middle_bottom), (r, middle_bottom), (r, -big_l)]
    prims += _poly([(0.0, 0.0)] + right + [(-x, y) for x, y in reversed(right)])
    prims += [Line(-a, 0.0, -a, -ins, HIDDEN), Line(a, 0.0, a, -ins, HIDDEN),
              Line(-a, -ins, a, -ins, HIDDEN)]
    prims += [Line(-a, -big_l, -a, -big_l + ins, HIDDEN), Line(a, -big_l, a, -big_l + ins, HIDDEN),
              Line(-a, -big_l + ins, a, -big_l + ins, HIDDEN)]
    _thread_pair(prims, T * 0.85, middle_bottom, -e, Line, THIN)
    _center_v(prims, 0.0, gap * 0.6, -big_l - gap * 0.6)
    dim_h(prims, -r, r, 0.0, gap, f"D {num(D)}", text)
    dim_h(prims, -rt, rt, 0.0, gap * 2.2, f"T {num(T)}", text)
    dim_h(prims, -a, a, 0.0, gap * 3.4, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -max(r, rt), -max(r, rt) - gap, f"L {num(big_l)}", text)
    dim_v(prims, middle_bottom, -e, max(r, rt), max(r, rt) + gap, f"tl {num(tl)}", text)
    dim_v(prims, -ins, 0.0, max(r, rt), max(r, rt) + gap * 2.2, f"ins {num(ins)}", text)
    side = (-max(r, rt) - gap * 3.6, -big_l - gap * 2.0, max(r, rt) + gap * 3.6, gap * 4.4)
    return _finish(prims, [side], (("Вид сбоку", "слева"), ("Резьба условная", "справа")))


def draw_fit_y_union(dims: Mapping[str, float], length: float | None = None):
    """Вид спереди Y-соединителя: два выхода и вход, видны оба плеча и их оси."""
    from .drawing import HIDDEN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, p, h = (dims[k] for k in ("t", "D", "ins", "L", "p", "h"))
    t2, ins2 = _y_outlets(dims)
    r, a, a2 = D / 2.0, t / 2.0, t2 / 2.0
    reducer = "t2" in dims or "ins2" in dims
    outlet_a, outlet_ins = (a2, ins2) if reducer else (a, ins)
    gap, text = 0.09 * max(big_l, p + D), 0.018 * max(big_l, p + D) + 0.4
    prims: list = []
    for cx in (-p / 2.0, p / 2.0):                                   # два выхода
        prims += _poly([(cx - r, 0.0), (cx + r, 0.0), (cx + r, -h), (cx - r, -h)])
        prims += [Line(cx - outlet_a, 0.0, cx - outlet_a, -outlet_ins, HIDDEN),
                  Line(cx + outlet_a, 0.0, cx + outlet_a, -outlet_ins, HIDDEN),
                  Line(cx - outlet_a, -outlet_ins, cx + outlet_a, -outlet_ins, HIDDEN)]
        _center_v(prims, cx, gap * 0.6, -h - gap * 0.6)
    prims += _poly([(-r, -h), (r, -h), (r, -big_l), (-r, -big_l)])    # вход
    prims += [Line(-a, -big_l, -a, -big_l + ins, HIDDEN), Line(a, -big_l, a, -big_l + ins, HIDDEN),
              Line(-a, -big_l + ins, a, -big_l + ins, HIDDEN)]
    _center_v(prims, 0.0, -h + gap * 0.6, -big_l - gap * 0.6)
    dim_h(prims, -p / 2.0, p / 2.0, 0.0, gap, f"p {num(p)}", text)
    dim_h(prims, -p / 2.0 - outlet_a, -p / 2.0 + outlet_a, 0.0, gap * 2.2,
          f"{'t2' if reducer else 't'} {num(t2 if reducer else t)}", text)
    dim_h(prims, -r, r, -big_l, -big_l - gap, f"D {num(D)}", text)
    dim_v(prims, -h, 0.0, -p / 2.0 - r, -p / 2.0 - r - gap, f"h {num(h)}", text)
    dim_v(prims, -big_l, 0.0, p / 2.0 + r, p / 2.0 + r + gap, f"L {num(big_l)}", text)
    dim_v(prims, -outlet_ins, 0.0, p / 2.0 + r, p / 2.0 + r + gap * 2.2,
          f"{'ins2' if reducer else 'ins'} {num(ins2 if reducer else ins)}", text)
    side = (-p / 2.0 - r - gap * 3.6, -big_l - gap * 2.0, p / 2.0 + r + gap * 3.6, gap * 3.2)
    return _finish(prims, [side], (("Вид спереди", "слева"), ("Видны оба выходных плеча", "справа")))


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
