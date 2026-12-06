"""Формы пневмофитингов C07 (0.16.0): прямой и угловой с внутренней резьбой (PCF, PLF) и гребёнка (PKG).

Контракт: fittings_contract.md (раздел «Формы 0.16.0») и shape_contract.md. Кольцо цанги и фаска по общему правилу
shape_fit_common.py. Внутренняя резьба: отверстие диаметром dh (внутренний диаметр резьбы) на глубину fl от нижнего
торца с условным изображением резьбы. Объём считается точно по построению.
"""

from __future__ import annotations

import math
from typing import Mapping

from .shape_fit_common import (body_outline, build_port, cylinder, draw_ring, pair_area, paint, port_check,
                               profile_volume, revolve, ring, ring_volume)
from .shapes import Shape, ShapeError, _need, _positive, _revolve_profile, hexagon_area


def _hole(part, dh: float, fl: float) -> None:
    """Резьбовое отверстие снизу (от y = 0 вверх на fl)."""
    _revolve_profile(part, [(0.0, -1.0), (dh / 2.0, -1.0), (dh / 2.0, fl), (0.0, fl)], cut=True)


def _hex_base(part, s: float, hk: float) -> None:
    """Шестигранник y от 0 до hk (эскиз на XOZ, выдавливание по нормали +Y)."""
    paint(part, "brass")
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, hk, direction="normal")


# --- прямой с внутренней резьбой (PCF) ------------------------------------------------------------------
# Шестигранник s y ∈ [0, hk], корпус D y ∈ [hk, L - hr] с фаской сверху, кольцо цанги у торца y = L, гнездо t
# сверху на ins (может заходить в шестигранник), резьбовое отверстие dh снизу на fl, канал c между ними.
FEMALE_KEYS = ("t", "D", "ins", "L", "s", "hk", "dh", "fl", "c")


def _female_body(dims):
    g = ring(dims["D"], dims["t"])
    return cylinder(dims["hk"], dims["L"] - g.hr, g.r, 0.0, g.c)


def _female_check(dims, length):
    what = "прямой фитинг с внутренней резьбой"
    _need(dims, FEMALE_KEYS, what)
    _positive(dims, FEMALE_KEYS)
    if dims["t"] >= dims["D"] or dims["t"] >= dims["s"]:
        raise ShapeError(f"{what}: диаметр гнезда t должен быть меньше диаметра корпуса D и размера под ключ s")
    if dims["dh"] >= dims["s"]:
        raise ShapeError(f"{what}: резьбовое отверстие dh должно помещаться в шестигранник (dh < s)")
    if dims["fl"] > dims["hk"] and dims["dh"] >= dims["D"]:
        raise ShapeError(f"{what}: отверстие глубже шестигранника должно помещаться в корпус (dh < D)")
    if dims["c"] >= dims["t"] or dims["c"] >= dims["dh"]:
        raise ShapeError(f"{what}: канал c должен быть меньше гнезда t и отверстия dh")
    if dims["ins"] + dims["fl"] >= dims["L"]:
        raise ShapeError(f"{what}: гнездо и резьбовое отверстие не должны встречаться: ins + fl < L")
    port_check(dims, dims["ins"], dims["L"] - dims["hk"], what)


def _female_volume(dims, length):
    g = ring(dims["D"], dims["t"])
    big_l, ins, fl = dims["L"], dims["ins"], dims["fl"]
    return (hexagon_area(dims["s"]) * dims["hk"] + profile_volume(_female_body(dims)) + ring_volume(g)
            - math.pi * g.a ** 2 * ins - math.pi * (dims["dh"] / 2.0) ** 2 * fl
            - math.pi * (dims["c"] / 2.0) ** 2 * (big_l - ins - fl))


