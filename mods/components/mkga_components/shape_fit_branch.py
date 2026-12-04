"""Формы пневмофитингов (C07): угольники, тройники и крестовины push-in.

Контракт: fittings_contract.md и shape_contract.md. Корпус из цилиндров диаметра D, шестигранник под ключ s,
наружная резьба только условным изображением, гнёзда под трубку диаметром t. Пересечение двух цилиндров одного
радиуса r под 90° даёт тело Штейнмеца 16·r³/3 (половина 8·r³/3). Цанга, уплотнения и скругления не строятся.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, hexagon_area

ELBOW_UNION = "fit_elbow_union"
TEE_UNION = "fit_tee_union"
CROSS = "fit_cross"
ELBOW_MALE = "fit_elbow_male"
TEE_MALE = "fit_tee_male"


# --- общие вещи --------------------------------------------------------------------------------------
def _revolve(part, points: list[Point], axis: str = "OY", *, cut: bool = False) -> None:
    """Вращение профиля в плоскости XOY вокруг оси OX/OY/OZ."""
    with part.sketch("XOY") as sk:
        sk.polyline(points)
    part.revolve(sk, axis=axis, cut=cut)


def _cylinder_y(y0: float, y1: float, radius: float) -> list[Point]:
    """Профиль цилиндра вдоль OY (для вращения вокруг OY): ось OY, радиус от 0 до radius."""
    return [(0.0, y0), (radius, y0), (radius, y1), (0.0, y1)]


def _cylinder_x(x0: float, x1: float, radius: float) -> list[Point]:
    """Профиль цилиндра вдоль OX (для вращения вокруг OX): ось OX, радиус от 0 до radius."""
    return [(x0, 0.0), (x1, 0.0), (x1, radius), (x0, radius)]


def _tee_l2(dims: Mapping[str, float]) -> float:
    """Длина отвода тройника: L2, если задана, иначе L."""
    value = dims.get("L2")
    return float(dims["L"]) if value is None else float(value)


def _tee_outlets(dims: Mapping[str, float]) -> tuple[float, float]:
    """Диаметр и глубина гнезда отвода тройника (по умолчанию как у прогона)."""
    return float(dims.get("t2", dims["t"])), float(dims.get("ins2", dims["ins"]))


def _optional_positive(dims: Mapping[str, float], names: tuple[str, ...]) -> None:
    """Необязательные размеры: если заданы, должны быть больше нуля."""
    for name in names:
        if name in dims and not dims[name] > 0:
            raise ShapeError(f"размер {name} должен быть больше нуля, получено {dims[name]}")


def _elbow_socket(dims: Mapping[str, float]) -> float:
    """Глубина гнезда угольника: гнёзда не должны встречаться (условно, см. контракт)."""
    return min(float(dims["ins"]), float(dims["L"] - dims["t"]))


def _tee_socket(dims: Mapping[str, float]) -> float:
    """Глубина гнёзд прогона тройника: не доходят до оси."""
    return min(float(dims["ins"]), float(dims["L"] - dims["t"]))


def _tee_branch_socket(dims: Mapping[str, float]) -> float:
    """Глубина гнезда отвода: e2 = min(ins2, L2 - t2)."""
    t2, ins2 = _tee_outlets(dims)
    return min(ins2, _tee_l2(dims) - t2)


def _cross_socket(dims: Mapping[str, float]) -> float:
    return min(float(dims["ins"]), float(dims["L"] - dims["t"]))


def _male_arm_y(dims: Mapping[str, float]) -> float:
    """Высота оси трубного плеча от плоскости XOZ: yA = L2 - tl - hk/2."""
    return float(dims["L2"] - dims["tl"] - dims["hk"] / 2.0)


def _union_check(dims: Mapping[str, float], what: str, arms: tuple[str, ...]) -> None:
    required = ("t", "D", "ins") + arms
    _need(dims, required, what)
    _positive(dims, required)
    if dims["t"] >= dims["D"]:
        raise ShapeError(f"{what}: диаметр трубки t должен быть меньше диаметра корпуса D")
    for key in arms:
        if dims[key] <= dims["t"]:
            raise ShapeError(f"{what}: длина {key} должна быть больше диаметра трубки t")
    if dims.get("L2") is not None:
        if dims["L2"] <= 0:
            raise ShapeError(f"{what}: длина отвода L2 должна быть больше нуля")
        if dims["L2"] <= dims["t"]:
            raise ShapeError(f"{what}: длина отвода L2 должна быть больше диаметра трубки t")


def _male_check(dims: Mapping[str, float], what: str) -> None:
    required = ("t", "D", "L1", "L2", "th", "tl", "s", "hk")
    _need(dims, required, what)
    _positive(dims, required)
    if dims["t"] >= dims["D"]:
        raise ShapeError(f"{what}: диаметр трубки t должен быть меньше диаметра корпуса D")
    if dims["th"] >= dims["s"]:
        raise ShapeError(f"{what}: наружный диаметр резьбы th должен быть меньше размера под ключ s")
    r = dims["D"] / 2.0
    y_arm = _male_arm_y(dims)
    if y_arm - r < dims["hk"] / 2.0:
        raise ShapeError(f"{what}: трубное плечо не помещается над шестигранником "
                         f"(нужно L2 - tl - hk/2 - D/2 ≥ hk/2)")
    if dims["L1"] <= r:
        raise ShapeError(f"{what}: длина плеча L1 должна быть больше радиуса корпуса D/2")


# --- угольник трубка-трубка ---------------------------------------------------------------------------
def _elbow_union_check(dims, length):
    _union_check(dims, "угольник", ("L",))


def _elbow_union_volume(dims, length):
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    e = _elbow_socket(dims)
    return (math.pi * r * r * (dims["L"] + r) + math.pi * r * r * dims["L"]
            - 8.0 * r ** 3 / 3.0 - 2.0 * math.pi * a * a * e)


def _elbow_union_build(part, dims, length):
    r, a, big_l = dims["D"] / 2.0, dims["t"] / 2.0, dims["L"]
    e = _elbow_socket(dims)
    _revolve(part, _cylinder_y(-big_l, r, r), "OY")                  # вертикальное плечо
    _revolve(part, _cylinder_x(0.0, big_l, r), "OX")                 # горизонтальное плечо
    _revolve(part, _cylinder_y(r - e, r, a), "OY", cut=True)         # гнездо сверху
    _revolve(part, _cylinder_x(big_l - e, big_l, a), "OX", cut=True)  # гнездо с торца


# --- тройник трубка-трубка -----------------------------------------------------------------------------
def _tee_union_check(dims, length):
    _union_check(dims, "тройник", ("L",))
    _optional_positive(dims, ("t2", "ins2"))
    t2, _ins2 = _tee_outlets(dims)
    if t2 >= dims["D"]:
        raise ShapeError("тройник: диаметр гнезда отвода t2 должен быть меньше диаметра корпуса D")
    if _tee_l2(dims) <= t2:
        raise ShapeError("тройник: длина отвода L2 должна быть больше диаметра гнезда t2")


def _tee_union_volume(dims, length):
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    t2, _ins2 = _tee_outlets(dims)
    a2 = t2 / 2.0
    big_l, l2 = dims["L"], _tee_l2(dims)
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    return (math.pi * r * r * (2.0 * big_l + l2) - 8.0 * r ** 3 / 3.0
            - 2.0 * math.pi * a * a * e - math.pi * a2 * a2 * e2)


def _tee_union_build(part, dims, length):
    r, a, big_l, l2 = dims["D"] / 2.0, dims["t"] / 2.0, dims["L"], _tee_l2(dims)
    t2, _ins2 = _tee_outlets(dims)
    a2 = t2 / 2.0
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    _revolve(part, _cylinder_x(-big_l, big_l, r), "OX")             # прогон
    _revolve(part, _cylinder_y(-l2, 0.0, r), "OY")                  # отвод
    _revolve(part, _cylinder_x(-big_l, -big_l + e, a), "OX", cut=True)
    _revolve(part, _cylinder_x(big_l - e, big_l, a), "OX", cut=True)
    _revolve(part, _cylinder_y(-l2, -l2 + e2, a2), "OY", cut=True)  # гнездо в отводе


# --- крестовина ---------------------------------------------------------------------------------------
def _cross_check(dims, length):
    _union_check(dims, "крестовина", ("L",))


def _cross_volume(dims, length):
    r, a, big_l = dims["D"] / 2.0, dims["t"] / 2.0, dims["L"]
    e = _cross_socket(dims)
    return (4.0 * math.pi * r * r * big_l - 16.0 * r ** 3 / 3.0
            - 4.0 * math.pi * a * a * e)


def _cross_build(part, dims, length):
    r, a, big_l = dims["D"] / 2.0, dims["t"] / 2.0, dims["L"]
    e = _cross_socket(dims)
    _revolve(part, _cylinder_x(-big_l, big_l, r), "OX")
    _revolve(part, _cylinder_y(-big_l, big_l, r), "OY")
    for x0, x1 in ((-big_l, -big_l + e), (big_l - e, big_l)):
        _revolve(part, _cylinder_x(x0, x1, a), "OX", cut=True)
    for y0, y1 in ((-big_l, -big_l + e), (big_l - e, big_l)):
        _revolve(part, _cylinder_y(y0, y1, a), "OY", cut=True)


# --- угольник и тройник с наружной резьбой -------------------------------------------------------------
def _male_volume(dims, length, run_half: float, overlap: float) -> float:
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    y_arm = _male_arm_y(dims)
    body = math.pi * r * r * (y_arm + r - dims["hk"] / 2.0)
    return (hexagon_area(dims["s"]) * dims["hk"]
            + math.pi * (dims["th"] / 2.0) ** 2 * dims["tl"]
            + body + math.pi * r * r * run_half - overlap * r ** 3 / 3.0
            - math.pi * a * a * run_half)


def _elbow_male_check(dims, length):
    _male_check(dims, "угольник с резьбой")


def _elbow_male_volume(dims, length):
    return _male_volume(dims, length, float(dims["L1"]), 8.0)


def _elbow_male_build(part, dims, length):
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    s, hk, th, tl, l1 = dims["s"], dims["hk"], dims["th"], dims["tl"], dims["L1"]
    y_arm = _male_arm_y(dims)
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="middle")                          # шестигранник
    _revolve(part, _cylinder_y(-hk / 2.0 - tl, -hk / 2.0, th / 2.0), "OY")   # резьбовой цилиндр
    _revolve(part, _cylinder_y(hk / 2.0, y_arm + r, r), "OY")         # вертикальный корпус
    with part.sketch("YOZ") as sk:                                    # плечо вдоль +X
        sk.circle(0.0, -y_arm, r)                                     # на YOZ: x эскиза -Z, y эскиза -Y
    part.extrude(sk, l1, direction="reverse")
    with part.sketch("YOZ") as sk:                                    # канал под трубку до оси
        sk.circle(0.0, -y_arm, a)
    part.cut_extrude(sk, l1, direction="reverse")
    part.thread(th / 2.0, tl, start_near=(th / 2.0, -hk / 2.0 - tl, 0.0))


def _tee_male_check(dims, length):
    _male_check(dims, "тройник с резьбой")


def _tee_male_volume(dims, length):
    return _male_volume(dims, length, 2.0 * float(dims["L1"]), 16.0)


def _tee_male_build(part, dims, length):
    r, a = dims["D"] / 2.0, dims["t"] / 2.0
    s, hk, th, tl, l1 = dims["s"], dims["hk"], dims["th"], dims["tl"], dims["L1"]
    y_arm = _male_arm_y(dims)
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="middle")
    _revolve(part, _cylinder_y(-hk / 2.0 - tl, -hk / 2.0, th / 2.0), "OY")
    _revolve(part, _cylinder_y(hk / 2.0, y_arm + r, r), "OY")
    with part.sketch("YOZ") as sk:                                    # прогон x от -L1 до L1
        sk.circle(0.0, -y_arm, r)
    part.extrude(sk, 2.0 * l1, direction="middle")
    with part.sketch("YOZ") as sk:                                    # канал насквозь
        sk.circle(0.0, -y_arm, a)
    part.cut_extrude(sk, direction="both")
    part.thread(th / 2.0, tl, start_near=(th / 2.0, -hk / 2.0 - tl, 0.0))


# --- чертежи ------------------------------------------------------------------------------------------
def _metrics(dims: Mapping[str, float], lengths: tuple[float, ...]) -> tuple[float, float, float]:
    """Общий масштаб чертежа: зазор, высота текста, размер шрифта-подсказки."""
    big = max([dims["D"], *lengths] + [dims.get(k, 0.0) for k in ("s", "th")])
    return 0.08 * big, 0.015 * big + 0.4


def draw_elbow_union(dims: Mapping[str, float], length: float | None = None):
    """Угольник трубка-трубка: вид сбоку (оба плеча) с гнёздами."""
    t, D, big_l = dims["t"], dims["D"], dims["L"]
    r, a, e = D / 2.0, t / 2.0, _elbow_socket(dims)
    gap, text = _metrics(dims, (big_l,))
    prims: list = []
    prims += _poly([(-r, -big_l), (r, -big_l), (r, -r), (big_l, -r), (big_l, r), (-r, r)])
    prims += [Line(-a, r, -a, r - e, THIN), Line(a, r, a, r - e, THIN), Line(-a, r - e, a, r - e, THIN)]
    prims += [Line(big_l, -a, big_l - e, -a, THIN), Line(big_l, a, big_l - e, a, THIN),
              Line(big_l - e, -a, big_l - e, a, THIN)]
    _center_v(prims, 0.0, -big_l - gap * 0.6, r + gap * 0.6)
    _center_h(prims, -gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_h(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, r, r + gap * 1.6, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_h(prims, 0.0, big_l, -r, -r - gap, f"L {num(big_l)}", text)
    dim_v(prims, r - e, r, a, a + gap, f"ins {num(e)}", text)
    region = (-r - gap * 3.0, -big_l - gap * 3.0, big_l + gap * 3.0, r + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (оба плеча)", "слева"),))


def draw_tee_union(dims: Mapping[str, float], length: float | None = None):
    """Тройник трубка-трубка: вид сбоку, прогон и отвод с гнёздами."""
    t, D, big_l, l2 = dims["t"], dims["D"], dims["L"], _tee_l2(dims)
    t2, ins2 = _tee_outlets(dims)
    reducer = "t2" in dims or "ins2" in dims
    r, a, a2 = D / 2.0, t / 2.0, t2 / 2.0
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    branch_a, branch_e = (a2, e2) if reducer else (a, e)
    gap, text = _metrics(dims, (big_l, l2))
    prims: list = []
    prims += _poly([(-big_l, -r), (-r, -r), (-r, -l2), (r, -l2), (r, -r), (big_l, -r), (big_l, r), (-big_l, r)])
    prims += [Line(-big_l, -a, -big_l + e, -a, THIN), Line(-big_l, a, -big_l + e, a, THIN),
              Line(-big_l + e, -a, -big_l + e, a, THIN)]
    prims += [Line(big_l, -a, big_l - e, -a, THIN), Line(big_l, a, big_l - e, a, THIN),
              Line(big_l - e, -a, big_l - e, a, THIN)]
    prims += [Line(-branch_a, -l2, -branch_a, -l2 + branch_e, THIN),
              Line(branch_a, -l2, branch_a, -l2 + branch_e, THIN),
              Line(-branch_a, -l2 + branch_e, branch_a, -l2 + branch_e, THIN)]
    _center_v(prims, 0.0, -l2 - gap * 0.6, r + gap * 0.6)
    _center_h(prims, -big_l - gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_v(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -branch_a, branch_a, -l2, -l2 - gap,
          f"{'t2' if reducer else 't'} {num(t2 if reducer else t)}", text)
    dim_h(prims, 0.0, big_l, -r, -r - gap, f"L {num(big_l)}", text)
    dim_v(prims, -l2, 0.0, r, r + gap, f"L2 {num(l2)}", text)
    dim_v(prims, -l2, -l2 + branch_e, -branch_a, -branch_a - gap,
          f"{'ins2' if reducer else 'ins'} {num(e2 if reducer else e)}", text)
    if reducer:                                                # гнёзда прогона своим диаметром и глубиной
        dim_v(prims, -a, a, big_l, big_l + gap, f"t {num(t)}", text)
        dim_h(prims, big_l - e, big_l, -a, -a - gap, f"ins {num(e)}", text)
    region = (-big_l - gap * 3.0, -l2 - gap * 3.0, big_l + gap * 3.0, r + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (прогон и отвод)", "слева"),))


def draw_cross(dims: Mapping[str, float], length: float | None = None):
    """Крестовина: вид сбоку, четыре плеча с гнёздами."""
    t, D, big_l = dims["t"], dims["D"], dims["L"]
    r, a, e = D / 2.0, t / 2.0, _cross_socket(dims)
    gap, text = _metrics(dims, (big_l,))
    prims: list = []
    prims += _poly([(-r, -big_l), (r, -big_l), (r, -r), (big_l, -r), (big_l, r), (r, r),
                    (r, big_l), (-r, big_l), (-r, r), (-big_l, r), (-big_l, -r), (-r, -r)])
    for sign in (1.0, -1.0):
        prims += [Line(-a, sign * big_l, -a, sign * (big_l - e), THIN),
                  Line(a, sign * big_l, a, sign * (big_l - e), THIN),
                  Line(-a, sign * (big_l - e), a, sign * (big_l - e), THIN)]
        prims += [Line(sign * big_l, -a, sign * (big_l - e), -a, THIN),
                  Line(sign * big_l, a, sign * (big_l - e), a, THIN),
                  Line(sign * (big_l - e), -a, sign * (big_l - e), a, THIN)]
    _center_v(prims, 0.0, -big_l - gap * 0.6, big_l + gap * 0.6)
    _center_h(prims, -big_l - gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_h(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, big_l, big_l + gap, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_h(prims, 0.0, big_l, -big_l, -big_l - gap, f"L {num(big_l)}", text)
    dim_v(prims, big_l - e, big_l, -a, -a - gap, f"ins {num(e)}", text)
    region = (-big_l - gap * 3.0, -big_l - gap * 3.0, big_l + gap * 3.0, big_l + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (четыре плеча)", "слева"),))


def _male_prims(dims: Mapping[str, float], tee: bool) -> tuple[list, float, float, float, float]:
    """Контур сбоку с шестигранником, резьбой и плечом (плечо вдоль X); общие размеры."""
    t, D = dims["t"], dims["D"]
    s, hk, th, tl, l1 = dims["s"], dims["hk"], dims["th"], dims["tl"], dims["L1"]
    r, a, y_arm = D / 2.0, t / 2.0, _male_arm_y(dims)
    y0, y1 = -hk / 2.0 - tl, -hk / 2.0
    prims: list = [Line(-th * 0.4, y0, -th * 0.4, y1, THIN), Line(th * 0.4, y0, th * 0.4, y1, THIN)]
    half_hk = hk / 2.0
    if tee:
        outline = [(-th / 2.0, y0), (th / 2.0, y0), (th / 2.0, y1), (s / 2.0, y1), (s / 2.0, half_hk),
                   (r, half_hk), (r, y_arm - r), (l1, y_arm - r), (l1, y_arm + r), (-l1, y_arm + r),
                   (-l1, y_arm - r), (-r, y_arm - r), (-r, half_hk), (-s / 2.0, half_hk), (-s / 2.0, y1),
                   (-th / 2.0, y1)]
    else:
        outline = [(-th / 2.0, y0), (th / 2.0, y0), (th / 2.0, y1), (s / 2.0, y1), (s / 2.0, half_hk),
                   (r, half_hk), (r, y_arm - r), (l1, y_arm - r), (l1, y_arm + r), (r, y_arm + r),
                   (-r, y_arm + r), (-r, half_hk), (-s / 2.0, half_hk), (-s / 2.0, y1), (-th / 2.0, y1)]
    prims += _poly(outline)
    left = -l1 if tee else -max(r, s / 2.0, th / 2.0)
    right = l1
    x0 = left if tee else 0.0
    prims += [Line(x0, y_arm - a, l1, y_arm - a, HIDDEN), Line(x0, y_arm + a, l1, y_arm + a, HIDDEN)]
    vertical = y_arm + r - y0
    horizontal = right - left
    _center_v(prims, 0.0, y0 - 0.15 * vertical, y_arm + r + 0.15 * vertical)
    _center_h(prims, left - 0.15 * horizontal, right + 0.15 * horizontal, y_arm)
    return prims, r, a, y_arm, y0


def _draw_male(dims: Mapping[str, float], tee: bool, caption: str):
    t, D, s, hk, th, tl, l1 = (dims[k] for k in ("t", "D", "s", "hk", "th", "tl", "L1"))
    l2 = dims["L2"]
    prims, r, a, y_arm, y0 = _male_prims(dims, tee)
    gap, text = _metrics(dims, (l1, l2))
    dim_h(prims, -r, r, y_arm + r, y_arm + r + gap, f"D {num(D)}", text)
    dim_v(prims, y_arm - a, y_arm + a, l1, l1 + gap, f"t {num(t)}", text)
    dim_h(prims, 0.0, l1, y_arm - r, y_arm - r - gap, f"L1 {num(l1)}", text)
    dim_v(prims, y0, y_arm, -r, -r - gap, f"L2 {num(l2)}", text)
    dim_h(prims, -th / 2.0, th / 2.0, y0, y0 - gap, f"th {num(th)}", text)
    dim_v(prims, y0, -hk / 2.0, -th / 2.0, -th / 2.0 - gap, f"tl {num(tl)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, -hk / 2.0, -hk / 2.0 - gap, f"s {num(s)}", text)
    dim_v(prims, -hk / 2.0, hk / 2.0, s / 2.0, s / 2.0 + gap, f"hk {num(hk)}", text)
    left = -l1 if tee else -max(r, s / 2.0, th / 2.0)
    region = (left - gap * 3.0, y0 - gap * 3.0, l1 + gap * 3.0, y_arm + r + gap * 3.0)
    return _finish(prims, [region], ((caption, "слева"),))


def draw_elbow_male(dims: Mapping[str, float], length: float | None = None):
    """Угольник с наружной резьбой: вид сбоку (резьба, шестигранник, трубное плечо)."""
    return _draw_male(dims, False, "Вид сбоку")


def draw_tee_male(dims: Mapping[str, float], length: float | None = None):
    """Тройник с наружной резьбой: вид сбоку, оба конца прогона и отвод."""
    return _draw_male(dims, True, "Вид сбоку (оба конца прогона)")


# --- словари для ядра мода -----------------------------------------------------------------------------
# Допуск сверки объёма 2e-3: встроенный расчёт массы КОМПАС на пересечении двух цилиндров одного диаметра (тело Штейнмеца)
# даёт объём больше точного на ~0,3 % объёма пересечения (живой v25, 04.12.2026: угольник 6 мм +1,6 мм³ при 4061 мм³,
# крестовина +5,9 мм³ при 6991 мм³; ошибка всегда положительна и растёт с числом пересечений), формулы подтверждены
# независимым расчётом Монте-Карло в tests/test_shape_fit_branch.py. Грубые ошибки (нет гнезда, ~7 %) допуск ловит.
_TOL = 2e-3

SHAPES: dict[str, Shape] = {
    ELBOW_UNION: Shape(ELBOW_UNION, "Угольник трубка-трубка (цанговый)",
                       ("t", "D", "ins", "L"), False, "", _elbow_union_check, _elbow_union_volume,
                       _elbow_union_build, volume_tol=_TOL),
    TEE_UNION: Shape(TEE_UNION, "Тройник трубка-трубка (цанговый)",
                     ("t", "D", "ins", "L"), False, "", _tee_union_check, _tee_union_volume, _tee_union_build, volume_tol=_TOL),
    CROSS: Shape(CROSS, "Крестовина трубка-трубка (цанговая)",
                 ("t", "D", "ins", "L"), False, "", _cross_check, _cross_volume, _cross_build, volume_tol=_TOL),
    ELBOW_MALE: Shape(ELBOW_MALE, "Угольник с наружной резьбой (цанговый)",
                      ("t", "D", "L1", "L2", "th", "tl", "s", "hk"), False, "external",
                      _elbow_male_check, _elbow_male_volume, _elbow_male_build, volume_tol=_TOL),
    TEE_MALE: Shape(TEE_MALE, "Тройник с наружной резьбой (цанговый)",
                    ("t", "D", "L1", "L2", "th", "tl", "s", "hk"), False, "external",
                    _tee_male_check, _tee_male_volume, _tee_male_build, volume_tol=_TOL),
}
DRAWERS = {
    ELBOW_UNION: draw_elbow_union,
    TEE_UNION: draw_tee_union,
    CROSS: draw_cross,
    ELBOW_MALE: draw_elbow_male,
    TEE_MALE: draw_tee_male,
}
LEGENDS = {
    ELBOW_UNION: [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда под трубку", "ins"),
        ("L", "плечо от оси до торца", "L"),
    ],
    TEE_UNION: [
        ("t", "трубка прогона", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнёзд прогона", "ins"),
        ("L", "прогон от оси до торца", "L"),
        ("L2", "отвод от оси до торца", "L2"),
        ("t2", "трубка отвода", "t2"),
        ("ins2", "глубина гнезда отвода", "ins2"),
    ],
    CROSS: [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда под трубку", "ins"),
        ("L", "плечо от оси до торца", "L"),
    ],
    ELBOW_MALE: [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса", "D"),
        ("L1", "плечо от оси до торца", "L1"),
        ("L2", "от оси плеча до конца резьбы", "L2"),
        ("th", "наружный диаметр резьбы", "th"),
        ("tl", "длина резьбы", "tl"),
        ("s", "размер под ключ", "s"),
        ("hk", "высота шестигранника", "hk"),
    ],
    TEE_MALE: [
        ("t", "наружный диаметр трубки", "t"),
        ("D", "диаметр корпуса", "D"),
        ("L1", "прогон от оси до торца", "L1"),
        ("L2", "от оси плеча до конца резьбы", "L2"),
        ("th", "наружный диаметр резьбы", "th"),
        ("tl", "длина резьбы", "tl"),
        ("s", "размер под ключ", "s"),
        ("hk", "высота шестигранника", "hk"),
    ],
}

# drawing импортируется после словарей: shapes и drawing подгружают модули форм друг из друга, и такой порядок
# не оставляет этот модуль без DRAWERS/LEGENDS в момент, когда drawing обходит EXTRA_MODULES.
from .drawing import (HIDDEN, Line, THIN, _center_h, _center_v, _finish, _poly,  # noqa: E402
                      dim_h, dim_v, num)
