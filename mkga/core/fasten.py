"""Постановка детали в отверстие открытой сборки (M03, шаг 1: ядро без окна).

Деталь каталога построена по правилу форм: ось OY, верх в плоскости XOZ (y = 0), тело ниже. Её ставят так:
ось OY компонента на оси отверстия, ось Y смотрит по нормали опорной плоскости наружу (тело уходит в материал),
плоскость XOZ компонента на `seat_mm` над опорной плоскостью (`seat_mm` это расстояние от верха детали до её
опорной грани: высота головки винта, толщина шайбы).

Порядок (живой v25, 10.12.2026, docs/MODEL3D.md «Выделение» и «Сборки»):
1. геометрия отверстия и плоскости читается `selection.describe` в координатах сборки (у грани компонента
   координаты детали переносятся положением компонента);
2. компонент вставляется (`Parts.AddFromFile`), сразу получает рассчитанное положение (`assembly._place`: начало и
   оси, проверка чтением обратно);
3. по желанию добавляются сопряжения: соосность оси OY компонента с гранью отверстия и расстояние от опорной
   грани до XOZ компонента. Сопряжения держат деталь при перестроении; КОМПАС не сообщает об их ошибке
   (Update и Valid всегда True), поэтому после перестроения положение сверяется ещё раз.

Файлы и документы пользователя этот модуль не сохраняет: сохранение сборки делает вызывающий через сессию.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from . import constants as C
from . import selection
from .kompas import KompasError, com_errors

TOL_MM = 1e-4


class FastenError(KompasError):
    """Выделение не подходит или КОМПАС поставил деталь не туда (текст понятен человеку)."""


@dataclass(frozen=True)
class Seat:
    """Куда ставить: точка на опорной плоскости на оси отверстия и нормаль плоскости наружу (координаты сборки)."""

    point: tuple[float, float, float]
    normal: tuple[float, float, float]
    radius: float


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(v) -> tuple[float, float, float]:
    n = math.sqrt(_dot(v, v))
    if n < 1e-12:
        raise FastenError("нулевой вектор")
    return tuple(c / n for c in v)  # type: ignore[return-value]


def is_hole(item: Mapping[str, Any]) -> bool:
    """Подходит ли описанная геометрия для задания оси отверстия."""
    return item.get("surface") == "cylinder" or item.get("curve") == "circle"


def seat_from(hole: Mapping[str, Any], plane: Mapping[str, Any]) -> Seat:
    """Посадочное место из описаний `selection.describe`: цилиндрическая грань (или ребро-окружность) и плоскость."""
    if not is_hole(hole):
        raise FastenError("выделите цилиндрическую грань отверстия или круглую кромку")
    if plane.get("surface") != "plane":
        raise FastenError("выделите опорную грань или конструктивную плоскость")
    a, d = hole["axis_point"], _unit(hole["axis_dir"])
    p, n = plane["point"], _unit(plane["normal"])
    cos = _dot(n, d)
    if abs(cos) < 1.0 - 1e-6:
        raise FastenError(f"ось отверстия не перпендикулярна плоскости (cos = {cos:.4f})")
    t = _dot(n, tuple(p[i] - a[i] for i in range(3))) / cos
    point = tuple(round(a[i] + t * d[i], 9) for i in range(3))
    return Seat(point, n, float(hole["radius"]))  # type: ignore[arg-type]


def seat_from_selection(items: Sequence[Mapping[str, Any]]) -> Seat:
    """Из выделенного человеком: одно отверстие и одна опорная плоскость (в любом порядке)."""
    holes = [i for i in items if is_hole(i)]
    planes = [i for i in items if i.get("surface") == "plane"]
    if len(holes) != 1 or len(planes) != 1:
        raise FastenError("выделите одну грань отверстия или круглую кромку и одну опорную плоскость")
    return seat_from(holes[0], planes[0])


def placement_for(seat: Seat, seat_mm: float) -> tuple[tuple[float, float, float], tuple]:
    """Начало и матрица (столбцы: оси X, Y, Z компонента в координатах сборки) для детали в этом месте."""
    y = seat.normal
    ref = (1.0, 0.0, 0.0) if abs(y[0]) < 0.9 else (0.0, 0.0, 1.0)
    z = _unit((ref[1] * y[2] - ref[2] * y[1], ref[2] * y[0] - ref[0] * y[2], ref[0] * y[1] - ref[1] * y[0]))
    x = _unit((y[1] * z[2] - y[2] * z[1], y[2] * z[0] - y[0] * z[2], y[0] * z[1] - y[1] * z[0]))
    clean = lambda v: tuple(0.0 if abs(c) < 1e-12 else round(c, 12) for c in v)  # noqa: E731
    x, y, z = clean(x), clean(y), clean(z)
    matrix = tuple(tuple((x, y, z)[col][row] for col in range(3)) for row in range(3))
    origin = tuple(round(seat.point[i] + seat_mm * y[i], 9) for i in range(3))
    return origin, matrix  # type: ignore[return-value]


def _check_position(raw, origin, axis_y, where: str) -> None:
    from .assembly import _axes, _origin
    got = _origin(raw)
    if max(abs(a - b) for a, b in zip(got, origin)) > TOL_MM:
        raise FastenError(f"{where}: деталь встала в {got}, а должна в {tuple(origin)}")
    y = _axes(raw)[1]
    if max(abs(a - b) for a, b in zip(y, axis_y)) > 1e-6:
        raise FastenError(f"{where}: ось детали {y} вместо {tuple(axis_y)} (деталь перевёрнута)")


def place_in_hole(kompas, doc, part_path, hole_raw, plane_raw, seat_mm: float = 0.0, *,
                  mates: bool = True, rebuild: bool = True):
    """Вставить деталь из `part_path` в открытую сборку `doc` в отверстие `hole_raw` к плоскости `plane_raw`.

    `hole_raw`, `plane_raw`: объекты из `selection.selected_raw(doc)` (грани, круглая кромка или плоскость).
    Возвращает вставленный
    компонент (IPart7). Документ не сохраняется."""
    from .assembly import _mate_constant, _place, _rebuild
    with com_errors("сборка"):
        top = doc.TopPart
    face_get_normal = kompas.supports("face_get_normal")
    hole = selection.describe(hole_raw, top, face_get_normal=face_get_normal)
    plane = selection.describe(plane_raw, top, face_get_normal=face_get_normal)
    seat = seat_from(hole, plane)
    origin, matrix = placement_for(seat, float(seat_mm))
    where = f"деталь {getattr(part_path, 'name', part_path)}"
    with com_errors(f"{where}: вставка"):
        raw = top.Parts.AddFromFile(str(part_path), True, False)
    if raw is None:
        raise FastenError(f"{where}: КОМПАС не вставил файл")
    _place(raw, origin, matrix, where)
    if mates:
        with com_errors(f"{where}: сопряжения"):
            coax = top.MateConstraints.Add(_mate_constant(kompas, "mc_Concentric"))
            coax.BaseObject1, coax.BaseObject2 = hole_raw, raw.DefaultObject(C.o3d_axisOY)
            coax.Update()
            dist = top.MateConstraints.Add(_mate_constant(kompas, "mc_Distance"))
            # КОМПАС кладёт BaseObject2 на +value по нормали BaseObject1 (живой v25, 10.12.2026)
            dist.BaseObject1, dist.BaseObject2 = plane_raw, raw.DefaultObject(C.o3d_planeXOZ)
            dist.ParamValue = float(seat_mm)
            dist.Update()
    if rebuild:
        _rebuild(top)
    _check_position(raw, origin, seat.normal, where)
    return raw