def _female_build(part, dims, length):
    g, big_l = ring(dims["D"], dims["t"]), dims["L"]
    _hex_base(part, dims["s"], dims["hk"])
    paint(part, "body")
    revolve(part, _female_body(dims), "OY")                        # корпус над шестигранником
    build_port(part, g, "OY", big_l, 1.0, dims["ins"])             # кольцо цанги и гнездо сверху
    _hole(part, dims["dh"], dims["fl"])                            # резьбовое отверстие снизу
    rc = dims["c"] / 2.0
    _revolve_profile(part, [(0.0, dims["fl"] - 0.5), (rc, dims["fl"] - 0.5), (rc, big_l - dims["ins"] + 0.5),
                            (0.0, big_l - dims["ins"] + 0.5)], cut=True)   # канал (заходит в гнездо и отверстие)
    part.thread(dims["dh"] / 2.0)                                  # внутренняя резьба


# --- угольник с внутренней резьбой (PLF) ----------------------------------------------------------------
# Шестигранник s y ∈ [0, hk] с резьбовым отверстием dh на fl снизу, вертикальный корпус D y ∈ [hk, L2], шар радиуса
# r в точке (0, L2) (скруглённый верх), плечо D вдоль +X на высоте L2 до x = L1 с кольцом ступенькой у торца,
# канал под трубку t от x = 0 до L1 (как у угольника с наружной резьбой).
ELBOW_KEYS = ("t", "D", "L1", "L2", "s", "hk", "dh", "fl")


def _elbow_check(dims, length):
    what = "угольник с внутренней резьбой"
    _need(dims, ELBOW_KEYS, what)
    _positive(dims, ELBOW_KEYS)
    r = dims["D"] / 2.0
    if dims["t"] >= dims["D"]:
        raise ShapeError(f"{what}: диаметр трубки t должен быть меньше диаметра корпуса D")
    if dims["dh"] >= dims["s"]:
        raise ShapeError(f"{what}: резьбовое отверстие dh должно помещаться в шестигранник (dh < s)")
    if dims["hk"] > dims["L2"] - r:
        raise ShapeError(f"{what}: шестигранник не должен заходить в плечо (hk ≤ L2 - D/2)")
    if dims["fl"] >= dims["L2"] - r:
        raise ShapeError(f"{what}: резьбовое отверстие не должно доходить до плеча (fl < L2 - D/2)")
    if dims["fl"] > dims["hk"] and dims["dh"] >= dims["D"]:
        raise ShapeError(f"{what}: отверстие глубже шестигранника должно помещаться в корпус (dh < D)")
    g = ring(dims["D"], dims["t"])
    if dims["L1"] - r <= g.hr:
        raise ShapeError(f"{what}: плечо слишком короткое для кольца цанги (L1 - D/2 > {g.hr:.2f} мм)")


def _elbow_volume(dims, length):
    g, l1, l2 = ring(dims["D"], dims["t"]), dims["L1"], dims["L2"]
    r = g.r
    return (hexagon_area(dims["s"]) * dims["hk"] - math.pi * (dims["dh"] / 2.0) ** 2 * dims["fl"]
            + math.pi * r * r * (l2 - dims["hk"])                       # вертикальный корпус до оси плеча
            + math.pi * r * r * (l1 - g.hr) + math.pi * g.rl ** 2 * g.hr  # плечо и кольцо
            + math.pi * r ** 3 / 3.0 - 4.0 * r ** 3 / 3.0                  # шар в углу минус пересечение плеч
            - math.pi * g.a ** 2 * l1)                                     # канал под трубку


def _elbow_build(part, dims, length):
    from .shape_fit_branch import _sphere
    g, l1, l2 = ring(dims["D"], dims["t"]), dims["L1"], dims["L2"]
    _hex_base(part, dims["s"], dims["hk"])
    paint(part, "body")
    _revolve_profile(part, [(0.0, dims["hk"]), (g.r, dims["hk"]), (g.r, l2), (0.0, l2)])   # вертикальный корпус
    _sphere(part, l2, g.r)                                         # скруглённый верх
    with part.sketch("YOZ") as sk:                                 # плечо вдоль +X (на YOZ: y эскиза это -Y)
        sk.circle(0.0, -l2, g.r)
    part.extrude(sk, l1 - g.hr, direction="reverse")
    paint(part, "ring")
    with part.sketch("YOZ") as sk:                                 # кольцо цанги ступенькой у торца
        sk.circle(0.0, -l2, g.rl)
    part.extrude(sk, l1, direction="reverse")
    paint(part, "body")
    with part.sketch("YOZ") as sk:                                 # канал под трубку до оси
        sk.circle(0.0, -l2, g.a)
    part.cut_extrude(sk, l1, direction="reverse")
    _hole(part, dims["dh"], dims["fl"])
    part.thread(dims["dh"] / 2.0)


