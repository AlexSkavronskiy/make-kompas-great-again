"""Общее для пневмофитингов push-in (C07): торец под трубку с цанговым (нажимным) кольцом.

Решение владельца 06.12.2026: фитинги одними цилиндрами слишком упрощены, у каждого гнезда должно быть видно
нажимное кольцо цанги. Каталоги размеров кольца не дают, поэтому кольцо и фаска корпуса строятся по правилу от
диаметра трубки t и корпуса D (условно, одинаково у всех производителей; описано в fittings_contract.md):

    r = D/2, a = t/2
    rl = a + 0.65·(r - a)       радиус буртика кольца (то, на что нажимают)
    rn = a + 0.40·(r - a)       радиус шейки кольца между корпусом и буртиком
    hr = 0.15·D + 0.5           на сколько кольцо выступает из корпуса
    hl = 0.45·hr                толщина буртика
    c  = min(0.06·D, 0.8·(r - rl))   фаска 45° на торце корпуса

Габарит фитинга по каталогу сохраняется: торец кольца стоит там, где по каталогу торец фитинга, корпус короче на hr.
Гнездо под трубку диаметром t идёт от торца кольца на глубину ins (кольцо строится сплошным, гнездо прорезает его).

Торец на оси детали (OX или OY) строится вращением и получает шейку, буртик и фаску. Торец не на оси (выходы
Y-фитинга, плечо угольника с резьбой) строится выдавливанием: если торец лежит в плоскости эскиза, кольцо тоже с
шейкой и буртиком (верхний слой корпуса вырезается и наращивается заново), иначе ступенькой «корпус, затем кольцо rl»
без шейки и без фаски.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

# shapes не импортируется на уровне модуля: shapes сам подгружает модули форм, а они импортируют этот модуль.
Point = tuple[float, float]


@dataclass(frozen=True)
class Ring:
    r: float       # радиус корпуса
    a: float       # радиус гнезда (трубки)
    rl: float      # радиус буртика кольца
    rn: float      # радиус шейки кольца
    hr: float      # выступ кольца из корпуса
    hl: float      # толщина буртика
    c: float       # фаска корпуса


def ring(D: float, t: float) -> Ring:
    r, a = D / 2.0, t / 2.0
    rl = a + 0.65 * (r - a)
    rn = a + 0.40 * (r - a)
    hr = 0.15 * D + 0.5
    return Ring(r=r, a=a, rl=rl, rn=rn, hr=hr, hl=0.45 * hr, c=min(0.06 * D, 0.8 * (r - rl)))


def paint(part, tag: str) -> None:
    """Метка цвета для предпросмотра без КОМПАС (tools/csg_preview.py); у настоящей детали ничего не делает."""
    fn = getattr(part, "paint", None)
    if callable(fn):
        fn(tag)


def lens_area(r: float, p: float) -> float:
    """Площадь пересечения двух окружностей радиуса r с центрами на расстоянии p."""
    if p >= 2.0 * r:
        return 0.0
    return 2.0 * r * r * math.acos(p / (2.0 * r)) - (p / 2.0) * math.sqrt(4.0 * r * r - p * p)


def pair_area(r: float, p: float) -> float:
    """Площадь объединения двух окружностей радиуса r с центрами на расстоянии p."""
    return 2.0 * math.pi * r * r - lens_area(r, p)


# --- профили в координатах (радиус, ось) --------------------------------------------------------------
def cylinder(a0: float, a1: float, r: float, c0: float = 0.0, c1: float = 0.0) -> list[Point]:
    """Цилиндр вдоль оси от a0 до a1 (a0 < a1) с фасками 45° c0 у торца a0 и c1 у торца a1."""
    pts: list[Point] = [(0.0, a0)]
    pts += [(r - c0, a0), (r, a0 + c0)] if c0 > 0 else [(r, a0)]
    pts += [(r, a1 - c1), (r - c1, a1)] if c1 > 0 else [(r, a1)]
    pts.append((0.0, a1))
    return pts


def ring_profile(g: Ring, face: float, sign: float) -> list[Point]:
    """Кольцо цанги у торца face, наружу в сторону sign (+1 или -1): шейка rn, затем буртик rl, сплошное до оси."""
    base, neck_top = face - sign * g.hr, face - sign * g.hl
    pts = [(0.0, base), (g.rn, base), (g.rn, neck_top), (g.rl, neck_top), (g.rl, face), (0.0, face)]
    return pts if sign > 0 else [(x, y) for x, y in reversed(pts)]


def ring_volume(g: Ring) -> float:
    return math.pi * (g.rn * g.rn * (g.hr - g.hl) + g.rl * g.rl * g.hl)


def socket_profile(face: float, sign: float, radius: float, depth: float) -> list[Point]:
    """Гнездо под трубку: от торца face внутрь на depth (и на 1 мм наружу, чтобы вырез был чистым)."""
    outer, inner = face + sign * 1.0, face - sign * depth
    return [(0.0, min(outer, inner)), (radius, min(outer, inner)), (radius, max(outer, inner)),
            (0.0, max(outer, inner))]


def profile_volume(points: Sequence[Point]) -> float:
    from .shapes import revolved_volume
    return revolved_volume(points)


def to_axis(points: Sequence[Point], axis: str) -> list[Point]:
    """Профиль (радиус, ось) в координаты эскиза XOY: для оси OY (x, y) = (радиус, ось), для OX (ось, радиус)."""
    if axis == "OY":
        return [(float(x), float(y)) for x, y in points]
    return [(float(y), float(x)) for x, y in points]


def revolve(part, points: Sequence[Point], axis: str, *, cut: bool = False) -> None:
    """Вращение профиля (радиус, ось) вокруг OX или OY (эскиз на XOY)."""
    with part.sketch("XOY") as sk:
        sk.polyline(to_axis(points, axis))
    part.revolve(sk, axis=axis, cut=cut)


def build_port(part, g: Ring, axis: str, face: float, sign: float, depth: float, body_color: str = "body") -> None:
    """Кольцо и гнездо у торца на оси детали (корпус до face - sign·hr с фаской строит сама форма)."""
    paint(part, "ring")
    revolve(part, ring_profile(g, face, sign), axis)
    paint(part, body_color)
    revolve(part, socket_profile(face, sign, g.a, depth), axis, cut=True)


def port_check(dims: Mapping[str, float], depth: float, room: float, what: str, t_key: str = "t") -> Ring:
    """Проверить, что кольцо помещается: гнездо глубже выступа кольца, у корпуса хватает длины на фаску и кольцо.

    room: длина прямого участка плеча от места, где кончаются пересечения с другими плечами, до торца фитинга.
    """
    from .shapes import ShapeError
    g = ring(dims["D"], dims[t_key])
    if depth <= g.hr:
        raise ShapeError(f"{what}: глубина гнезда должна быть больше выступа кольца цанги {g.hr:.2f} мм")
    if room <= g.hr + g.c:
        raise ShapeError(f"{what}: плечо слишком короткое для кольца цанги (нужно больше {g.hr + g.c:.2f} мм)")
    return g


# --- чертёж -----------------------------------------------------------------------------------------------
def draw_ring(prims, g: Ring, face: float, sign: float, *, horizontal: bool = False, offset: float = 0.0) -> None:
    """Контур кольца на виде сбоку: шейка и буртик у торца face (ось кольца на offset)."""
    from .drawing import _poly
    half = [(g.rn, face - sign * g.hr), (g.rn, face - sign * g.hl), (g.rl, face - sign * g.hl), (g.rl, face)]
    pts = [(offset + x, y) for x, y in half] + [(offset - x, y) for x, y in reversed(half)]
    if horizontal:
        pts = [(y, x) for x, y in pts]
    prims += _poly(pts)


def body_outline(g: Ring, a0: float, a1: float, c0: bool, c1: bool, *, horizontal: bool = False,
                 offset: float = 0.0) -> list[Point]:
    """Контур цилиндра корпуса на виде сбоку (замкнутый) с фасками на нужных торцах."""
    c = g.c
    right = [(g.r - (c if c0 else 0.0), a0)] + ([(g.r, a0 + c)] if c0 else [])
    right += ([(g.r, a1 - c)] if c1 else []) + [(g.r - (c if c1 else 0.0), a1)]
    pts = [(offset + x, y) for x, y in right] + [(offset - x, y) for x, y in reversed(right)]
    return [(y, x) for x, y in pts] if horizontal else pts
