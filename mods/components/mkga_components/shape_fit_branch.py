"""Формы пневмофитингов (C07): угольники, тройники и крестовины push-in.

Контракт: fittings_contract.md и shape_contract.md. Корпус из цилиндров диаметра D, шестигранник под ключ s,
наружная резьба только условным изображением, гнёзда под трубку диаметром t. Пересечение двух цилиндров одного
радиуса r под 90° даёт тело Штейнмеца 16·r³/3 (половина 8·r³/3). Цанга, уплотнения и скругления не строятся.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shape_fit_common import (build_port, cylinder, draw_ring, paint, port_check, profile_volume, revolve, ring,
                               ring_volume)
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
# Вертикальное плечо y ∈ [-L, 0], горизонтальное x ∈ [0, L], в углу шар радиуса r (скруглённый угол, как у
# литого корпуса). Объём объединения: V(плечо Y) + V(плечо X) + π·r³/3 - 4·r³/3 (четверть тела Штейнмеца 4r³/3,
# полушария шара внутри плеч, четверть шара в обоих плечах), если прямые участки плеч длиннее r.
def _sphere(part, cy: float, r: float) -> None:
    """Шар радиуса r с центром (0, cy, 0): вращение полукруга вокруг OY."""
    with part.sketch("XOY") as sk:
        sk.arc(0.0, cy, r, -90.0, 90.0)
        sk.line(0.0, cy + r, 0.0, cy - r)
    part.revolve(sk, axis="OY")


def _corner_volume(r: float) -> float:
    """Добавка шара в углу двух плеч минус их пересечение: π·r³/3 - 4·r³/3."""
    return math.pi * r ** 3 / 3.0 - 4.0 * r ** 3 / 3.0


def _elbow_union_parts(dims):
    g = ring(dims["D"], dims["t"])
    big_l = dims["L"]
    vertical = cylinder(-(big_l - g.hr), 0.0, g.r, g.c, 0.0)
    horizontal = cylinder(0.0, big_l - g.hr, g.r, 0.0, g.c)
    return g, vertical, horizontal


def _elbow_union_check(dims, length):
    _union_check(dims, "угольник", ("L",))
    port_check(dims, _elbow_socket(dims), dims["L"] - dims["D"] / 2.0, "угольник")


def _elbow_union_volume(dims, length):
    g, vertical, horizontal = _elbow_union_parts(dims)
    e = _elbow_socket(dims)
    return (profile_volume(vertical) + profile_volume(horizontal) + _corner_volume(g.r)
            + 2.0 * ring_volume(g) - 2.0 * math.pi * g.a * g.a * e)


def _elbow_union_build(part, dims, length):
    g, vertical, horizontal = _elbow_union_parts(dims)
    e, big_l = _elbow_socket(dims), dims["L"]
    paint(part, "body")
    revolve(part, vertical, "OY")                                    # вертикальное плечо
    revolve(part, horizontal, "OX")                                  # горизонтальное плечо
    _sphere(part, 0.0, g.r)                                          # скруглённый угол
    build_port(part, g, "OY", -big_l, -1.0, e)                       # кольцо и гнездо снизу
    build_port(part, g, "OX", big_l, 1.0, e)                         # кольцо и гнездо с торца


# --- тройник трубка-трубка -----------------------------------------------------------------------------
def _tee_union_parts(dims):
    t2, _ins2 = _tee_outlets(dims)
    g, gb = ring(dims["D"], dims["t"]), ring(dims["D"], t2)
    big_l, l2 = dims["L"], _tee_l2(dims)
    run = cylinder(-(big_l - g.hr), big_l - g.hr, g.r, g.c, g.c)
    branch = cylinder(-(l2 - gb.hr), 0.0, g.r, g.c, 0.0)
    return g, gb, run, branch


def _tee_union_check(dims, length):
    _union_check(dims, "тройник", ("L",))
    _optional_positive(dims, ("t2", "ins2"))
    t2, _ins2 = _tee_outlets(dims)
    if t2 >= dims["D"]:
        raise ShapeError("тройник: диаметр гнезда отвода t2 должен быть меньше диаметра корпуса D")
    if _tee_l2(dims) <= t2:
        raise ShapeError("тройник: длина отвода L2 должна быть больше диаметра гнезда t2")
    r = dims["D"] / 2.0
    port_check(dims, _tee_socket(dims), dims["L"] - r, "тройник")
    port_check(dict(dims, t=t2), _tee_branch_socket(dims), _tee_l2(dims) - r, "тройник (отвод)")


def _tee_union_volume(dims, length):
    g, gb, run, branch = _tee_union_parts(dims)
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    return (profile_volume(run) + profile_volume(branch) - 8.0 * g.r ** 3 / 3.0
            + 2.0 * ring_volume(g) + ring_volume(gb)
            - 2.0 * math.pi * g.a * g.a * e - math.pi * gb.a * gb.a * e2)


def _tee_union_build(part, dims, length):
    g, gb, run, branch = _tee_union_parts(dims)
    big_l, l2 = dims["L"], _tee_l2(dims)
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    paint(part, "body")
    revolve(part, run, "OX")                                         # прогон
    revolve(part, branch, "OY")                                      # отвод
    build_port(part, g, "OX", -big_l, -1.0, e)
    build_port(part, g, "OX", big_l, 1.0, e)
    build_port(part, gb, "OY", -l2, -1.0, e2)                        # кольцо и гнездо отвода


# --- крестовина ---------------------------------------------------------------------------------------
def _cross_parts(dims):
    g = ring(dims["D"], dims["t"])
    run = cylinder(-(dims["L"] - g.hr), dims["L"] - g.hr, g.r, g.c, g.c)
    return g, run


def _cross_check(dims, length):
    _union_check(dims, "крестовина", ("L",))
    port_check(dims, _cross_socket(dims), dims["L"] - dims["D"] / 2.0, "крестовина")


def _cross_volume(dims, length):
    g, run = _cross_parts(dims)
    e = _cross_socket(dims)
    return (2.0 * profile_volume(run) - 16.0 * g.r ** 3 / 3.0
            + 4.0 * ring_volume(g) - 4.0 * math.pi * g.a * g.a * e)


def _cross_build(part, dims, length):
    g, run = _cross_parts(dims)
    e, big_l = _cross_socket(dims), dims["L"]
    paint(part, "body")
    revolve(part, run, "OX")
    revolve(part, run, "OY")
    for axis in ("OX", "OY"):
        for sign in (-1.0, 1.0):
            build_port(part, g, axis, sign * big_l, sign, e)


# --- угольник и тройник с наружной резьбой -------------------------------------------------------------
# Плечо лежит не на оси детали (на высоте yA), поэтому строится выдавливанием эскиза на YOZ от x = 0: кольцо у
# дальнего торца получается только ступенькой (корпус r до L1 - hr, дальше кольцо rl), без шейки и фаски.
def _male_common_volume(dims) -> float:
    r = dims["D"] / 2.0
    return (hexagon_area(dims["s"]) * dims["hk"]
            + math.pi * (dims["th"] / 2.0) ** 2 * dims["tl"]
            + math.pi * r * r * (_male_arm_y(dims) - dims["hk"] / 2.0))   # вертикальный корпус до оси плеча


def _male_build_base(part, dims) -> None:
    r = dims["D"] / 2.0
    s, hk, th, tl = dims["s"], dims["hk"], dims["th"], dims["tl"]
    paint(part, "brass")
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="middle")                          # шестигранник
    _revolve(part, _cylinder_y(-hk / 2.0 - tl, -hk / 2.0, th / 2.0), "OY")   # резьбовой цилиндр
    paint(part, "body")
    _revolve(part, _cylinder_y(hk / 2.0, _male_arm_y(dims), r), "OY")   # вертикальный корпус до оси плеча


def _male_arm(part, dims, depth: float, direction: str, cut_direction: str, through: bool) -> None:
    """Плечо (или прогон) вдоль X на высоте yA: корпус r, кольцо rl ступенькой у торца, канал под трубку."""
    g, y_arm = ring(dims["D"], dims["t"]), _male_arm_y(dims)
    with part.sketch("YOZ") as sk:                                    # на YOZ: x эскиза -Z, y эскиза -Y
        sk.circle(0.0, -y_arm, g.r)
    part.extrude(sk, depth - (2.0 if through else 1.0) * g.hr, direction=direction)
    paint(part, "ring")
    with part.sketch("YOZ") as sk:
        sk.circle(0.0, -y_arm, g.rl)
    part.extrude(sk, depth, direction=direction)
    paint(part, "body")
    with part.sketch("YOZ") as sk:                                    # канал под трубку
        sk.circle(0.0, -y_arm, g.a)
    if through:
        part.cut_extrude(sk, direction="both")
    else:
        part.cut_extrude(sk, depth, direction=cut_direction)


def _male_port_check(dims, what):
    g = ring(dims["D"], dims["t"])
    if dims["L1"] - dims["D"] / 2.0 <= g.hr:
        raise ShapeError(f"{what}: плечо слишком короткое для кольца цанги (L1 - D/2 > {g.hr:.2f} мм)")


def _elbow_male_check(dims, length):
    _male_check(dims, "угольник с резьбой")
    _male_port_check(dims, "угольник с резьбой")


def _elbow_male_volume(dims, length):
    g, l1 = ring(dims["D"], dims["t"]), dims["L1"]
    return (_male_common_volume(dims) + math.pi * g.r ** 2 * (l1 - g.hr) + math.pi * g.rl ** 2 * g.hr
            + _corner_volume(g.r) - math.pi * g.a ** 2 * l1)


def _elbow_male_build(part, dims, length):
    th, hk, tl = dims["th"], dims["hk"], dims["tl"]
    _male_build_base(part, dims)
    _sphere(part, _male_arm_y(dims), dims["D"] / 2.0)                 # скруглённый верх корпуса
    _male_arm(part, dims, dims["L1"], "reverse", "reverse", False)    # плечо вдоль +X (нормаль YOZ это -X)
    part.thread(th / 2.0, tl, start_near=(th / 2.0, -hk / 2.0 - tl, 0.0))


def _tee_male_check(dims, length):
    _male_check(dims, "тройник с резьбой")
    _male_port_check(dims, "тройник с резьбой")


def _tee_male_volume(dims, length):
    g, l1 = ring(dims["D"], dims["t"]), dims["L1"]
    return (_male_common_volume(dims) + math.pi * g.r ** 2 * 2.0 * (l1 - g.hr) + 2.0 * math.pi * g.rl ** 2 * g.hr
            - 8.0 * g.r ** 3 / 3.0 - math.pi * g.a ** 2 * 2.0 * l1)


def _tee_male_build(part, dims, length):
    th, hk, tl = dims["th"], dims["hk"], dims["tl"]
    _male_build_base(part, dims)
    _male_arm(part, dims, 2.0 * dims["L1"], "middle", "both", True)   # прогон x от -L1 до L1
    part.thread(th / 2.0, tl, start_near=(th / 2.0, -hk / 2.0 - tl, 0.0))


# --- чертежи ------------------------------------------------------------------------------------------
def _metrics(dims: Mapping[str, float], lengths: tuple[float, ...]) -> tuple[float, float, float]:
    """Общий масштаб чертежа: зазор, высота текста, размер шрифта-подсказки."""
    big = max([dims["D"], *lengths] + [dims.get(k, 0.0) for k in ("s", "th")])
    return 0.08 * big, 0.015 * big + 0.4


def _socket(prims, a: float, face: float, depth: float, sign: float, horizontal: bool) -> None:
    bottom = face - sign * depth
    lines = [(-a, face, -a, bottom), (a, face, a, bottom), (-a, bottom, a, bottom)]
    for x1, y1, x2, y2 in lines:
        prims.append(Line(y1, x1, y2, x2, THIN) if horizontal else Line(x1, y1, x2, y2, THIN))


def _arc_pts(cx: float, cy: float, r: float, a0: float, a1: float, steps: int = 24):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


def draw_elbow_union(dims: Mapping[str, float], length: float | None = None):
    """Угольник трубка-трубка: вид сбоку (оба плеча, скруглённый угол, кольца цанги)."""
    t, D, big_l = dims["t"], dims["D"], dims["L"]
    g, e = ring(D, t), _elbow_socket(dims)
    r, a, c, end = g.r, g.a, g.c, big_l - g.hr
    gap, text = _metrics(dims, (big_l,))
    prims: list = []
    outline = [(-r, -end + c), (-r + c, -end), (r - c, -end), (r, -end + c), (r, -r), (end - c, -r), (end, -r + c),
               (end, r - c), (end - c, r), (0.0, r)] + _arc_pts(0.0, 0.0, r, 90.0, 180.0)[1:-1]
    prims += _poly(outline)
    draw_ring(prims, g, -big_l, -1.0)
    draw_ring(prims, g, big_l, 1.0, horizontal=True)
    _socket(prims, a, -big_l, e, -1.0, False)
    _socket(prims, a, big_l, e, 1.0, True)
    _center_v(prims, 0.0, -big_l - gap * 0.6, r + gap * 0.6)
    _center_h(prims, -r - gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_h(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, -big_l, -big_l - gap * 1.6, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_h(prims, 0.0, big_l, r, r + gap, f"L {num(big_l)}", text)
    dim_v(prims, -big_l, -big_l + e, a, a + gap, f"ins {num(e)}", text)
    region = (-r - gap * 3.0, -big_l - gap * 3.0, big_l + gap * 3.0, r + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (оба плеча)", "слева"), ("Кольца цанги условно", "справа")))


def draw_tee_union(dims: Mapping[str, float], length: float | None = None):
    """Тройник трубка-трубка: вид сбоку, прогон и отвод с кольцами цанги и гнёздами."""
    t, D, big_l, l2 = dims["t"], dims["D"], dims["L"], _tee_l2(dims)
    t2, _ins2 = _tee_outlets(dims)
    reducer = "t2" in dims or "ins2" in dims
    g, gb = ring(D, t), ring(D, t2)
    r, c = g.r, g.c
    e, e2 = _tee_socket(dims), _tee_branch_socket(dims)
    end, end2 = big_l - g.hr, l2 - gb.hr
    gap, text = _metrics(dims, (big_l, l2))
    prims: list = []
    prims += _poly([(-end, -r + c), (-end + c, -r), (-r, -r), (-r, -end2 + c), (-r + c, -end2), (r - c, -end2),
                    (r, -end2 + c), (r, -r), (end - c, -r), (end, -r + c), (end, r - c), (end - c, r),
                    (-end + c, r), (-end, r - c)])
    draw_ring(prims, g, -big_l, -1.0, horizontal=True)
    draw_ring(prims, g, big_l, 1.0, horizontal=True)
    draw_ring(prims, gb, -l2, -1.0)
    _socket(prims, g.a, -big_l, e, -1.0, True)
    _socket(prims, g.a, big_l, e, 1.0, True)
    _socket(prims, gb.a, -l2, e2, -1.0, False)
    _center_v(prims, 0.0, -l2 - gap * 0.6, r + gap * 0.6)
    _center_h(prims, -big_l - gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_v(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -gb.a, gb.a, -l2, -l2 - gap, f"{'t2' if reducer else 't'} {num(t2 if reducer else t)}", text)
    dim_h(prims, 0.0, big_l, r, r + gap, f"L {num(big_l)}", text)
    dim_v(prims, -l2, 0.0, r, r + gap, f"L2 {num(l2)}", text)
    dim_v(prims, -l2, -l2 + e2, -gb.a, -gb.a - gap, f"{'ins2' if reducer else 'ins'} {num(e2 if reducer else e)}",
          text)
    if reducer:                                                # гнёзда прогона своим диаметром и глубиной
        dim_v(prims, -g.a, g.a, big_l, big_l + gap, f"t {num(t)}", text)
        dim_h(prims, big_l - e, big_l, -g.a, -g.a - gap, f"ins {num(e)}", text)
    region = (-big_l - gap * 3.0, -l2 - gap * 3.0, big_l + gap * 3.0, r + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (прогон и отвод)", "слева"), ("Кольца цанги условно", "справа")))


def draw_cross(dims: Mapping[str, float], length: float | None = None):
    """Крестовина: вид сбоку, четыре плеча с кольцами цанги и гнёздами."""
    t, D, big_l = dims["t"], dims["D"], dims["L"]
    g, e = ring(D, t), _cross_socket(dims)
    r, a, c, end = g.r, g.a, g.c, big_l - g.hr
    gap, text = _metrics(dims, (big_l,))
    quarter = [(r, -end + c), (r, -r), (end - c, -r), (end, -r + c)]
    pts: list = []
    for k in range(4):                                         # поворот четверти контура на 90°
        for x, y in quarter:
            for _ in range(k):
                x, y = -y, x
            pts.append((x, y))
    prims: list = _poly(pts)
    for sign in (1.0, -1.0):
        draw_ring(prims, g, sign * big_l, sign)
        draw_ring(prims, g, sign * big_l, sign, horizontal=True)
        _socket(prims, a, sign * big_l, e, sign, False)
        _socket(prims, a, sign * big_l, e, sign, True)
    _center_v(prims, 0.0, -big_l - gap * 0.6, big_l + gap * 0.6)
    _center_h(prims, -big_l - gap * 0.6, big_l + gap * 0.6, 0.0)
    dim_h(prims, -r, r, -big_l / 2.0, -big_l / 2.0 - gap, f"D {num(D)}", text)
    dim_h(prims, -a, a, big_l, big_l + gap, f"t {num(t)}", text)
    dim_v(prims, -big_l, 0.0, -r, -r - gap, f"L {num(big_l)}", text)
    dim_h(prims, 0.0, big_l, -big_l, -big_l - gap, f"L {num(big_l)}", text)
    dim_v(prims, big_l - e, big_l, -a, -a - gap, f"ins {num(e)}", text)
    region = (-big_l - gap * 3.0, -big_l - gap * 3.0, big_l + gap * 3.0, big_l + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку (четыре плеча)", "слева"), ("Кольца цанги условно", "справа")))


def _male_prims(dims: Mapping[str, float], tee: bool) -> tuple[list, float, float, float, float]:
    """Контур сбоку с шестигранником, резьбой и плечом (плечо вдоль X); общие размеры."""
    t, D = dims["t"], dims["D"]
    s, hk, th, tl, l1 = dims["s"], dims["hk"], dims["th"], dims["tl"], dims["L1"]
    g = ring(D, t)
    r, a, y_arm = g.r, g.a, _male_arm_y(dims)
    end = l1 - g.hr
    y0, y1 = -hk / 2.0 - tl, -hk / 2.0
    prims: list = [Line(-th * 0.4, y0, -th * 0.4, y1, THIN), Line(th * 0.4, y0, th * 0.4, y1, THIN)]
    half_hk = hk / 2.0
    base = [(-th / 2.0, y0), (th / 2.0, y0), (th / 2.0, y1), (s / 2.0, y1), (s / 2.0, half_hk), (r, half_hk),
            (r, y_arm - r), (end, y_arm - r), (end, y_arm + r)]
    if tee:
        outline = base + [(-end, y_arm + r), (-end, y_arm - r), (-r, y_arm - r)]
    else:
        outline = base + [(0.0, y_arm + r)] + _arc_pts(0.0, y_arm, r, 90.0, 180.0)[1:]
    outline += [(-r, half_hk), (-s / 2.0, half_hk), (-s / 2.0, y1), (-th / 2.0, y1)]
    prims += _poly(outline)
    for sign in ((1.0, -1.0) if tee else (1.0,)):              # кольцо ступенькой у торца
        x0, x1 = sign * end, sign * l1
        prims += _poly([(x0, y_arm - g.rl), (x1, y_arm - g.rl), (x1, y_arm + g.rl), (x0, y_arm + g.rl)])
    x0 = -l1 if tee else 0.0
    prims += [Line(x0, y_arm - a, l1, y_arm - a, HIDDEN), Line(x0, y_arm + a, l1, y_arm + a, HIDDEN)]
    left = -l1 if tee else -max(r, s / 2.0, th / 2.0)
    vertical = y_arm + r - y0
    horizontal = l1 - left
    _center_v(prims, 0.0, y0 - 0.15 * vertical, y_arm + r + 0.15 * vertical)
    _center_h(prims, left - 0.15 * horizontal, l1 + 0.15 * horizontal, y_arm)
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
