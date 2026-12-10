"""Форма C04: подшипник шариковый радиальный однорядный (ISO 15).

Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже (y < 0). Модель это ОДНО тело вращения одного профиля:
внутреннее и наружное кольца разделены на обоих торцах кольцевой выточкой под щиток/уплотнение (глубина h,
условно 0,4 мм — у реального подшипника щиток или уплотнение сидит в проточке на торцах, а между кольцами в
середине остаётся полость под шарики и сепаратор). Рёбра колец скруглены r_s по ISO 15, чего в таблице нет,
поэтому скругление заменено фаской 45° размером c (условно, пропорционально ширине B). Объём считается точно
по теореме Паппа (`revolved_volume`) по тем же точкам профиля, которые уходят в КОМПАС.

Условные размеры (нет в таблице ISO 15, выводятся из d, D, B):
  - радиальная толщина каждого кольца tr = (D − d)/6, зазор между кольцами тоже (D − d)/6;
  - фаска 45° c = 0,075·B (вместо скругления r_s);
  - глубина выточки под щиток h = 0,4 мм.
"""

from __future__ import annotations

from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume

def recess(width: float) -> float:
    """Условная глубина выточки под щиток/уплотнение, мм: 6 % ширины B, от 0,3 до 1,5 мм (чтобы щиток был виден)."""
    return max(0.3, min(0.06 * width, 1.5))
CHAMFER_K = 0.075   # условная фаска 45° = CHAMFER_K · B (вместо скругления r_s из ISO 15)


def _bearing_params(dims: Mapping[str, float]) -> tuple[float, float, float, float, float, float]:
    r_i, r_o = dims["d"] / 2.0, dims["D"] / 2.0
    tr = (r_o - r_i) / 3.0                     # радиальная толщина каждого кольца (и ширина зазора между ними)
    c = CHAMFER_K * dims["B"]
    return r_i, r_i + tr, r_o - tr, r_o, c, recess(dims["B"])


def _bearing_profile(dims: Mapping[str, float]) -> list[Point]:
    """Половина сечения по оси: кольца с фасками и выточками под щиток на обоих торцах (x >= 0)."""
    r_i, r_io, r_oi, r_o, c, h = _bearing_params(dims)
    b = dims["B"]
    return [
        (r_i + c, 0.0), (r_io, 0.0), (r_io, -h), (r_oi, -h), (r_oi, 0.0),      # верх: торец, выточка, торец
        (r_o - c, 0.0), (r_o, -c), (r_o, -(b - c)), (r_o - c, -b),              # наружное кольцо и фаски D
        (r_oi, -b), (r_oi, -(b - h)), (r_io, -(b - h)), (r_io, -b),             # низ: выточка и торец
        (r_i + c, -b), (r_i, -(b - c)), (r_i, -c),                              # внутреннее кольцо и фаски d
    ]


def _bearing_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("d", "D", "B"), "подшипник")
    _positive(dims, ("d", "D", "B"))
    if dims["D"] <= dims["d"]:
        raise ShapeError("наружный диаметр D должен быть больше диаметра отверстия d")
    if CHAMFER_K * dims["B"] >= (dims["D"] - dims["d"]) / 6.0:
        raise ShapeError("фаска 45° больше радиальной толщины кольца: размеры D, d, B не согласованы")
    if 2.0 * recess(dims["B"]) >= dims["B"]:
        raise ShapeError("ширина B слишком мала для выточек под щиток (нужно B > 0,6 мм)")


def _bearing_volume(dims: Mapping[str, float], length: float | None) -> float:
    return revolved_volume(_bearing_profile(dims))


def _bearing_build(part, dims: Mapping[str, float], length: float | None) -> None:
    _revolve_profile(part, _bearing_profile(dims))


def draw_bearing_ball(dims: Mapping[str, float], length: float | None = None):
    """Подшипник: разрез по оси (кольца с выточкой) и вид с торца (кольца и проточка)."""
    from .drawing import Circle, Line, THIN, _center_h, _center_v, _finish, _poly, dim_h, dim_v, num

    d, big_d, width = dims["d"], dims["D"], dims["B"]
    profile = _bearing_profile(dims)
    gap = 0.18 * big_d
    text = 0.03 * big_d + 0.3
    prims: list = []
    for sign in (-1, 1):
        prims += _poly([(sign * x, y) for x, y in profile])
    prims += [Line(-d / 2, 0, d / 2, 0, THIN), Line(-d / 2, -width, d / 2, -width, THIN)]
    _center_v(prims, 0, gap * 0.5, -width - gap * 0.5)
    dim_h(prims, -big_d / 2, big_d / 2, 0, gap, f"D {num(big_d)}", text)
    dim_h(prims, -d / 2, d / 2, -width, -width - gap, f"d {num(d)}", text)
    dim_v(prims, -width, 0, big_d / 2, big_d / 2 + gap, f"B {num(width)}", text)
    side = (-big_d / 2 - gap * 0.6, -width - gap * 1.8, big_d / 2 + gap * 2.8, gap * 1.8)
    cx = side[2] + gap + big_d / 2
    cy = -width / 2
    # вид с торца: наружный диаметр, проточка под щиток (две окружности) и отверстие
    prims += [Circle(cx, cy, big_d / 2), Circle(cx, cy, profile[4][0]), Circle(cx, cy, profile[1][0]),
              Circle(cx, cy, d / 2)]
    _center_h(prims, cx - big_d / 2 - gap * 0.5, cx + big_d / 2 + gap * 0.5, cy)
    _center_v(prims, cx, cy - big_d / 2 - gap * 0.5, cy + big_d / 2 + gap * 0.5)
    end = (cx - big_d / 2 - gap * 0.6, cy - big_d / 2 - gap * 0.6,
           cx + big_d / 2 + gap * 0.6, cy + big_d / 2 + gap * 0.6)
    return _finish(prims, [side, end], (("Разрез по оси", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "bearing_ball": Shape("bearing_ball", "Подшипник шариковый радиальный однорядный (кольца с выточкой под щиток)",
                          ("d", "D", "B"), False, "", _bearing_check, _bearing_volume, _bearing_build),
}

DRAWERS: dict = {"bearing_ball": draw_bearing_ball}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "bearing_ball": [("d", "диаметр отверстия", "d"), ("D", "наружный диаметр", "D"), ("B", "ширина", "B")],
}