# --- гребёнка (PKG): прогон и три отвода в одну сторону --------------------------------------------------
# Прогон t вдоль X на высоте y = -h (ось), от x = -L до L: корпус D, у торцов кольцо ступенькой, канал t насквозь.
# Блок w × D × D вокруг середины прогона. Три отвода D2 с осями x = -p, 0, p от прогона до y = 0, торцы в плоскости
# XOZ: кольца с шейкой и буртиком (как у выходов Y-соединителя), гнёзда t2 на ins2.
MANIFOLD_KEYS = ("t", "t2", "D", "D2", "L", "h", "p", "w", "ins2")


def _manifold_check(dims, length):
    what = "гребёнка"
    _need(dims, MANIFOLD_KEYS, what)
    _positive(dims, MANIFOLD_KEYS)
    r, r2, a = dims["D"] / 2.0, dims["D2"] / 2.0, dims["t"] / 2.0
    if dims["t"] >= dims["D"] or dims["t2"] >= dims["D2"]:
        raise ShapeError(f"{what}: трубки t и t2 должны быть меньше диаметров корпуса D и D2")
    if dims["D2"] > dims["D"]:
        raise ShapeError(f"{what}: отводы D2 не толще прогона D (блок толщиной D)")
    if dims["p"] < r2 or 2.0 * dims["p"] + dims["D2"] > dims["w"]:
        raise ShapeError(f"{what}: отводы должны помещаться на блоке: p ≥ D2/2 и 2p + D2 ≤ w")
    if dims["p"] <= dims["t2"]:
        raise ShapeError(f"{what}: гнёзда отводов не должны касаться: p > t2")
    if dims["w"] / 2.0 >= dims["L"]:
        raise ShapeError(f"{what}: блок должен быть короче прогона: w < 2L")
    g, g2 = ring(dims["D"], dims["t"]), ring(dims["D2"], dims["t2"])
    if dims["L"] - dims["w"] / 2.0 <= g.hr:
        raise ShapeError(f"{what}: концы прогона слишком короткие для кольца цанги")
    if dims["h"] - r <= g2.hr:
        raise ShapeError(f"{what}: отводы слишком короткие над блоком для кольца цанги (h - D/2 > {g2.hr:.2f} мм)")
    if dims["ins2"] <= g2.hr or dims["ins2"] >= dims["h"] - a:
        raise ShapeError(f"{what}: глубина гнёзд отводов ins2 больше выступа кольца и меньше h - t/2 (до канала)")


def _three(area_fn, radius: float, p: float) -> float:
    """Площадь объединения трёх кругов радиуса radius в ряд с шагом p (крайние не пересекаются при p ≥ radius)."""
    return 3.0 * math.pi * radius * radius - 2.0 * (2.0 * math.pi * radius * radius - area_fn(radius, p))


def _manifold_volume(dims, length):
    g, g2 = ring(dims["D"], dims["t"]), ring(dims["D2"], dims["t2"])
    big_l, h, p, w = dims["L"], dims["h"], dims["p"], dims["w"]
    r = g.r
    box = w * 2.0 * r * 2.0 * r
    run = 2.0 * (math.pi * r * r * (big_l - g.hr - w / 2.0) + math.pi * g.rl ** 2 * g.hr)
    outlets = (_three(pair_area, g2.r, p) * (h - r - g2.hr) + _three(pair_area, g2.rn, p) * (g2.hr - g2.hl)
               + _three(pair_area, g2.rl, p) * g2.hl)
    return (box + run + outlets - math.pi * g.a ** 2 * 2.0 * big_l - 3.0 * math.pi * g2.a ** 2 * dims["ins2"])


