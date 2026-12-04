"""Форма C04: шпилька DIN 976-1 (резьба по всей длине).

Цилиндр наружного диаметра d с фаской 45° на обоих концах. Высота фаски принята равной шагу P (условно: в источнике
фаски нет, как и размеров формы A b, z). Резьба только условным изображением на всю длину, объём она не меняет.
Длина свободная (см. length_free в таблице стандарта).
"""

from __future__ import annotations

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, revolved_volume


def _stud_profile(dims, length) -> list[Point]:
    """Профиль вращения: цилиндр d, на торцах фаски 45° высотой P."""
    d, p = float(dims["d"]), float(dims["P"])
    r, c = d / 2.0, p
    length = float(length)
    points: list[Point] = [(0.0, 0.0), (r - c, 0.0), (r, -c)]
    if length > 2.0 * c:                    # при L = 2P цилиндрической части нет, точка (r, -c) уже не нужна
        points.append((r, -(length - c)))
    points += [(r - c, -length), (0.0, -length)]
    return points


def _stud_check(dims, length):
    _need(dims, ("d", "P"), "шпилька")
    _positive(dims, ("d", "P"))
    if dims["P"] >= dims["d"] / 2.0:
        raise ShapeError("шаг резьбы должен быть меньше радиуса шпильки")
    if length is None or length <= 0:
        raise ShapeError("длина шпильки должна быть больше нуля")
    if length < 2.0 * dims["P"]:
        raise ShapeError("длина шпильки должна быть не меньше двух высот фаски (2·P)")


def _stud_volume(dims, length):
    return revolved_volume(_stud_profile(dims, length))


def _stud_build(part, dims, length):
    _revolve_profile(part, _stud_profile(dims, length))
    part.thread(dims["d"] / 2.0)            # резьба по всей длине, условное изображение


def draw_stud(dims, length=None) -> Drawing:
    """Вид сбоку: шпилька с фасками; длинная шпилька рисуется укороченной с линией обрыва (размер l настоящий)."""
    d, p = float(dims["d"]), float(dims["P"])
    real_length = float(length or 100.0)
    shown = min(real_length, 12.0 * d)
    c = min(p, shown / 2.0)
    r = d / 2.0
    gap = 0.9 * d
    text = 0.3 * d
    prims: list = []
    prims += _poly([(0.0, -(r - c)), (c, -r), (shown - c, -r), (shown, -(r - c)),
                    (shown, r - c), (shown - c, r), (c, r), (0.0, r - c)])
    if shown < real_length:                 # линия обрыва, как у ходового винта
        x = shown * 0.55
        prims += [Line(x - 0.3 * d, r, x, -0.2 * d, THIN), Line(x, -0.2 * d, x + 0.3 * d, -r, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, 0.0)
    dim_h(prims, 0.0, shown, -r, -r - gap, f"l {num(real_length)}", text)
    dim_v(prims, -r, r, shown, shown + gap, f"d {num(d)}", text)
    dim_h(prims, 0.0, c, r, r + gap, f"P {num(p)}", text)
    region = (-gap * 0.6, -r - gap * 1.8, shown + gap * 3.0, r + gap * 1.8)
    return _finish(prims, [region], (("Вид сбоку", "резьба по всей длине, шаг P " + num(p)),))


SHAPES: dict = {
    "stud": Shape("stud", "Шпилька резьбовая (резьба по всей длине)", ("d", "P"), True, "external",
                  _stud_check, _stud_volume, _stud_build),
}
DRAWERS: dict = {"stud": draw_stud}
LEGENDS: dict = {"stud": [("d", "диаметр резьбы", "d"), ("P", "шаг резьбы", "P"), ("l", "длина", "")]}

# drawing импортируется после словарей: shapes и drawing подгружают модули форм друг из друга, и такой порядок
# не оставляет этот модуль без DRAWERS/LEGENDS в момент, когда drawing обходит EXTRA_MODULES.
from .drawing import Line, THIN, _center_h, _finish, dim_h, dim_v, num, _poly  # noqa: E402
