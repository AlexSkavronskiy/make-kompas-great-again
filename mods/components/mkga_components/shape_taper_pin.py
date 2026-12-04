"""Форма C04: конический штифт ISO 2339 (усечённый конус 1:50 с фасками на торцах).

Контракт: mkga_components/shape_contract.md. Ось детали OY, большой торец в плоскости XOZ (y = 0), тело ниже.
В стандарте торцы сферические; здесь они упрощены до плоских с фаской 45° по размеру a (см. notes в JSON).
"""

from __future__ import annotations

from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

TAPER_RADIUS = 1.0 / 100.0      # конусность 1:50 это (d2 - d1) / l; радиус растёт на 1/100 длины


def _geometry(dims: Mapping[str, float], length: float) -> tuple[float, float, float, float]:
    """Радиусы большого и малого торцов и осевые глубины фасок 45° (по радиальному размеру a)."""
    a = dims["a"]
    r_small = dims["d"] / 2.0
    r_big = (dims["d"] + length / 50.0) / 2.0
    return r_big, r_small, a / (1.0 + TAPER_RADIUS), a / (1.0 - TAPER_RADIUS)


def _taper_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    """Профиль вращения: плоские торцы с фасками, между ними точный конус 1:50."""
    r_big, r_small, h_top, h_bot = _geometry(dims, length)
    a = dims["a"]
    joint_top = r_big - TAPER_RADIUS * h_top
    joint_bot = r_small + TAPER_RADIUS * h_bot
    return [(0.0, 0.0), (r_big - a, 0.0), (joint_top, -h_top), (joint_bot, -(length - h_bot)),
            (r_small - a, -length), (0.0, -length)]


def _taper_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "a"), "конический штифт")
    _positive(dims, ("d", "a"))
    if dims["a"] >= dims["d"] / 2.0:
        raise ShapeError("фаска штифта не меньше радиуса малого торца")
    if length is None or length <= 0:
        raise ShapeError("длина штифта должна быть больше нуля")
    _r_big, _r_small, h_top, h_bot = _geometry(dims, length)
    if h_top + h_bot >= length:
        raise ShapeError("длина штифта мала для фаски a")


def _taper_volume(dims: Mapping[str, float], length: float) -> float:
    return revolved_volume(_taper_profile(dims, length))


def _taper_build(part, dims: Mapping[str, float], length: float) -> None:
    _revolve_profile(part, _taper_profile(dims, length))


def draw_taper_pin(dims: Mapping[str, float], length: float | None = None):
    """Конический штифт: вид сбоку с фасками и вид с большого торца."""
    # Импорт внутри функции: drawing при загрузке сам подключает модули форм (иначе круговой импорт).
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d, a = dims["d"], dims["a"]
    length = float(length)
    r_big, r_small, h_top, h_bot = _geometry(dims, length)
    joint_top = r_big - TAPER_RADIUS * h_top
    joint_bot = r_small + TAPER_RADIUS * h_bot
    big = max(d, length)
    gap = 0.14 * big
    text = 0.025 * big + 0.3
    prims: list = []
    prims += _poly([(-(r_big - a), 0.0), (r_big - a, 0.0), (joint_top, -h_top), (joint_bot, -(length - h_bot)),
                    (r_small - a, -length), (-(r_small - a), -length), (-joint_bot, -(length - h_bot)),
                    (-joint_top, -h_top)])
    prims += [Line(-joint_top, -h_top, joint_top, -h_top, THIN),
              Line(-joint_bot, -(length - h_bot), joint_bot, -(length - h_bot), THIN)]
    _center_v(prims, 0.0, gap * 0.6, -length - gap * 0.6)
    dim_h(prims, -r_small, r_small, -length, -length - gap, f"d {num(d)}", text)
    dim_v(prims, -length, 0.0, r_big, r_big + gap, f"l {num(length)}", text)
    dim_v(prims, -h_top, 0.0, -(r_big - a), -(r_big - a) - gap, f"a {num(a)}", text)
    side = (-r_big - gap * 2.6, -length - gap * 1.8, r_big + gap * 3.4, gap * 1.8)
    cx = side[2] + gap + r_big
    cy = -min(length, 2 * r_big) / 2.0
    prims += [Circle(cx, cy, r_big), Circle(cx, cy, r_big - a, THIN), Circle(cx, cy, r_small, THIN)]
    _center_h(prims, cx - r_big - gap * 0.6, cx + r_big + gap * 0.6, cy)
    _center_v(prims, cx, cy - r_big - gap * 0.6, cy + r_big + gap * 0.6)
    end = (cx - r_big - gap, cy - r_big - gap, cx + r_big + gap, cy + r_big + gap)
    return _finish(prims, [side, end], (("Вид сбоку", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "pin_taper": Shape("pin_taper", "Конический штифт с фасками", ("d", "a"), True, "",
                       _taper_check, _taper_volume, _taper_build),
}

DRAWERS: dict = {"pin_taper": draw_taper_pin}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "pin_taper": [("d", "диаметр малого конца", "d"), ("a", "фаска 45° на торцах", "a"), ("l", "длина", "")],
}