def _manifold_build(part, dims, length):
    g, g2 = ring(dims["D"], dims["t"]), ring(dims["D2"], dims["t2"])
    big_l, h, p, w = dims["L"], dims["h"], dims["p"], dims["w"]
    r = g.r
    centers = (-p, 0.0, p)
    paint(part, "body")
    with part.sketch("XOY") as sk:                                 # блок w × D × D вокруг середины прогона
        sk.rect(-w / 2.0, -h - r, w, 2.0 * r)
    part.extrude(sk, 2.0 * r, direction="middle")
    with part.sketch("YOZ") as sk:                                 # прогон (на YOZ: y эскиза это -Y)
        sk.circle(0.0, h, r)
    part.extrude(sk, 2.0 * (big_l - g.hr), direction="middle")
    for cx in centers:                                             # отводы от плоскости XOZ вниз до оси прогона
        with part.sketch("XOZ") as sk:
            sk.circle(cx, 0.0, g2.r)
        part.extrude(sk, h, direction="reverse")
    for cx in centers:                                             # верхний слой под кольца
        with part.sketch("XOZ") as sk:
            sk.circle(cx, 0.0, g2.r + 0.5)
        part.cut_extrude(sk, g2.hr, direction="reverse")
    paint(part, "ring")
    with part.sketch("YOZ") as sk:                                 # кольца прогона ступенькой у торцов
        sk.circle(0.0, h, g.rl)
    part.extrude(sk, 2.0 * big_l, direction="middle")
    for radius, depth in ((g2.rn, g2.hr), (g2.rl, g2.hl)):         # шейки и буртики колец отводов
        for cx in centers:
            with part.sketch("XOZ") as sk:
                sk.circle(cx, 0.0, radius)
            part.extrude(sk, depth, direction="reverse")
    paint(part, "body")
    for cx in centers:                                             # гнёзда отводов
        with part.sketch("XOZ") as sk:
            sk.circle(cx, 0.0, g2.a)
        part.cut_extrude(sk, dims["ins2"], direction="reverse")
    with part.sketch("YOZ") as sk:                                 # канал прогона насквозь
        sk.circle(0.0, h, g.a)
    part.cut_extrude(sk, direction="both")


# --- чертежи ---------------------------------------------------------------------------------------------
def _hidden_rect(prims, x0, y0, x1, y1, line_cls, kind):
    prims += [line_cls(x0, y0, x0, y1, kind), line_cls(x1, y0, x1, y1, kind), line_cls(x0, y1, x1, y1, kind)]


def draw_female_straight(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку: шестигранник с резьбовым отверстием снизу, корпус, кольцо цанги и гнездо сверху."""
    from .drawing import HIDDEN, THIN, Line, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, ins, big_l, s, hk, dh, fl = (dims[k] for k in ("t", "D", "ins", "L", "s", "hk", "dh", "fl"))
    g = ring(D, t)
    big = max(big_l, s, D)
    gap, text = 0.09 * big, 0.018 * big + 0.4
    prims: list = _poly([(-s / 2.0, 0.0), (s / 2.0, 0.0), (s / 2.0, hk), (-s / 2.0, hk)])
    prims += _poly(body_outline(g, hk, big_l - g.hr, False, True))
    draw_ring(prims, g, big_l, 1.0)
    _hidden_rect(prims, -g.a, big_l, g.a, big_l - ins, Line, HIDDEN)
    prims += [Line(-dh / 2.0, 0.0, -dh / 2.0, fl, HIDDEN), Line(dh / 2.0, 0.0, dh / 2.0, fl, HIDDEN),
              Line(-dh / 2.0, fl, dh / 2.0, fl, HIDDEN), Line(-dh * 0.58, 0.0, -dh * 0.58, fl, THIN),
              Line(dh * 0.58, 0.0, dh * 0.58, fl, THIN)]
    _center_v(prims, 0.0, -gap * 0.6, big_l + gap * 0.6)
    side = max(g.r, s / 2.0)
    dim_h(prims, -g.r, g.r, big_l - g.hr, big_l + gap, f"D {num(D)}", text)
    dim_h(prims, -g.a, g.a, big_l, big_l + gap * 2.2, f"t {num(t)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, 0.0, -gap, f"s {num(s)}", text)
    dim_h(prims, -dh / 2.0, dh / 2.0, 0.0, -gap * 2.2, f"dh {num(dh)}", text)
    dim_v(prims, 0.0, big_l, -side, -side - gap, f"L {num(big_l)}", text)
    dim_v(prims, big_l - ins, big_l, -side, -side - gap * 2.2, f"ins {num(ins)}", text)
    dim_v(prims, 0.0, hk, side, side + gap, f"hk {num(hk)}", text)
    dim_v(prims, 0.0, fl, side, side + gap * 2.2, f"fl {num(fl)}", text)
    region = (-side - gap * 3.6, -gap * 3.2, side + gap * 3.6, big_l + gap * 3.2)
    return _finish(prims, [region], (("Вид сбоку", "слева"), ("Резьба и кольцо условно", "справа")))


def _arc_pts(cx, cy, r, a0, a1, steps=24):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


def draw_elbow_female(dims: Mapping[str, float], length: float | None = None):
    """Вид сбоку угольника с внутренней резьбой: шестигранник, корпус со скруглённым верхом, плечо с кольцом."""
    from .drawing import HIDDEN, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num
    t, D, l1, l2, s, hk, dh, fl = (dims[k] for k in ("t", "D", "L1", "L2", "s", "hk", "dh", "fl"))
    g = ring(D, t)
    r, end = g.r, l1 - g.hr
    big = max(l1, l2 + r, s)
    gap, text = 0.08 * big, 0.015 * big + 0.4
    prims: list = _poly([(-s / 2.0, 0.0), (s / 2.0, 0.0), (s / 2.0, hk), (-s / 2.0, hk)])
    prims += _poly([(r, hk), (r, l2 - r), (end, l2 - r), (end, l2 + r), (0.0, l2 + r)]
                   + _arc_pts(0.0, l2, r, 90.0, 180.0)[1:] + [(-r, hk)])
    prims += _poly([(end, l2 - g.rl), (l1, l2 - g.rl), (l1, l2 + g.rl), (end, l2 + g.rl)])
    prims += [Line(0.0, l2 - g.a, l1, l2 - g.a, HIDDEN), Line(0.0, l2 + g.a, l1, l2 + g.a, HIDDEN)]
    _hidden_rect(prims, -dh / 2.0, 0.0, dh / 2.0, fl, Line, HIDDEN)
    _center_v(prims, 0.0, -gap * 0.6, l2 + r + gap * 0.6)
    _center_h(prims, -r - gap * 0.6, l1 + gap * 0.6, l2)
    left = -max(r, s / 2.0)
    dim_h(prims, 0.0, l1, l2 + r, l2 + r + gap, f"L1 {num(l1)}", text)
    dim_v(prims, 0.0, l2, left, left - gap, f"L2 {num(l2)}", text)
    dim_v(prims, l2 - r, l2 + r, l1, l1 + gap, f"D {num(D)}", text)
    dim_h(prims, -s / 2.0, s / 2.0, 0.0, -gap, f"s {num(s)}", text)
    dim_h(prims, -dh / 2.0, dh / 2.0, 0.0, -gap * 2.2, f"dh {num(dh)}", text)
    dim_v(prims, 0.0, hk, s / 2.0, s / 2.0 + gap, f"hk {num(hk)}", text)
    region = (left - gap * 3.0, -gap * 3.2, l1 + gap * 3.0, l2 + r + gap * 3.0)
    return _finish(prims, [region], (("Вид сбоку", "слева"), ("Кольцо цанги условно", "справа")))


def draw_manifold(dims: Mapping[str, float], length: float | None = None):
    """Вид спереди гребёнки: прогон с блоком и три отвода с кольцами цанги."""
    from .drawing import HIDDEN, Line, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num
    t, t2, D, D2, big_l, h, p, w, ins2 = (dims[k] for k in MANIFOLD_KEYS)
    g, g2 = ring(D, t), ring(D2, t2)
    r, end = g.r, big_l - g.hr
    big = max(2 * big_l, h + r)
    gap, text = 0.06 * big, 0.012 * big + 0.4
    prims: list = _poly([(-w / 2.0, -h - r), (w / 2.0, -h - r), (w / 2.0, -h + r), (-w / 2.0, -h + r)])
    for sign in (-1.0, 1.0):
        prims += _poly([(sign * w / 2.0, -h - r), (sign * end, -h - r), (sign * end, -h + r), (sign * w / 2.0, -h + r)])
        prims += _poly([(sign * end, -h - g.rl), (sign * big_l, -h - g.rl), (sign * big_l, -h + g.rl),
                        (sign * end, -h + g.rl)])
    prims += [Line(-big_l, -h - g.a, big_l, -h - g.a, HIDDEN), Line(-big_l, -h + g.a, big_l, -h + g.a, HIDDEN)]
    for cx in (-p, 0.0, p):
        prims += _poly([(cx - g2.r, -h + r), (cx + g2.r, -h + r), (cx + g2.r, -g2.hr), (cx - g2.r, -g2.hr)])
        draw_ring(prims, g2, 0.0, 1.0, offset=cx)
        _hidden_rect(prims, cx - g2.a, 0.0, cx + g2.a, -ins2, Line, HIDDEN)
        _center_v(prims, cx, gap * 0.6, -h - gap * 0.6)
    _center_h(prims, -big_l - gap * 0.6, big_l + gap * 0.6, -h)
    dim_h(prims, -big_l, big_l, -h - r, -h - r - gap, f"2L {num(2 * big_l)}", text)
    dim_h(prims, -w / 2.0, w / 2.0, -h - r, -h - r - gap * 2.2, f"w {num(w)}", text)
    dim_h(prims, 0.0, p, 0.0, gap, f"p {num(p)}", text)
    dim_v(prims, -h, 0.0, -big_l, -big_l - gap, f"h {num(h)}", text)
    dim_v(prims, -h - r, -h + r, big_l, big_l + gap, f"D {num(D)}", text)
    region = (-big_l - gap * 3.0, -h - r - gap * 3.4, big_l + gap * 3.0, gap * 2.4)
    return _finish(prims, [region], (("Вид спереди", "слева"), ("Кольца цанги условно", "справа")))


SHAPES = {
    "fit_female_straight": Shape(
        "fit_female_straight", "Фитинг цанговый прямой с внутренней резьбой", FEMALE_KEYS, False, "internal",
        _female_check, _female_volume, _female_build),
    "fit_elbow_female": Shape(
        "fit_elbow_female", "Угольник цанговый с внутренней резьбой", ELBOW_KEYS, False, "internal",
        _elbow_check, _elbow_volume, _elbow_build, volume_tol=2e-3),
    "fit_manifold_union": Shape(
        "fit_manifold_union", "Гребёнка цанговая: прогон и три отвода", MANIFOLD_KEYS, False, "",
        _manifold_check, _manifold_volume, _manifold_build),
}

DRAWERS = {
    "fit_female_straight": draw_female_straight,
    "fit_elbow_female": draw_elbow_female,
    "fit_manifold_union": draw_manifold,
}

LEGENDS = {
    "fit_female_straight": [
        ("t", "наружный диаметр трубки", "t"), ("D", "диаметр корпуса", "D"),
        ("ins", "глубина гнезда от торца", "ins"), ("L", "общая длина", "L"),
        ("s", "размер под ключ", "s"), ("hk", "высота шестигранника", "hk"),
        ("dh", "внутренний диаметр резьбы", "dh"), ("fl", "глубина резьбы", "fl"), ("c", "проходной канал", "c"),
    ],
    "fit_elbow_female": [
        ("t", "наружный диаметр трубки", "t"), ("D", "диаметр корпуса", "D"),
        ("L1", "плечо от оси до торца", "L1"), ("L2", "от торца резьбы до оси плеча", "L2"),
        ("s", "размер под ключ", "s"), ("hk", "высота шестигранника", "hk"),
        ("dh", "внутренний диаметр резьбы", "dh"), ("fl", "глубина резьбы", "fl"),
    ],
    "fit_manifold_union": [
        ("t", "трубка прогона", "t"), ("t2", "трубка отводов", "t2"), ("D", "диаметр прогона и блока", "D"),
        ("D2", "диаметр отводов", "D2"), ("L", "прогон от середины до торца", "L"),
        ("h", "от оси прогона до отводов", "h"), ("p", "шаг отводов", "p"),
        ("w", "длина блока", "w"), ("ins2", "глубина гнёзд отводов", "ins2"),
    ],
}
