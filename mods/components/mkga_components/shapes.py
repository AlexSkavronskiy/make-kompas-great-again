"""Формы метизов: построение детали в КОМПАС и точный расчёт объёма для сверки.

Каждая форма описывает ОДНУ геометрию (винт с шестигранным углублением, плоская шайба, шестигранная гайка, ...)
и не знает про стандарты: размеры приходят из таблицы стандарта (data/standards/*.json). Поэтому новый стандарт на
уже существующую форму (например DIN 933 на форму шестигранного болта) это только таблица, без кода.

Правила форм:
- Деталь строится вращением профиля вокруг оси OY и выдавливанием шестигранников; верх детали лежит в плоскости
  XOZ (y = 0), всё тело ниже. Так вырезы можно делать с плоскости XOZ в обе стороны (`direction="both"`): выбор
  направления не зависит от того, куда смотрит нормаль плоскости.
- Резьба только как «Условное изображение резьбы» (без реальных витков).
- Каждая форма считает точный объём (`volume`), и построение сверяется с ним (`Part.verify_volume`).
  Фаски, радиусы и конус на дне углубления: см. комментарии у форм (что упрощено).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from . import profile_section as _ps

Point = tuple[float, float]
TAN30 = math.tan(math.radians(30.0))


class ShapeError(ValueError):
    """Недопустимые размеры или длина (текст понятен пользователю)."""


# --- математика --------------------------------------------------------------------------------------
def revolved_volume(points: Sequence[Point]) -> float:
    """Объём тела вращения многоугольника (x >= 0, ось Y) по теореме Паппа: V = 2π · x_ц · S."""
    n = len(points)
    area2 = 0.0   # удвоенная площадь
    moment6 = 0.0  # 6 · S · x_ц
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        area2 += cross
        moment6 += (x1 + x2) * cross
    return abs(2.0 * math.pi * moment6 / 6.0)


def hexagon_area(across_flats: float) -> float:
    return math.sqrt(3.0) / 2.0 * across_flats ** 2


def hex_chamfer_volume(across_flats: float, chamfer_dia: float, angle_deg: float = 30.0) -> float:
    """Объём, срезаемый с ОДНОГО торца шестигранной призмы конической фаской.

    Фаска начинается на диаметре `chamfer_dia` и идёт под углом `angle_deg` к торцу. Высота среза на радиусе ρ
    равна (ρ − r0)·tg(angle). Считается интегралом по сектору шестигранника (12 одинаковых секторов), метод Симпсона.
    """
    r0 = chamfer_dia / 2.0
    half_flat = across_flats / 2.0
    tan_a = math.tan(math.radians(angle_deg))
    n = 4000  # чётное

    def inner(phi: float) -> float:
        big_r = half_flat / math.cos(phi)
        if big_r <= r0:
            return 0.0
        return (big_r ** 3 / 3.0 - r0 * big_r ** 2 / 2.0) - (r0 ** 3 / 3.0 - r0 * r0 ** 2 / 2.0)

    h = (math.pi / 6.0) / n
    total = inner(0.0) + inner(math.pi / 6.0)
    for i in range(1, n):
        total += (4 if i % 2 else 2) * inner(i * h)
    sector = total * h / 3.0
    return 12.0 * tan_a * sector


def internal_minor_diameter(d: float, pitch: float) -> float:
    """Диаметр отверстия под метрическую резьбу D1 = d − 1,0825·P (геометрия профиля ISO 724)."""
    return d - 1.082532 * pitch


# --- общие вещи для форм -----------------------------------------------------------------------------
def _need(dims: Mapping[str, float], names: Sequence[str], what: str) -> None:
    missing = [n for n in names if dims.get(n) is None]
    if missing:
        raise ShapeError(f"{what}: в таблице нет размеров {', '.join(missing)}")


def _positive(dims: Mapping[str, float], names: Sequence[str]) -> None:
    for n in names:
        if not dims[n] > 0:
            raise ShapeError(f"размер {n} должен быть больше нуля, получено {dims[n]}")


def _revolve_profile(part, points: Sequence[Point], *, cut: bool = False) -> None:
    with part.sketch("XOY") as sk:
        sk.polyline(list(points))
    part.revolve(sk, axis="OY", cut=cut)


def external_thread_length(value: float | None, length: float) -> float | None:
    """Аргумент для `part.thread`: None это резьба на всю длину, 0 это резьбы нет, иначе длина от конца."""
    if value is None:
        return None
    if value <= 0:
        return 0.0
    return None if value >= length else float(value)


def thread_after_cut(dims: Mapping[str, float], length: float, cut_from: float | None) -> float | None:
    """Сколько резьбы останется у укороченной детали: None на всю длину, 0.0 резьбы нет, иначе длина (C08).

    У заготовки `cut_from` берётся её резьба `b` (для болтов b/b2/b3 по длине заготовки) и
    уменьшается на `cut_from - length`. Если резьба заготовки была полной, она остаётся полной.
    """
    if dims.get("b") is None or length is None:
        return None
    ranged = "b2" in dims or "b3" in dims
    if cut_from is not None and cut_from > length:
        key = ("b" if cut_from <= 125 else "b2" if cut_from <= 200 else "b3") if ranged else "b"
        value = dims.get(key)
        if value is None or value >= cut_from:
            return None
        value -= cut_from - length
        if value <= 0:
            return 0.0
        return None if value >= length else float(value)
    if ranged:
        return hex_bolt_thread_length(dims, length)
    return external_thread_length(dims.get("b"), length)


def shorten_thread_dims(dims: Mapping[str, float], length: float, cut_from: float | None) -> dict[str, float]:
    """Размеры для построения укороченной детали: резьба `b`/`b2`/`b3` заготовки минус отрезок (C08).

    Геометрия и объём от b не зависят, поэтому меняется только условное изображение резьбы.
    Для b/b2/b3 все три значения приводятся к одной остаточной длине: форма сама выберет ключ по длине.
    """
    out = dict(dims)
    if length is None or cut_from is None or cut_from <= length or out.get("b") is None:
        return out
    delta = cut_from - length
    if "b2" in out or "b3" in out:
        key = "b" if cut_from <= 125 else "b2" if cut_from <= 200 else "b3"
        value = out.get(key)
        target = float(length) if value is None or value >= cut_from else max(0.0, value - delta)
        for name in ("b", "b2", "b3"):
            if name in out:
                out[name] = target
    else:
        out["b"] = max(0.0, out["b"] - delta)
    return out


@dataclass(frozen=True)
class Shape:
    """Описание формы: какие размеры нужны, нужна ли длина, как строить и как считать объём."""

    id: str
    title: str
    required: tuple[str, ...]
    has_length: bool
    threaded: str  # "external" | "internal" | ""
    check: Callable[[Mapping[str, float], float | None], None]
    volume: Callable[[Mapping[str, float], float | None], float]
    build: Callable[[object, Mapping[str, float], float | None], None]
    # Допуск сверки объёма с расчётом. Обычно 1e-6. У форм с конической фаской на шестиграннике 3e-2: встроенный расчёт
    # массы КОМПАС на гиперболических кромках даёт погрешность до 1,3 % (проверено: площади плоских граней при этом
    # совпадают с расчётом до 1e-5, то есть геометрия верна, неточен именно расчёт массы). Точность таких форм держит
    # `verify` (площадь плоских граней), объём остаётся грубой проверкой «фаски вообще есть».
    volume_tol: float = 1e-6
    # Дополнительная точная проверка построенной детали (например площади плоских граней); бросает ModelError.
    verify: Callable[[object, Mapping[str, float], float | None], None] | None = None


# --- винт с цилиндрической головкой и шестигранным углублением (DIN 912, ISO 4762) -------------------------
def _cap_screw_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    d, p, dk, k = dims["d"], dims["P"], dims["dk"], dims["k"]
    c = min(0.06 * dk, k / 3.0)          # фаска верха головки (в стандарте скругление/фаска без размера)
    return [(0.0, 0.0), (dk / 2 - c, 0.0), (dk / 2, -c), (dk / 2, -k), (d / 2, -k),
            (d / 2, -(k + length - p)), (d / 2 - p, -(k + length)), (0.0, -(k + length))]


def _cap_screw_check(dims, length):
    _need(dims, ("d", "P", "dk", "k", "s", "t"), "винт")
    _positive(dims, ("d", "P", "dk", "k", "s", "t"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина винта должна быть больше шага резьбы")
    if dims["s"] / math.cos(math.radians(30)) >= dims["dk"]:
        raise ShapeError("шестигранное углубление не помещается в головку")
    if dims["t"] >= dims["k"]:
        raise ShapeError("глубина углубления должна быть меньше высоты головки")


def _cap_screw_volume(dims, length):
    # Упрощение: углубление плоское на глубину t (в стандарте внизу конус сверла), t это минимальная глубина.
    return revolved_volume(_cap_screw_profile(dims, length)) - hexagon_area(dims["s"]) * dims["t"]


def _cap_screw_build(part, dims, length):
    _revolve_profile(part, _cap_screw_profile(dims, length))
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=dims["s"])
    part.cut_extrude(sk, dims["t"], direction="both")      # режет в тело, откуда бы ни смотрела нормаль
    thread_len = external_thread_length(dims.get("b"), length)
    tip = (dims["d"] / 2, -(dims["k"] + length - dims["P"]), 0.0)    # кромка стержня со стороны конца
    # Длина резьбы b отсчитывается от самого конца винта (с фаской); если b >= l, резьба на всю длину.
    if thread_len != 0.0:
        part.thread(dims["d"] / 2, thread_len, start_near=tip)


# --- шайба плоская (DIN 125, ISO 7089) -----------------------------------------------------------------------
def _washer_profile(dims):
    r1, r2, h = dims["d1"] / 2, dims["d2"] / 2, dims["h"]
    return [(r1, 0.0), (r2, 0.0), (r2, -h), (r1, -h)]


def _washer_check(dims, length):
    _need(dims, ("d1", "d2", "h"), "шайба")
    _positive(dims, ("d1", "d2", "h"))
    if dims["d2"] <= dims["d1"]:
        raise ShapeError("наружный диаметр шайбы должен быть больше внутреннего")


def _washer_volume(dims, length):
    return revolved_volume(_washer_profile(dims))


def _washer_build(part, dims, length):
    _revolve_profile(part, _washer_profile(dims))


# --- гайка шестигранная (DIN 934, ISO 4032) -----------------------------------------------------------------------
def _nut_check(dims, length):
    _need(dims, ("d", "P", "s", "m", "dw"), "гайка")
    _positive(dims, ("d", "P", "s", "m", "dw"))
    bore = internal_minor_diameter(dims["d"], dims["P"])
    if bore >= dims["dw"] or dims["dw"] > dims["s"]:
        raise ShapeError("размеры фаски гайки не согласованы")
    corner_cut = (dims["s"] / math.cos(math.radians(30)) / 2 - dims["dw"] / 2) * TAN30
    if corner_cut * 2 >= dims["m"]:
        raise ShapeError("фаски гайки срезают её по всей высоте")


def hex_flat_notch_area(across_flats: float, chamfer_dia: float, angle_deg: float = 30.0) -> float:
    """Площадь выемки на ОДНОЙ грани шестигранника от конической фаски на ОДНОМ торце (гипербола на плоскости)."""
    a = across_flats / 2.0                      # расстояние от оси до плоскости грани
    side = across_flats / math.sqrt(3.0)        # длина грани
    r0 = chamfer_dia / 2.0
    tan_a = math.tan(math.radians(angle_deg))

    def prim(u: float) -> float:                # первообразная sqrt(a^2 + u^2)
        return 0.5 * (u * math.hypot(a, u) + a * a * math.asinh(u / a))

    half = side / 2.0
    return tan_a * (prim(half) - prim(-half) - r0 * side)


def _nut_planar_area(dims) -> float:
    """Расчётная суммарная площадь плоских граней гайки: два торца-круга с отверстием и шесть граней с выемками."""
    s, m, dw = dims["s"], dims["m"], dims["dw"]
    rc = dw / 2.0
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    side = s / math.sqrt(3.0)
    flat = side * m - 2.0 * hex_flat_notch_area(s, dw)
    return 2.0 * math.pi * (rc ** 2 - rb ** 2) + 6.0 * flat


def _nut_verify(part, dims, length):
    part.verify_planar_area(_nut_planar_area(dims), 1e-4)   # КОМПАС считает площади с точностью около 1e-6


def _nut_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    prism = hexagon_area(dims["s"]) * dims["m"]
    hole = math.pi * (bore / 2.0) ** 2 * dims["m"]
    return prism - hole - 2.0 * hex_chamfer_volume(dims["s"], dims["dw"], 30.0)


def _nut_build(part, dims, length):
    m, s = dims["m"], dims["s"]
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, m, direction="middle")                  # симметрично относительно плоскости XOZ
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")                 # сквозное отверстие
    rc = dims["dw"] / 2.0
    big = s / math.cos(math.radians(30)) / 2.0 + 1.0         # заведомо за углами шестигранника
    for sign in (1.0, -1.0):                                 # фаска 30° на обоих торцах
        face_y = sign * m / 2.0
        depth = (big - rc) * TAN30
        tri = [(rc, face_y), (big, face_y), (big, face_y - sign * depth)]
        _revolve_profile(part, tri, cut=True)
    part.thread(bore / 2.0)



# --- винт с потайной головкой и шестигранным углублением (DIN 7991, ISO 10642) ---------------------------------------
def _csk_rim(dims: Mapping[str, float]) -> float:
    """Высота цилиндрического пояска под плоским верхом: k минус высота 90-градусного конуса."""
    return dims["k"] - (dims["dk"] - dims["d"]) / 2.0


def _csk_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    d, p, dk, k = dims["d"], dims["P"], dims["dk"], dims["k"]
    rim = _csk_rim(dims)
    top = [(0.0, 0.0), (dk / 2, 0.0)]
    if rim > 1e-9:
        top.append((dk / 2, -rim))
    return top + [(d / 2, -k), (d / 2, -(length - p)), (d / 2 - p, -length), (0.0, -length)]


def _csk_check(dims, length):
    _need(dims, ("d", "P", "dk", "k", "s", "t"), "винт с потайной головкой")
    _positive(dims, ("d", "P", "dk", "k", "s", "t"))
    if _csk_rim(dims) < 0:
        raise ShapeError("высота головки меньше глубины конуса 90°: размеры dk, k, d не согласованы")
    if length is None or length <= dims["k"] + dims["P"]:
        raise ShapeError("длина винта должна быть больше высоты головки плюс шаг резьбы")
    cone_r = dims["dk"] / 2 - max(0.0, dims["t"] - _csk_rim(dims))
    if dims["s"] / math.sqrt(3.0) >= cone_r or dims["t"] >= dims["k"]:
        raise ShapeError("шестигранное углубление не помещается в головку")


def _csk_volume(dims, length):
    return revolved_volume(_csk_profile(dims, length)) - hexagon_area(dims["s"]) * dims["t"]


def _csk_build(part, dims, length):
    _revolve_profile(part, _csk_profile(dims, length))
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=dims["s"])
    part.cut_extrude(sk, dims["t"], direction="both")
    b = external_thread_length(dims.get("b"), length)
    tip = (dims["d"] / 2, -(length - dims["P"]), 0.0)
    if b != 0.0:
        part.thread(dims["d"] / 2, b, start_near=tip)


# --- винт с полукруглой головкой и шестигранным углублением (ISO 7380-1) -------------------------------------------
def _dome_radius(dims: Mapping[str, float], height: float | None = None) -> float:
    """Радиус сферы головки: шаровой сегмент высотой `height` (по умолчанию k) с основанием диаметром dk."""
    h = dims["k"] if height is None else height
    return ((dims["dk"] / 2) ** 2 + h ** 2) / (2.0 * h)


def _button_tail(dims: Mapping[str, float], length: float) -> list[Point]:
    """Часть профиля ниже плоскости основания головки (y = -k): пояс, стержень с фаской на конце."""
    d, p, dk, k = dims["d"], dims["P"], dims["dk"], dims["k"]
    return [(0.0, -k), (dk / 2, -k), (d / 2, -k), (d / 2, -(k + length - p)), (d / 2 - p, -(k + length)),
            (0.0, -(k + length))]


def dome_pocket_correction(across_flats: float, sphere_r: float) -> float:
    """Интеграл по шестиграннику от глубины купола δ(ρ) = R − sqrt(R² − ρ²): сколько «воздуха» над куполом внутри углубления."""
    half_flat = across_flats / 2.0

    def inner(rho: float) -> float:        # первообразная от δ(ρ)·ρ
        return sphere_r * rho ** 2 / 2.0 + (sphere_r ** 2 - rho ** 2) ** 1.5 / 3.0

    n = 4000
    h = (math.pi / 6.0) / n

    def sector(phi: float) -> float:
        return inner(half_flat / math.cos(phi)) - inner(0.0)

    total = sector(0.0) + sector(math.pi / 6.0)
    for i in range(1, n):
        total += (4 if i % 2 else 2) * sector(i * h)
    return 12.0 * total * h / 3.0


def _button_check(dims, length):
    _need(dims, ("d", "P", "dk", "k", "s", "t"), "винт с полукруглой головкой")
    _positive(dims, ("d", "P", "dk", "k", "s", "t"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина винта должна быть больше шага резьбы")
    corner = dims["s"] / math.sqrt(3.0)
    r = _dome_radius(dims)
    if corner >= dims["dk"] / 2 or dims["t"] >= dims["k"]:
        raise ShapeError("шестигранное углубление не помещается в головку")
    if r - math.sqrt(r * r - corner * corner) >= dims["t"]:
        raise ShapeError("глубина углубления меньше провала купола у его углов")


def _button_volume(dims, length):
    cap = math.pi * dims["k"] * (3 * (dims["dk"] / 2) ** 2 + dims["k"] ** 2) / 6.0
    pocket = hexagon_area(dims["s"]) * dims["t"] - dome_pocket_correction(dims["s"], _dome_radius(dims))
    return cap + revolved_volume(_button_tail(dims, length)) - pocket


def _button_planar_area(dims, length) -> float:
    """Суммарная площадь плоских граней: дно углубления, шесть стенок под куполом, подголовок-кольцо и торец стержня."""
    s_, t, d, p, dk = dims["s"], dims["t"], dims["d"], dims["P"], dims["dk"]
    r = _dome_radius(dims)
    a = s_ / 2.0                                   # расстояние от оси до стенки углубления
    side = s_ / math.sqrt(3.0)                     # ширина стенки
    c = math.sqrt(r * r - a * a)

    def prim(u: float) -> float:                   # первообразная sqrt(c^2 - u^2)
        return 0.5 * (u * math.sqrt(c * c - u * u) + c * c * math.asin(u / c))

    wall = t * side - (r * side - 2.0 * prim(side / 2.0))
    return (hexagon_area(s_) + 6.0 * wall + math.pi * (dk ** 2 - d ** 2) / 4.0 + math.pi * (d / 2.0 - p) ** 2)


def _button_verify(part, dims, length):
    part.verify_planar_area(_button_planar_area(dims, length), 1e-4)


def _button_build(part, dims, length):
    d, p, dk, k = dims["d"], dims["P"], dims["dk"], dims["k"]
    r = _dome_radius(dims)
    rim_angle = math.degrees(math.atan2(r - k, dk / 2))
    with part.sketch("XOY") as sk:
        sk.arc(0.0, -r, r, rim_angle, 90.0)                       # купол от кромки к вершине
        sk.polyline([(0.0, 0.0), (0.0, -(k + length)), (d / 2 - p, -(k + length)), (d / 2, -(k + length - p)),
                     (d / 2, -k), (dk / 2, -k)], closed=False)    # ось, конец стержня, подголовок до кромки
    part.revolve(sk, axis="OY")
    with part.sketch("XOZ") as pocket:
        pocket.regular_polygon(6, across_flats=dims["s"])
    part.cut_extrude(pocket, dims["t"], direction="both")
    b = external_thread_length(dims.get("b"), length)
    tip = (d / 2, -(k + length - p), 0.0)
    if b != 0.0:
        part.thread(d / 2, b, start_near=tip)


# --- винт с полукруглой головкой и фланцем (ISO 7380-2) -----------------------------------------------------------------
def _flange_height(dims: Mapping[str, float]) -> float:
    """Высота купола: общая высота головки k минус толщина фланца c."""
    return dims["k"] - dims["c"]


def _flange_check(dims, length):
    _need(dims, ("d", "P", "dk", "dc", "k", "c", "s", "t"), "винт с фланцем")
    _positive(dims, ("d", "P", "dk", "dc", "k", "c", "s", "t"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина винта должна быть больше шага резьбы")
    if dims["dc"] <= dims["dk"] or dims["c"] >= dims["k"]:
        raise ShapeError("размеры фланца не согласованы: dc должен быть больше dk, c меньше k")
    h = _flange_height(dims)
    corner = dims["s"] / math.sqrt(3.0)
    r = _dome_radius(dims, h)
    if corner >= dims["dk"] / 2:
        raise ShapeError("шестигранное углубление не помещается в головку")
    if r - math.sqrt(r * r - corner * corner) >= dims["t"]:
        raise ShapeError("глубина углубления меньше провала купола у его углов")
    if dims["t"] > dims["k"] and corner >= dims["d"] / 2:
        raise ShapeError("углубление выходит за пределы стержня")


def _flange_tail(dims: Mapping[str, float], length: float) -> list[Point]:
    """Профиль ниже основания купола (y = -(k - c)): фланец, стержень, фаска на конце."""
    d, p, dk, dc, k, c = (dims[x] for x in ("d", "P", "dk", "dc", "k", "c"))
    base = -(k - c)
    return [(0.0, base), (dc / 2, base), (dc / 2, -k), (d / 2, -k), (d / 2, -(k + length - p)),
            (d / 2 - p, -(k + length)), (0.0, -(k + length))]


def _flange_volume(dims, length):
    h = _flange_height(dims)
    cap = math.pi * h * (3 * (dims["dk"] / 2) ** 2 + h ** 2) / 6.0
    pocket = hexagon_area(dims["s"]) * dims["t"] - dome_pocket_correction(dims["s"], _dome_radius(dims, h))
    return cap + revolved_volume(_flange_tail(dims, length)) - pocket


def _flange_planar_area(dims, length) -> float:
    """Плоские грани: дно углубления, шесть стенок под куполом, верх и низ фланца, торец стержня."""
    s_, t, d, p, dk, dc = dims["s"], dims["t"], dims["d"], dims["P"], dims["dk"], dims["dc"]
    r = _dome_radius(dims, _flange_height(dims))
    a = s_ / 2.0
    side = s_ / math.sqrt(3.0)
    c_ = math.sqrt(r * r - a * a)

    def prim(u: float) -> float:
        return 0.5 * (u * math.sqrt(c_ * c_ - u * u) + c_ * c_ * math.asin(u / c_))

    wall = t * side - (r * side - 2.0 * prim(side / 2.0))
    return (hexagon_area(s_) + 6.0 * wall + math.pi * (dc ** 2 - dk ** 2) / 4.0 + math.pi * (dc ** 2 - d ** 2) / 4.0
            + math.pi * (d / 2.0 - p) ** 2)


def _flange_verify(part, dims, length):
    part.verify_planar_area(_flange_planar_area(dims, length), 1e-4)


def _flange_build(part, dims, length):
    d, p, dk, dc, k, c = (dims[x] for x in ("d", "P", "dk", "dc", "k", "c"))
    h = _flange_height(dims)
    r = _dome_radius(dims, h)
    rim_angle = math.degrees(math.atan2(r - h, dk / 2))
    with part.sketch("XOY") as sk:
        sk.arc(0.0, -r, r, rim_angle, 90.0)                       # купол от кромки к вершине
        sk.polyline([(0.0, 0.0), (0.0, -(k + length)), (d / 2 - p, -(k + length)), (d / 2, -(k + length - p)),
                     (d / 2, -k), (dc / 2, -k), (dc / 2, -h), (dk / 2, -h)], closed=False)
    part.revolve(sk, axis="OY")
    with part.sketch("XOZ") as pocket:
        pocket.regular_polygon(6, across_flats=dims["s"])
    part.cut_extrude(pocket, dims["t"], direction="both")
    b = external_thread_length(dims.get("b"), length)
    tip = (d / 2, -(k + length - p), 0.0)
    if b != 0.0:
        part.thread(d / 2, b, start_near=tip)


# --- шайба пружинная (DIN 127 B): кольцо с разрывом ---------------------------------------------------------------------
def spring_washer_dims(dims: Mapping[str, float]) -> dict[str, float]:
    """Размеры кольца: d2 = d1 + 2·b (ширина b по радиусу), толщина s, ширина разрыва `gap` (по умолчанию s, условно)."""
    return {"d1": dims["d1"], "d2": dims["d1"] + 2.0 * dims["b"], "h": dims["s"], "gap": dims.get("gap", dims["s"])}


def _strip_area(r_in: float, r_out: float, gap: float) -> float:
    """Площадь части кольца в полосе |z| < gap/2 при x > 0 (то, что вырезает разрыв)."""
    half = gap / 2.0

    def prim(r: float, z: float) -> float:        # первообразная sqrt(r^2 - z^2)
        return 0.5 * (z * math.sqrt(r * r - z * z) + r * r * math.asin(z / r))

    return 2.0 * (prim(r_out, half) - prim(r_in, half))


def _spring_check(dims, length):
    _need(dims, ("d1", "b", "s"), "пружинная шайба")
    _positive(dims, ("d1", "b", "s"))
    if dims.get("gap", dims["s"]) >= dims["d1"]:
        raise ShapeError("разрыв кольца шире его отверстия")


def _spring_volume(dims, length):
    w = spring_washer_dims(dims)
    r_in, r_out = w["d1"] / 2, w["d2"] / 2
    return (math.pi * (r_out ** 2 - r_in ** 2) - _strip_area(r_in, r_out, w["gap"])) * w["h"]


def _spring_planar_area(dims) -> float:
    w = spring_washer_dims(dims)
    r_in, r_out, half = w["d1"] / 2, w["d2"] / 2, w["gap"] / 2
    faces = 2.0 * (math.pi * (r_out ** 2 - r_in ** 2) - _strip_area(r_in, r_out, w["gap"]))   # верх и низ
    faces += 2.0 * w["h"] * (math.sqrt(r_out ** 2 - half ** 2) - math.sqrt(r_in ** 2 - half ** 2))   # торцы разрыва
    return faces


def _spring_verify(part, dims, length):
    part.verify_planar_area(_spring_planar_area(dims), 1e-6)


def _spring_build(part, dims, length):
    w = spring_washer_dims(dims)
    _washer_build(part, w, None)
    r_out = w["d2"] / 2
    with part.sketch("XOZ") as slit:
        slit.rect(w["d1"] / 2 - 1.0, -w["gap"] / 2.0, r_out - w["d1"] / 2 + 2.0, w["gap"])   # полоса через кольцо при x > 0
    part.cut_extrude(slit, direction="both")                                                 # сквозная по высоте


# --- болт с шестигранной головкой (DIN 933 / DIN 931, ISO 4017 / ISO 4014) --------------------------------------------
# Деталь строится симметрично относительно плоскости XOZ: головка занимает y от -k/2 до +k/2, стержень идёт вниз.
def hex_bolt_thread_length(dims: Mapping[str, float], length: float) -> float | None:
    """Длина резьбы от конца: b (l <= 125), b2 (125 < l <= 200), b3 (l > 200); None, если резьба на всю длину (DIN 933).

    Для укороченной детали размеры b/b2/b3 заранее приводятся к остаточной длине (`shorten_thread_dims`).
    """
    if dims.get("b") is None:
        return None
    key = "b" if length <= 125 else "b2" if length <= 200 else "b3"
    return external_thread_length(dims.get(key), length)


def _bolt_shank(dims: Mapping[str, float], length: float) -> list[Point]:
    d, p, k = dims["d"], dims["P"], dims["k"]
    top = -k / 2.0
    return [(0.0, top), (d / 2, top), (d / 2, top - (length - p)), (d / 2 - p, top - length), (0.0, top - length)]


def _bolt_check(dims, length):
    _need(dims, ("d", "P", "s", "k", "dw"), "болт")
    _positive(dims, ("d", "P", "s", "k", "dw"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина болта должна быть больше шага резьбы")
    if dims["dw"] >= dims["s"] or dims["d"] >= dims["dw"]:
        raise ShapeError("размеры фаски головки не согласованы: должно быть d < dw < s")
    if (dims["s"] / math.cos(math.radians(30)) / 2 - dims["dw"] / 2) * TAN30 >= dims["k"]:
        raise ShapeError("фаска срезает головку по всей высоте")


def _bolt_volume(dims, length):
    head = hexagon_area(dims["s"]) * dims["k"] - hex_chamfer_volume(dims["s"], dims["dw"], 30.0)
    return head + revolved_volume(_bolt_shank(dims, length))


def _bolt_planar_area(dims, length) -> float:
    """Плоские грани: верх головки (круг dw), шесть боковых граней с выемкой фаски, низ головки (шестигранник без стержня), торец."""
    s, k, dw, d, p = dims["s"], dims["k"], dims["dw"], dims["d"], dims["P"]
    flat = s / math.sqrt(3.0) * k - hex_flat_notch_area(s, dw)
    return (math.pi * (dw / 2) ** 2 + 6.0 * flat + hexagon_area(s) - math.pi * (d / 2) ** 2 + math.pi * (d / 2 - p) ** 2)


def _bolt_verify(part, dims, length):
    part.verify_planar_area(_bolt_planar_area(dims, length), 1e-4)


def _bolt_build(part, dims, length):
    k, s, d, p = dims["k"], dims["s"], dims["d"], dims["P"]
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, k, direction="middle")
    _revolve_profile(part, _bolt_shank(dims, length))
    rc = dims["dw"] / 2.0
    big = s / math.cos(math.radians(30)) / 2.0 + 1.0
    depth = (big - rc) * TAN30
    top = k / 2.0
    _revolve_profile(part, [(rc, top), (big, top), (big, top - depth)], cut=True)     # фаска 30° верха головки
    b = hex_bolt_thread_length(dims, length)
    tip = (d / 2, -k / 2.0 - (length - p), 0.0)
    if b != 0.0:
        part.thread(d / 2, b, start_near=tip)


# --- самоконтрящаяся гайка с нейлоновым кольцом (DIN 985, ISO 10511) ------------------------------------------------------
def _nyloc_collar(dims: Mapping[str, float]) -> float:
    return dims["h"] - dims["m"]


def _nyloc_check(dims, length):
    _need(dims, ("d", "P", "s", "m", "h", "dw"), "самоконтрящаяся гайка")
    _positive(dims, ("d", "P", "s", "m", "h", "dw"))
    bore = internal_minor_diameter(dims["d"], dims["P"])
    if _nyloc_collar(dims) <= 0:
        raise ShapeError("полная высота h должна быть больше высоты шестигранника m")
    if bore >= dims["dw"] or dims["dw"] > dims["s"]:
        raise ShapeError("размеры фаски гайки не согласованы")
    if (dims["s"] / math.cos(math.radians(30)) / 2 - dims["dw"] / 2) * TAN30 >= dims["m"]:
        raise ShapeError("фаска срезает шестигранник по всей высоте")


def _nyloc_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    hole = math.pi * (bore / 2.0) ** 2 * dims["h"]
    collar = math.pi * (dims["dw"] / 2.0) ** 2 * _nyloc_collar(dims)
    return hexagon_area(dims["s"]) * dims["m"] + collar - hole - hex_chamfer_volume(dims["s"], dims["dw"], 30.0)


def _nyloc_planar_area(dims) -> float:
    """Плоские грани: нижний торец, шесть граней с выемкой снизу, верх шестигранника вокруг буртика, верх буртика."""
    s, m, dw = dims["s"], dims["m"], dims["dw"]
    rc = dw / 2.0
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    flat = s / math.sqrt(3.0) * m - hex_flat_notch_area(s, dw)
    return (math.pi * (rc ** 2 - rb ** 2) + 6.0 * flat + (hexagon_area(s) - math.pi * rc ** 2) + math.pi * (rc ** 2 - rb ** 2))


def _nyloc_verify(part, dims, length):
    part.verify_planar_area(_nyloc_planar_area(dims), 1e-4)


def _nyloc_build(part, dims, length):
    m, s, h = dims["m"], dims["s"], dims["h"]
    rc = dims["dw"] / 2.0
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s)
    part.extrude(sk, m, direction="middle")
    top = m / 2.0
    _revolve_profile(part, [(0.0, top - 0.5), (rc, top - 0.5), (rc, top - m + h), (0.0, top - m + h)])   # буртик с нейлоновым кольцом
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")
    big = s / math.cos(math.radians(30)) / 2.0 + 1.0
    depth = (big - rc) * TAN30
    _revolve_profile(part, [(rc, -m / 2.0), (big, -m / 2.0), (big, -m / 2.0 + depth)], cut=True)   # фаска 30° только снизу
    part.thread(bore / 2.0)


# --- установочный винт с шестигранным углублением (DIN 913 плоский конец, DIN 914 конус, DIN 916 чашечный) ----------------
# Тело вращения: цилиндр d длиной l, конец с фаской 45° до диаметра dp (у плоского это торец, у конусного вершина).
def _set_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    d, dp = dims["d"], dims["dp"]
    c = (d - dp) / 2.0
    return [(0.0, 0.0), (d / 2, 0.0), (d / 2, -(length - c)), (dp / 2, -length), (0.0, -length)]


def _set_check(dims, length):
    _need(dims, ("d", "P", "dp", "s", "t"), "установочный винт")
    _positive(dims, ("d", "P", "dp", "s", "t"))
    if dims["dp"] >= dims["d"]:
        raise ShapeError("диаметр конца dp должен быть меньше диаметра резьбы d")
    if length is None or length <= dims["t"] + (dims["d"] - dims["dp"]) / 2.0:
        raise ShapeError("длина винта должна быть больше глубины углубления плюс длины фаски конца")
    if dims["s"] / math.cos(math.radians(30)) >= dims["d"]:
        raise ShapeError("шестигранное углубление не помещается в винт")


def _set_volume(dims, length):
    return revolved_volume(_set_profile(dims, length)) - hexagon_area(dims["s"]) * dims["t"]


def _set_build(part, dims, length):
    _revolve_profile(part, _set_profile(dims, length))
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=dims["s"])
    part.cut_extrude(sk, dims["t"], direction="both")
    part.thread(dims["d"] / 2)                                  # резьба на всю длину


# --- штифт цилиндрический (ISO 2338, DIN 7) ------------------------------------------------------------------------------
def _pin_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    r, c = dims["d"] / 2, dims["c"]
    return [(0.0, 0.0), (r - c, 0.0), (r, -c), (r, -(length - c)), (r - c, -length), (0.0, -length)]


def _pin_check(dims, length):
    _need(dims, ("d", "c"), "штифт")
    _positive(dims, ("d", "c"))
    if dims["c"] >= dims["d"] / 2:
        raise ShapeError("фаска штифта больше его радиуса")
    if length is None or length <= 2 * dims["c"]:
        raise ShapeError("длина штифта должна быть больше двух фасок")


def _pin_volume(dims, length):
    return revolved_volume(_pin_profile(dims, length))


def _pin_build(part, dims, length):
    _revolve_profile(part, _pin_profile(dims, length))


# --- винты со шлицем или крестом (DIN 84, DIN 963, DIN 965, DIN 7985) -------------------------------------------------------
# Шлиц и крест упрощены: прямоугольные вырезы на плоском верху головки на глубину t, не доходящие до края головки
# (в стандарте шлиц идёт через всю головку, крест имеет скосы), поэтому объём считается точно по призме.
def recess_area(dims: Mapping[str, float]) -> float:
    n, lc = dims["n"], dims["lc"]
    return 2.0 * n * lc - n * n if dims.get("cross") else n * lc


def _recess_check_common(dims, top_radius: float) -> None:
    _need(dims, ("n", "lc", "t"), "винт со шлицем")
    _positive(dims, ("n", "lc", "t"))
    if math.hypot(dims["lc"] / 2.0, dims["n"] / 2.0) >= top_radius:
        raise ShapeError("шлиц или крест не помещается на верх головки")


def _recess_cut(part, dims) -> None:
    n, lc, t = dims["n"], dims["lc"], dims["t"]
    with part.sketch("XOZ") as sk:
        sk.rect(-lc / 2.0, -n / 2.0, lc, n)
    part.cut_extrude(sk, t, direction="both")
    if dims.get("cross"):
        with part.sketch("XOZ") as sk2:
            sk2.rect(-n / 2.0, -lc / 2.0, n, lc)
        part.cut_extrude(sk2, t, direction="both")


def _flat_head_profile(dims: Mapping[str, float], length: float) -> list[Point]:
    d, p, dk, k = dims["d"], dims["P"], dims["dk"], dims["k"]
    return [(0.0, 0.0), (dk / 2, 0.0), (dk / 2, -k), (d / 2, -k), (d / 2, -(k + length - p)), (d / 2 - p, -(k + length)),
            (0.0, -(k + length))]


def _flat_check(dims, length):
    _need(dims, ("d", "P", "dk", "k"), "винт со шлицем")
    _positive(dims, ("d", "P", "dk", "k"))
    if length is None or length <= dims["P"]:
        raise ShapeError("длина винта должна быть больше шага резьбы")
    _recess_check_common(dims, dims["dk"] / 2.0)
    if dims["t"] >= dims["k"]:
        raise ShapeError("глубина шлица должна быть меньше высоты головки")


def _flat_volume(dims, length):
    return revolved_volume(_flat_head_profile(dims, length)) - recess_area(dims) * dims["t"]


def _flat_build(part, dims, length):
    _revolve_profile(part, _flat_head_profile(dims, length))
    _recess_cut(part, dims)
    tip = (dims["d"] / 2, -(dims["k"] + length - dims["P"]), 0.0)
    b = external_thread_length(dims.get("b"), length)
    if b != 0.0:
        part.thread(dims["d"] / 2, b, start_near=tip)


def _csk_slot_check(dims, length):
    _need(dims, ("d", "P", "dk", "k"), "винт с потайной головкой")
    _positive(dims, ("d", "P", "dk", "k"))
    if _csk_rim(dims) < 0:
        raise ShapeError("высота головки меньше глубины конуса 90°: размеры dk, k, d не согласованы")
    if length is None or length <= dims["k"] + dims["P"]:
        raise ShapeError("длина винта должна быть больше высоты головки плюс шаг резьбы")
    _need(dims, ("t",), "винт с потайной головкой")
    _recess_check_common(dims, dims["dk"] / 2.0 - max(0.0, dims["t"] - _csk_rim(dims)))
    if dims["t"] >= dims["k"]:
        raise ShapeError("глубина шлица должна быть меньше высоты головки")


def _csk_slot_volume(dims, length):
    return revolved_volume(_csk_profile(dims, length)) - recess_area(dims) * dims["t"]


def _csk_slot_build(part, dims, length):
    _revolve_profile(part, _csk_profile(dims, length))
    _recess_cut(part, dims)
    b = external_thread_length(dims.get("b"), length)
    tip = (dims["d"] / 2, -(length - dims["P"]), 0.0)
    if b != 0.0:
        part.thread(dims["d"] / 2, b, start_near=tip)


# --- гайка квадратная (DIN 557) ------------------------------------------------------------------------------------------
def _square_nut_check(dims, length):
    _need(dims, ("d", "P", "s", "m"), "квадратная гайка")
    _positive(dims, ("d", "P", "s", "m"))
    if internal_minor_diameter(dims["d"], dims["P"]) >= dims["s"]:
        raise ShapeError("отверстие не помещается в гайку")


def _square_nut_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    return (dims["s"] ** 2 - math.pi * (bore / 2.0) ** 2) * dims["m"]


def _square_nut_build(part, dims, length):
    s_, m = dims["s"], dims["m"]
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOZ") as sk:
        sk.rect(-s_ / 2.0, -s_ / 2.0, s_, s_)
    part.extrude(sk, m, direction="middle")
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")
    part.thread(bore / 2.0)


# --- вплавляемая резьбовая вставка (латунь, рифлёная) ----------------------------------------------------------------------
# Настоящая вставка: два пояса прямой накатки (осевые рёбра), разделённые гладкой проточкой, и гладкий заход (меньший
# диаметр с фаской) снизу. od и l — точные размеры, d — резьба; детали накатки (число и глубина рёбер, ширина проточки,
# заход) условные, производные от od и l (в источнике их нет). Строится выдавливанием рифлёного сечения на всю длину,
# затем вырезом вращением проточки и захода (они срезают рёбра в своих поясах), затем отверстие и резьба.
def _insert_knurl(dims) -> tuple[float, float, int, float, float, float, float]:
    """Условные размеры накатки и захода, производные от od и l: (ro, r_v, n, l_lead, c_h, r_lead, w_g)."""
    od, l = dims["od"], dims["l"]
    ro = od / 2.0
    h_r = min(0.4, max(0.25, 0.05 * od))            # глубина рёбер накатки (условно)
    r_v = ro - h_r                                    # радиус впадин накатки
    n = max(3, int(round(math.pi * od)))              # число рёбер: шаг ~1 мм (условно)
    l_lead = min(1.1, max(0.35, 0.18 * l))            # высота захода: меньший диаметр + фаска (условно)
    c_h = min(0.5, 0.5 * l_lead)                      # высота фаски захода (условно)
    r_lead = ro - min(0.6, max(0.3, 0.1 * od))        # радиус захода (условно)
    w_g = min(1.0, max(0.3, 0.15 * l))                # ширина проточки (условно)
    return ro, r_v, n, l_lead, c_h, r_lead, w_g


def _insert_check(dims, length):
    _need(dims, ("d", "P", "od", "l"), "вставка")
    _positive(dims, ("d", "P", "od", "l"))
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    if rb >= dims["od"] / 2.0:
        raise ShapeError("наружный диаметр вставки меньше диаметра отверстия под резьбу")
    _, r_v, _, l_lead, _, r_lead, w_g = _insert_knurl(dims)
    if r_lead <= rb:
        raise ShapeError("заход вставки меньше отверстия под резьбу")
    if r_v <= rb:
        raise ShapeError("проточка вставки меньше отверстия под резьбу")
    if l_lead + w_g >= dims["l"]:
        raise ShapeError("вставка слишком короткая для двух поясов накатки, проточки и захода")


def _insert_profile(dims) -> list[Point]:
    """Замкнутая ломаная рифлёного сечения (плоскость XOZ): чередуются вершина и впадина рёбер."""
    ro, r_v, n, *_ = _insert_knurl(dims)
    pts = []
    for i in range(n):
        a = 2.0 * math.pi * i / n
        pts.append((ro * math.cos(a), ro * math.sin(a)))
        a = 2.0 * math.pi * (i + 0.5) / n
        pts.append((r_v * math.cos(a), r_v * math.sin(a)))
    return pts


def _insert_area(points: list[Point]) -> float:
    """Площадь замкнутой ломаной по формуле Гаусса (шнуровка)."""
    s = 0.0
    for i in range(len(points)):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % len(points)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _insert_volume(dims, length):
    _, r_v, _, l_lead, c_h, r_lead, w_g = _insert_knurl(dims)
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    l = dims["l"]
    a = _insert_area(_insert_profile(dims))
    v = a * l                                                                     # рифлёная призма
    v -= (a - math.pi * r_v ** 2) * w_g                                           # проточка (срезает рёбра)
    v -= (a - math.pi * r_lead ** 2) * (l_lead - c_h)                             # заход: цилиндр меньшего диаметра
    v -= a * c_h - math.pi * c_h * (r_lead ** 2 + r_lead * r_v + r_v ** 2) / 3.0  # заход: фаска (усечённый конус)
    v -= math.pi * rb ** 2 * l                                                     # сквозное отверстие
    return v


def _insert_build(part, dims, length):
    ro, r_v, _, l_lead, c_h, r_lead, w_g = _insert_knurl(dims)
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    l = dims["l"]
    with part.sketch("XOZ") as sk:
        sk.polyline(_insert_profile(dims))
    part.extrude(sk, l, direction="reverse")
    # проточка между двумя поясами накатки (по середине длины)
    with part.sketch("XOY") as sk:
        sk.polyline([(r_v, -l / 2.0 - w_g / 2.0), (ro + 1.0, -l / 2.0 - w_g / 2.0),
                     (ro + 1.0, -l / 2.0 + w_g / 2.0), (r_v, -l / 2.0 + w_g / 2.0)])
    part.revolve(sk, axis="OY", cut=True)
    # заход: меньший диаметр и фаска снизу
    y0, y1 = -l + l_lead - c_h, -l + l_lead
    with part.sketch("XOY") as sk:
        sk.polyline([(r_lead, -l), (r_lead, y0), (r_v, y1), (ro + 1.0, y1), (ro + 1.0, -l)])
    part.revolve(sk, axis="OY", cut=True)
    # сквозное отверстие под резьбу
    with part.sketch("XOZ") as hole:
        hole.circle(0.0, 0.0, rb)
    part.cut_extrude(hole, direction="both")
    part.thread(rb)


# --- стойка шестигранная: штифт-гайка или гайка-гайка ----------------------------------------------------------------------
# Центр шестигранника в плоскости XOZ: корпус от y = -L/2 до +L/2, штифт идёт вниз, глухие резьбовые отверстия с торцов.
def _standoff_depths(dims, length) -> tuple[float, float]:
    """Глубины глухих отверстий сверху и снизу: у «штифт-гайка» только сверху, у «гайка-гайка» поровну на оба торца."""
    if dims.get("tli2", 0) > 0:
        each = min(dims["tli"], (length - 1.0) / 2.0)
        return each, each
    return min(dims["tli"], length - 1.0), 0.0


def _standoff_check(dims, length):
    _need(dims, ("d", "P", "s", "tli"), "стойка")
    _positive(dims, ("d", "P", "s", "tli"))
    if length is None or length < 3.0:
        raise ShapeError("длина стойки должна быть не меньше 3 мм")
    if internal_minor_diameter(dims["d"], dims["P"]) >= dims["s"]:
        raise ShapeError("отверстие не помещается в шестигранник")
    if dims.get("tlo", 0) > 0 and dims["d"] > dims["s"]:
        raise ShapeError("штифт толще шестигранника")


def _standoff_volume(dims, length):
    rb = internal_minor_diameter(dims["d"], dims["P"]) / 2.0
    top, bottom = _standoff_depths(dims, length)
    stud = math.pi * (dims["d"] / 2.0) ** 2 * dims.get("tlo", 0.0)
    return hexagon_area(dims["s"]) * length - math.pi * rb ** 2 * (top + bottom) + stud


def _standoff_build(part, dims, length):
    s_, d = dims["s"], dims["d"]
    rb = internal_minor_diameter(d, dims["P"]) / 2.0
    top, bottom = _standoff_depths(dims, length)
    tlo = dims.get("tlo", 0.0)
    half = length / 2.0
    with part.sketch("XOZ") as sk:
        sk.regular_polygon(6, across_flats=s_)
    part.extrude(sk, length, direction="middle")
    if tlo > 0:
        _revolve_profile(part, [(0.0, -half + 0.3), (d / 2.0, -half + 0.3), (d / 2.0, -half - tlo), (0.0, -half - tlo)])
    _revolve_profile(part, [(0.0, half - top), (rb, half - top), (rb, half + 1.0), (0.0, half + 1.0)], cut=True)
    if bottom > 0:
        _revolve_profile(part, [(0.0, -half - 1.0), (rb, -half - 1.0), (rb, -half + bottom), (0.0, -half + bottom)], cut=True)
    part.thread_all(rb)
    if tlo > 0:
        part.thread(d / 2.0)


# --- Т-гайка для профиля: прямоугольный брусок с резьбовым отверстием --------------------------------------------------------
def _tnut_check(dims, length):
    _need(dims, ("d", "P", "l", "w", "h"), "Т-гайка")
    _positive(dims, ("d", "P", "l", "w", "h"))
    if internal_minor_diameter(dims["d"], dims["P"]) >= min(dims["l"], dims["w"]):
        raise ShapeError("отверстие не помещается в гайку")


def _tnut_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    return (dims["l"] * dims["w"] - math.pi * (bore / 2.0) ** 2) * dims["h"]


def _tnut_build(part, dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOZ") as sk:
        sk.rect(-dims["l"] / 2.0, -dims["w"] / 2.0, dims["l"], dims["w"])
    part.extrude(sk, dims["h"], direction="middle")
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")
    part.thread(bore / 2.0)


# --- алюминиевый профиль с T-пазами (сечение и длина) -------------------------------------------------------
# Деталь: сечение (mkga_components/profile_section.py) выдавливается на длину по оси Z; сечение лежит в плоскости XOY
# симметрично относительно начала координат. Объём = площадь сечения (точная формула) * длина.
def _tslot_check(dims: Mapping[str, float], length: float | None) -> None:
    try:
        _ps.check(dims)
    except _ps.SectionError as e:
        raise ShapeError(str(e)) from e
    if length is not None and not length > 0:
        raise ShapeError(f"длина профиля должна быть больше нуля, получено {length}")


def _tslot_volume(dims: Mapping[str, float], length: float | None) -> float:
    return _ps.section(dims).area() * float(length)


def _tslot_build(part, dims: Mapping[str, float], length: float | None) -> None:
    with part.sketch("XOY") as sk:
        _ps.draw(sk, _ps.section(dims))
    part.extrude(sk, float(length))


# --- гайки и болты для T-пазов профиля: ромб-гайка (сухарь), плоская двойная гайка, T-болт ------------------------
# Ромб-гайка и ромб-сухарь: призма-параллелограмм с резьбовым отверстием по центру. l это сторона вдоль оси X, w ширина,
# sh сдвиг верхней стороны относительно нижней вдоль X (габарит по X равен l + sh), h толщина.
def _romb_check(dims, length):
    _need(dims, ("d", "P", "l", "w", "h", "sh"), "ромб-гайка")
    _positive(dims, ("d", "P", "l", "w", "h"))
    if dims["sh"] < 0:
        raise ShapeError("сдвиг sh не может быть отрицательным")
    if internal_minor_diameter(dims["d"], dims["P"]) >= min(dims["l"], dims["w"]):
        raise ShapeError("отверстие не помещается в гайку")


def _romb_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    return (dims["l"] * dims["w"] - math.pi * (bore / 2.0) ** 2) * dims["h"]


def _romb_build(part, dims, length):
    l, w, h, sh = dims["l"], dims["w"], dims["h"], dims["sh"]
    bore = internal_minor_diameter(dims["d"], dims["P"])
    off = (l + sh) / 2.0
    with part.sketch("XOZ") as sk:
        sk.polyline([(-off, -w / 2.0), (-off + l, -w / 2.0), (off, w / 2.0), (off - l, w / 2.0)])
    part.extrude(sk, h, direction="middle")
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")
    part.thread(bore / 2.0)


# Плоская двойная гайка: пластина l x w x h со скруглёнными углами (rc) и двумя резьбовыми отверстиями с шагом s.
def _plate2_check(dims, length):
    _need(dims, ("d", "P", "l", "w", "h", "s"), "плоская двойная гайка")
    _positive(dims, ("d", "P", "l", "w", "h", "s"))
    bore = internal_minor_diameter(dims["d"], dims["P"])
    rc = dims.get("rc", 0.0)
    if bore >= dims["w"] or dims["s"] / 2.0 + bore / 2.0 >= dims["l"] / 2.0:
        raise ShapeError("отверстия не помещаются в пластину")
    if rc < 0 or rc * 2 >= dims["w"]:
        raise ShapeError("радиус скругления углов слишком велик")


def _plate2_section(dims):
    l, w = dims["l"], dims["w"]
    rc = dims.get("rc", 0.0)
    bore = internal_minor_diameter(dims["d"], dims["P"])
    outer = _ps.round_polygon([(-l / 2, -w / 2), (l / 2, -w / 2), (l / 2, w / 2), (-l / 2, w / 2)], [rc] * 4)
    holes = (_ps.Circle(-dims["s"] / 2.0, 0.0, bore / 2.0), _ps.Circle(dims["s"] / 2.0, 0.0, bore / 2.0))
    return _ps.Section(outer, holes)


def _plate2_volume(dims, length):
    return _plate2_section(dims).area() * dims["h"]


def _plate2_build(part, dims, length):
    with part.sketch("XOZ") as sk:
        _ps.draw(sk, _plate2_section(dims))
    part.extrude(sk, dims["h"], direction="middle")
    part.thread_all(internal_minor_diameter(dims["d"], dims["P"]) / 2.0)


# Профиль «молотка» (головки T-гайки и T-болта) в плоскости (u, y): тело высотой hbody шириной l, у дальней грани (y = 0)
# скошенные углы (скос tp по ширине на высоте th), с противоположной стороны шейка шириной bw высотой hb (она входит в узкую
# часть паза). hb = 0: шейки нет, остаётся тело со скосами; tp = 0: скоса нет, это прямоугольник.
def _hammer_points(l, hbody, hb, bw, tp, th):
    pts = []
    if tp > 0 and th > 0:
        pts += [(-l / 2.0 + tp, 0.0), (l / 2.0 - tp, 0.0), (l / 2.0, th)]
    else:
        pts += [(-l / 2.0, 0.0), (l / 2.0, 0.0)]
    pts.append((l / 2.0, hbody))
    if hb > 0:
        pts += [(bw / 2.0, hbody), (bw / 2.0, hbody + hb), (-bw / 2.0, hbody + hb), (-bw / 2.0, hbody)]
    pts.append((-l / 2.0, hbody))
    if tp > 0 and th > 0:
        pts.append((-l / 2.0, th))
    return pts


def _hammer_check_profile(dims, hbody, what):
    l, hb, bw = dims["hl" if what == "bolt" else "l"], dims.get("hb", 0.0), dims.get("bw", 0.0)
    tp, th = dims.get("tp", 0.0), dims.get("th", 0.0)
    if min(hb, tp, th) < 0:
        raise ShapeError("hb, tp, th не могут быть отрицательными")
    if hb > 0 and not 0 < bw <= l:
        raise ShapeError("ширина шейки bw должна быть больше нуля и не больше ширины тела")
    if (tp > 0) != (th > 0):
        raise ShapeError("скос задаётся парой tp и th (обе больше нуля или обе нули)")
    if th > hbody + 1e-9 or 2 * tp >= l:
        raise ShapeError("скос больше тела гайки или головки")


# Т-гайка «молоток» для профиля: профиль по ширине l и высоте h (шейка hb, ширина bw, скос tp x th), глубина w вдоль паза,
# резьбовое отверстие по оси высоты насквозь.
def _hnut_check(dims, length):
    _need(dims, ("d", "P", "l", "w", "h"), "Т-гайка")
    _positive(dims, ("d", "P", "l", "w", "h"))
    hb = dims.get("hb", 0.0)
    if hb >= dims["h"]:
        raise ShapeError("шейка hb выше всей гайки")
    _hammer_check_profile(dims, dims["h"] - hb, "nut")
    bore = internal_minor_diameter(dims["d"], dims["P"])
    narrow = min(dims["w"], dims["l"] - 2 * dims.get("tp", 0.0), dims.get("bw", dims["l"]) if hb > 0 else dims["l"])
    if bore >= narrow:
        raise ShapeError("отверстие не помещается в гайку")


def _hnut_points(dims):
    hb = dims.get("hb", 0.0)
    return _hammer_points(dims["l"], dims["h"] - hb, hb, dims.get("bw", dims["l"]), dims.get("tp", 0.0), dims.get("th", 0.0))


def _hnut_volume(dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    return _polygon_area(_hnut_points(dims)) * dims["w"] - math.pi * (bore / 2.0) ** 2 * dims["h"]


def _hnut_build(part, dims, length):
    bore = internal_minor_diameter(dims["d"], dims["P"])
    with part.sketch("XOY") as sk:
        sk.polyline(_hnut_points(dims))
    part.extrude(sk, dims["w"], direction="middle")
    with part.sketch("XOZ") as hole:
        hole.circle(0, 0, bore / 2.0)
    part.cut_extrude(hole, direction="both")
    part.thread(bore / 2.0)


# T-болт (молоток): головка-«молоток» (тело hl x hh с глубиной hw, шейка hb x bw и скос tp x th как у гайки) и стержень
# диаметром d длиной L (length) с резьбой на всю длину; L считается от нижней грани тела головки (от начала шейки).
# Без hb, tp, th это прежний брусок.
def _tbolt_check(dims, length):
    _need(dims, ("d", "P", "hl", "hw", "hh"), "T-болт")
    _positive(dims, ("d", "P", "hl", "hw", "hh"))
    _hammer_check_profile(dims, dims["hh"], "bolt")
    if dims["d"] > min(dims["hl"], dims["hw"]) + 1e-9:
        raise ShapeError("диаметр стержня больше головки")
    if dims.get("hb", 0.0) > 0 and dims["d"] > dims["bw"] + 1e-9:
        raise ShapeError("диаметр стержня больше шейки")
    if length is not None and not length > 0:
        raise ShapeError(f"длина болта должна быть больше нуля, получено {length}")
    if length is not None and length <= dims.get("hb", 0.0):
        raise ShapeError("длина болта не больше высоты шейки")


def _tbolt_points(dims):
    """Профиль головки в (u, y): тело y от 0 до hh (дальняя грань вверху), шейка под телом (от 0 вниз), стержень вниз."""
    hh = dims["hh"]
    return [(u, hh - y) for u, y in _hammer_points(dims["hl"], hh, dims.get("hb", 0.0), dims.get("bw", dims["hl"]),
                                                  dims.get("tp", 0.0), dims.get("th", 0.0))]


def _polygon_area(points):
    return abs(_ps.path_area([_ps.Seg("L", p, q) for p, q in zip(points, points[1:] + points[:1])]))


def _tbolt_volume(dims, length):
    return (_polygon_area(_tbolt_points(dims)) * dims["hw"]
            + math.pi * (dims["d"] / 2.0) ** 2 * (float(length) - dims.get("hb", 0.0)))


def _tbolt_build(part, dims, length):
    hb, d, big_l = dims.get("hb", 0.0), dims["d"], float(length)
    with part.sketch("XOY") as sk:
        sk.polyline(_tbolt_points(dims))
    part.extrude(sk, dims["hw"], direction="middle")
    _revolve_profile(part, [(0.0, -hb), (d / 2.0, -hb), (d / 2.0, -big_l), (0.0, -big_l)])
    part.thread(d / 2.0)


# --- уголок алюминиевый (L-профиль), пластина-соединитель, крепёжный уголок, регулируемая опора -----------------
# Уголок: сечение L с полками a и b и толщиной t (острые кромки: скругления кромок производителя не моделируются), длина length.
def _angle_section(dims):
    a, b, t = dims["a"], dims["b"], dims["t"]
    return _ps.Section(_ps.round_polygon([(0, 0), (a, 0), (a, t), (t, t), (t, b), (0, b)], [0, 0, 0, 0, 0, 0]), ())


def _angle_check(dims, length):
    _need(dims, ("a", "b", "t"), "уголок")
    _positive(dims, ("a", "b", "t"))
    if dims["t"] >= min(dims["a"], dims["b"]):
        raise ShapeError("толщина уголка должна быть меньше полки")
    if length is not None and not length > 0:
        raise ShapeError(f"длина уголка должна быть больше нуля, получено {length}")


def _angle_volume(dims, length):
    return dims["t"] * (dims["a"] + dims["b"] - dims["t"]) * float(length)


def _angle_build(part, dims, length):
    with part.sketch("XOY") as sk:
        _ps.draw(sk, _angle_section(dims))
    part.extrude(sk, float(length))


# Плоская пластина-соединитель с произвольным контуром и отверстиями. Контур: вершины p1x, p1y, p2x, p2y, ... (по порядку обхода),
# скругление вершины p{i}r (если нет, то rc, по умолчанию 0); отверстия: h1x, h1y, ... одного диаметра hd; толщина t.
def _indexed_points(dims, prefix):
    pts, i = [], 1
    while f"{prefix}{i}x" in dims and f"{prefix}{i}y" in dims:
        pts.append((float(dims[f"{prefix}{i}x"]), float(dims[f"{prefix}{i}y"])))
        i += 1
    return pts


def _point_segment_distance(p, a, b):
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    k = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(p[0] - ax - k * dx, p[1] - ay - k * dy)


def _inside_polygon(p, poly):
    inside = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % len(poly)]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _plate_outline(dims):
    pts = _indexed_points(dims, "p")
    rc = float(dims.get("rc", 0.0))
    return pts, [float(dims.get(f"p{i + 1}r", rc)) for i in range(len(pts))]


def _plate_section(dims):
    pts, radii = _plate_outline(dims)
    holes = tuple(_ps.Circle(x, y, dims["hd"] / 2.0) for x, y in _indexed_points(dims, "h"))
    return _ps.Section(_ps.round_polygon(pts, radii), holes)


def _plate_check(dims, length):
    _need(dims, ("t", "hd"), "пластина")
    _positive(dims, ("t", "hd"))
    pts, radii = _plate_outline(dims)
    if len(pts) < 3:
        raise ShapeError("контур пластины: нужно не меньше трёх вершин (p1x, p1y, p2x, p2y, p3x, p3y)")
    holes = _indexed_points(dims, "h")
    if not holes:
        raise ShapeError("в пластине нет отверстий (h1x, h1y)")
    try:
        sec = _plate_section(dims)
    except _ps.SectionError as exc:
        raise ShapeError(f"контур пластины: {exc}") from None
    if sec.area() <= 0:
        raise ShapeError("контур пластины вырожден")
    r = dims["hd"] / 2.0
    for k, hole in enumerate(holes, 1):
        if not _inside_polygon(hole, pts):
            raise ShapeError(f"отверстие {k} вне контура пластины")
        if min(_point_segment_distance(hole, pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))) < r + 0.3:
            raise ShapeError(f"отверстие {k} слишком близко к краю пластины")
        for j in range(k, len(holes)):
            if math.dist(hole, holes[j]) < 2 * r + 0.3:
                raise ShapeError(f"отверстия {k} и {j + 1} пересекаются")


def _plate_volume(dims, length):
    return _plate_section(dims).area() * dims["t"]


def _plate_build(part, dims, length):
    with part.sketch("XOZ") as sk:
        _ps.draw(sk, _plate_section(dims))
    part.extrude(sk, dims["t"], direction="middle")


# Крепёжный уголок из листа: две полки a (по X) и b (по Y) шириной w, толщина t, внутренний радиус изгиба ri, отверстия hd
# сеткой с шагом hp (первое на расстоянии h0 от наружного угла): nx по ширине, na на полке a, nb на полке b.
def _bracket_section(dims):
    a, b, t, ri = dims["a"], dims["b"], dims["t"], dims.get("ri", 0.0)
    return _ps.Section(_ps.round_polygon([(0, 0), (a, 0), (a, t), (t, t), (t, b), (0, b)], [ri + t, 0, 0, ri, 0, 0]), ())


def _bracket_holes(dims):
    nx, na, nb = int(dims["nx"]), int(dims["na"]), int(dims["nb"])
    p, h0 = dims["hp"], dims["h0"]
    xs = [(k - (nx - 1) / 2.0) * p for k in range(nx)]
    return xs, [h0 + k * p for k in range(na)], [h0 + k * p for k in range(nb)]


def _bracket_check(dims, length):
    _need(dims, ("w", "a", "b", "t", "hd", "hp", "h0", "nx", "na", "nb"), "крепёжный уголок")
    _positive(dims, ("w", "a", "b", "t", "hd", "hp", "h0"))
    ri = dims.get("ri", 0.0)
    if ri < 0 or dims["t"] >= min(dims["a"], dims["b"]):
        raise ShapeError("толщина должна быть меньше полки, радиус изгиба неотрицателен")
    for key in ("nx", "na", "nb"):
        if dims[key] < 0 or dims[key] != int(dims[key]):
            raise ShapeError(f"{key}: число отверстий должно быть целым и неотрицательным")
    if dims["nx"] * (dims["na"] + dims["nb"]) == 0:
        raise ShapeError("в уголке нет отверстий")
    xs, ya, yb = _bracket_holes(dims)
    r = dims["hd"] / 2.0
    if xs and (max(xs) + r > dims["w"] / 2.0 - 0.3):
        raise ShapeError("отверстия выходят за ширину уголка")
    if (ya and max(ya) + r > dims["a"] - 0.3) or (yb and max(yb) + r > dims["b"] - 0.3):
        raise ShapeError("отверстия выходят за полку уголка")
    if (ya and min(ya) - r < dims["t"] + ri + 0.3) or (yb and min(yb) - r < dims["t"] + ri + 0.3):
        raise ShapeError("отверстие заходит на изгиб")
    if dims["nx"] > 1 and dims["hp"] < 2 * r + 0.3:
        raise ShapeError("отверстия пересекаются")


def _bracket_volume(dims, length):
    holes = int(dims["nx"]) * (int(dims["na"]) + int(dims["nb"]))
    return _bracket_section(dims).area() * dims["w"] - holes * math.pi * (dims["hd"] / 2.0) ** 2 * dims["t"]


def _bracket_build(part, dims, length):
    with part.sketch("XOY") as sk:
        _ps.draw(sk, _bracket_section(dims))
    part.extrude(sk, dims["w"], direction="middle")
    xs, ya, yb = _bracket_holes(dims)
    r = dims["hd"] / 2.0
    if ya:                                                    # отверстия на полке a (ось Y): эскиз на плоскости XOZ
        with part.sketch("XOZ") as holes:
            for x in ya:
                for z in xs:
                    holes.circle(x, z, r)
        part.cut_extrude(holes, direction="both")
    if yb:                                                    # на полке b (ось X): эскиз на плоскости YOZ
        with part.sketch("YOZ") as holes:
            for y in yb:
                for z in xs:
                    holes.circle(z, -y, r)               # проверено: на плоскости YOZ эскиз это (z, -y)
        part.cut_extrude(holes, direction="both")


# Регулируемая опора: резьбовой стержень d x L (L от дна опоры до верхнего торца), основание-диск F высотой hp с конической
# шейкой высотой hc до диаметра dn (форма условная, шарнир и гайка не моделируются).
def _foot_points(dims, length=None):
    d, big_f, hp, hc, dn, big_l = dims["d"], dims["F"], dims["hp"], dims["hc"], dims["dn"], dims["L"]
    top = -(big_l - hp - hc)
    return [(0.0, 0.0), (d / 2.0, 0.0), (d / 2.0, top), (dn / 2.0, top), (big_f / 2.0, -(big_l - hp)),
            (big_f / 2.0, -big_l), (0.0, -big_l)]


def _foot_check(dims, length):
    _need(dims, ("d", "P", "F", "hp", "hc", "dn", "L"), "регулируемая опора")
    _positive(dims, ("d", "P", "F", "hp", "hc", "dn", "L"))
    if not (dims["d"] < dims["dn"] <= dims["F"]):
        raise ShapeError("диаметры должны идти по возрастанию: резьба < шейка <= основание")
    if dims["hp"] + dims["hc"] >= dims["L"]:
        raise ShapeError("основание выше стержня: L должна быть больше hp + hc")


def _foot_volume(dims, length):
    return revolved_volume(_foot_points(dims))


def _foot_build(part, dims, length):
    _revolve_profile(part, _foot_points(dims))
    part.thread(dims["d"] / 2.0)


# --- шкив зубчатый (GT2 и др.) и трапецеидальный винт -----------------------------------------------------------
# Шкив: тело вращения по оси OY. Участки сверху вниз: ступица (диаметр hd, длина hl), борт (fd, ft1), зубья (od, tw), борт (fd, ft2);
# участок нулевой длины пропускается. Зубья упрощены гладким цилиндром диаметра вершин зубьев od. Отверстие диаметром bore насквозь.
def _pulley_points(dims):
    segments = [(dims.get("hd", 0.0), dims.get("hl", 0.0)), (dims["fd"], dims.get("ft1", 0.0)), (dims["od"], dims["tw"]),
                (dims["fd"], dims.get("ft2", 0.0))]
    pts: list[Point] = [(dims["bore"] / 2.0, 0.0)]
    y = 0.0
    for dia, length in segments:
        if length <= 0:
            continue
        r = dia / 2.0
        pts.append((r, y))
        y -= length
        pts.append((r, y))
    pts.append((dims["bore"] / 2.0, y))
    out: list[Point] = []                     # убрать повторные точки (одинаковые соседние диаметры дают лишние вершины)
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > 1e-9 or abs(out[-1][1] - p[1]) > 1e-9:
            out.append(p)
    return out


def _pulley_total(dims):
    return dims.get("hl", 0.0) + dims.get("ft1", 0.0) + dims["tw"] + dims.get("ft2", 0.0)


def _pulley_check(dims, length):
    _need(dims, ("bore", "od", "tw", "fd"), "шкив")
    _positive(dims, ("bore", "od", "tw", "fd"))
    for k in ("hl", "ft1", "ft2"):
        if dims.get(k, 0.0) < 0:
            raise ShapeError(f"размер {k} не может быть отрицательным")
    if dims.get("hl", 0.0) > 0 and not dims.get("hd", 0.0) > 0:
        raise ShapeError("у ступицы нужен диаметр hd")
    if dims["fd"] < dims["od"]:
        raise ShapeError("диаметр бортов fd не может быть меньше диаметра зубьев od")
    smallest = min(dims["od"], dims["hd"] if dims.get("hl", 0.0) > 0 else dims["od"])
    if dims["bore"] >= smallest - 1.0:
        raise ShapeError("отверстие слишком велико для шкива (оставьте стенку не меньше 0,5 мм)")


def _pulley_volume(dims, length):
    return revolved_volume(_pulley_points(dims))


def _pulley_build(part, dims, length):
    _revolve_profile(part, _pulley_points(dims))


# Трапецеидальный винт: цилиндр наружным диаметром d (профиль резьбы условный, показывается условным изображением), длина length.
def _lead_check(dims, length):
    _need(dims, ("d", "P"), "трапецеидальный винт")
    _positive(dims, ("d", "P"))
    if dims["P"] >= dims["d"] / 2.0:
        raise ShapeError("шаг слишком велик для диаметра")
    if length is not None and not length > 0:
        raise ShapeError(f"длина винта должна быть больше нуля, получено {length}")


def _lead_volume(dims, length):
    return math.pi * (dims["d"] / 2.0) ** 2 * float(length)


def _lead_build(part, dims, length):
    r, big_l = dims["d"] / 2.0, float(length)
    _revolve_profile(part, [(0.0, 0.0), (r, 0.0), (r, -big_l), (0.0, -big_l)])
    part.thread(r)


# Колесо ролика (для V-паза и гладкое): тело вращения вокруг OY с отверстием bore под подшипник. Профиль по ширине W: торцы
# радиусом rf, скос 45° к вершинам протектора радиусом D/2 на расстоянии xp от середины; rg > 0: между вершинами V-канавка до
# радиуса rg в середине, rg = 0: гладкий протектор. Подшипники и зазоры между половинами ролика не моделируются.
def _wheel_points(dims, length=None):
    r0, rd, big_w, rf, xp, rg = dims["bore"] / 2.0, dims["D"] / 2.0, dims["W"], dims["rf"], dims["xp"], dims.get("rg", 0.0)
    h = big_w / 2.0
    pts = [(r0, -big_w), (rf, -big_w), (rd, -(h + xp))]       # y = 0 сверху, ось ролика вдоль OY
    if rg > 0:
        pts.append((rg, -h))
    pts += [(rd, -(h - xp)), (rf, 0.0), (r0, 0.0)]
    return pts[::-1]


def _wheel_check(dims, length):
    _need(dims, ("bore", "D", "W", "rf", "xp"), "колесо ролика")
    _positive(dims, ("bore", "D", "W", "rf", "xp"))
    rg = dims.get("rg", 0.0)
    if not dims["bore"] / 2.0 < dims["rf"] < dims["D"] / 2.0:
        raise ShapeError("радиусы должны идти по возрастанию: отверстие < торец < вершина протектора")
    if dims["xp"] >= dims["W"] / 2.0:
        raise ShapeError("вершина протектора должна быть ближе к середине, чем торец (xp < W/2)")
    if rg < 0 or (rg > 0 and not dims["bore"] / 2.0 + 1.0 < rg < dims["D"] / 2.0):
        raise ShapeError("радиус канавки rg: 0 (гладкий) или между отверстием и вершиной протектора")


def _wheel_volume(dims, length):
    return revolved_volume(_wheel_points(dims))


def _wheel_build(part, dims, length):
    _revolve_profile(part, _wheel_points(dims))


SHAPES: dict[str, Shape] = {
    "cap_screw": Shape("cap_screw", "Винт с цилиндрической головкой и шестигранным углублением",
                       ("d", "P", "dk", "k", "s", "t"), True, "external",
                       _cap_screw_check, _cap_screw_volume, _cap_screw_build),
    "washer_flat": Shape("washer_flat", "Плоская шайба", ("d1", "d2", "h"), False, "",
                         _washer_check, _washer_volume, _washer_build),
    "csk_screw": Shape("csk_screw", "Винт с потайной головкой и шестигранным углублением",
                       ("d", "P", "dk", "k", "s", "t"), True, "external", _csk_check, _csk_volume, _csk_build),
    "button_screw": Shape("button_screw", "Винт с полукруглой головкой и шестигранным углублением",
                          ("d", "P", "dk", "k", "s", "t"), True, "external", _button_check, _button_volume,
                          _button_build, volume_tol=2e-3, verify=_button_verify),
    "washer_spring": Shape("washer_spring", "Пружинная шайба (кольцо с разрывом, без скручивания)", ("d1", "b", "s"), False,
                           "", _spring_check, _spring_volume, _spring_build, verify=_spring_verify),
    "flange_button_screw": Shape("flange_button_screw", "Винт с полукруглой головкой и фланцем и шестигранным углублением",
                                 ("d", "P", "dk", "dc", "k", "c", "s", "t"), True, "external", _flange_check,
                                 _flange_volume, _flange_build, volume_tol=2e-3, verify=_flange_verify),
    "hex_bolt": Shape("hex_bolt", "Болт с шестигранной головкой", ("d", "P", "s", "k", "dw"), True, "external",
                      _bolt_check, _bolt_volume, _bolt_build, volume_tol=3e-2, verify=_bolt_verify),
    "nut_nyloc": Shape("nut_nyloc", "Самоконтрящаяся гайка с нейлоновым кольцом", ("d", "P", "s", "m", "h", "dw"), False,
                       "internal", _nyloc_check, _nyloc_volume, _nyloc_build, volume_tol=3e-2, verify=_nyloc_verify),
    "set_screw": Shape("set_screw", "Установочный винт с шестигранным углублением (конец с фаской 45°)",
                       ("d", "P", "dp", "s", "t"), True, "external", _set_check, _set_volume, _set_build),
    "pin_dowel": Shape("pin_dowel", "Цилиндрический штифт с фасками", ("d", "c"), True, "", _pin_check, _pin_volume,
                       _pin_build),
    "cyl_slot_screw": Shape("cyl_slot_screw", "Винт с плоской цилиндрической головкой и шлицем или крестом",
                            ("d", "P", "dk", "k", "n", "lc", "t"), True, "external", _flat_check, _flat_volume, _flat_build),
    "csk_slot_screw": Shape("csk_slot_screw", "Винт с потайной головкой и шлицем или крестом",
                            ("d", "P", "dk", "k", "n", "lc", "t"), True, "external", _csk_slot_check, _csk_slot_volume,
                            _csk_slot_build),
    "nut_square": Shape("nut_square", "Квадратная гайка", ("d", "P", "s", "m"), False, "internal", _square_nut_check,
                        _square_nut_volume, _square_nut_build),
    "insert_knurled": Shape("insert_knurled", "Вплавляемая резьбовая вставка (латунь)", ("d", "P", "od", "l"), False, "internal",
                            _insert_check, _insert_volume, _insert_build),
    "standoff_hex": Shape("standoff_hex", "Шестигранная стойка (штифт-гайка или гайка-гайка)", ("d", "P", "s", "tli"), True,
                          "internal", _standoff_check, _standoff_volume, _standoff_build),
    "t_nut": Shape("t_nut", "Т-гайка для профиля (брусок с резьбовым отверстием)", ("d", "P", "l", "w", "h"), False, "internal",
                   _tnut_check, _tnut_volume, _tnut_build),
    "hammer_nut": Shape("hammer_nut", "Т-гайка «молоток» для паза профиля (тело со скосами, шейка, резьбовое отверстие)",
                        ("d", "P", "l", "w", "h"), False, "internal", _hnut_check, _hnut_volume, _hnut_build),
    "nut_hex": Shape("nut_hex", "Шестигранная гайка", ("d", "P", "s", "m", "dw"), False, "internal",
                     _nut_check, _nut_volume, _nut_build, volume_tol=3e-2, verify=_nut_verify),
    "romb_nut": Shape("romb_nut", "Ромб-гайка или ромб-сухарь (призма-параллелограмм с резьбовым отверстием)",
                      ("d", "P", "l", "w", "h", "sh"), False, "internal", _romb_check, _romb_volume, _romb_build),
    "plate_nut2": Shape("plate_nut2", "Плоская двойная гайка (пластина с двумя резьбовыми отверстиями)",
                        ("d", "P", "l", "w", "h", "s"), False, "internal", _plate2_check, _plate2_volume, _plate2_build),
    "t_bolt": Shape("t_bolt", "T-болт (молоток): головка-брусок и стержень с резьбой", ("d", "P", "hl", "hw", "hh"), True,
                    "external", _tbolt_check, _tbolt_volume, _tbolt_build),
    "angle_profile": Shape("angle_profile", "Алюминиевый уголок (L-профиль) заданной длины", ("a", "b", "t"), True, "",
                           _angle_check, _angle_volume, _angle_build),
    "plate_poly": Shape("plate_poly", "Плоская пластина-соединитель: контур по вершинам и отверстия", ("t", "hd"), False, "",
                        _plate_check, _plate_volume, _plate_build),
    "angle_bracket": Shape("angle_bracket", "Крепёжный уголок из листа с отверстиями на полках",
                           ("w", "a", "b", "t", "hd", "hp", "h0", "nx", "na", "nb"), False, "", _bracket_check,
                           _bracket_volume, _bracket_build),
    "leveling_foot": Shape("leveling_foot", "Регулируемая опора: основание-диск и резьбовой стержень",
                           ("d", "P", "F", "hp", "hc", "dn", "L"), False, "external", _foot_check, _foot_volume, _foot_build),
    "pulley": Shape("pulley", "Зубчатый шкив (ступица, борта, зубья гладким цилиндром, отверстие)",
                    ("bore", "od", "tw", "fd"), False, "", _pulley_check, _pulley_volume, _pulley_build),
    "lead_screw": Shape("lead_screw", "Трапецеидальный винт заданной длины", ("d", "P"), True, "external", _lead_check,
                        _lead_volume, _lead_build),
    "roller_wheel": Shape("roller_wheel", "Колесо ролика (V-образное или гладкое) с отверстием под подшипник",
                          ("bore", "D", "W", "rf", "xp"), False, "", _wheel_check, _wheel_volume, _wheel_build),
    "tslot_profile": Shape("tslot_profile", "Алюминиевый профиль с T-пазами (сечение и длина)",
                           _ps.REQUIRED, True, "", _tslot_check, _tslot_volume, _tslot_build),
}


# --- формы в отдельных модулях (C04): каждый модуль даёт SHAPES, DRAWERS, LEGENDS (mkga_components/shape_contract.md) ----
EXTRA_MODULES = ("shape_angle_cast", "shape_stud", "shape_taper_pin", "shape_spring_pin", "shape_flange", "shape_tab_washer", "shape_carriage", "shape_wing_nut", "shape_eye_bolt", "shape_pneumatic_plug", "shape_plug_shoulder", "shape_fit_speed_elbow", "shape_fit_straight",
                 "shape_fit_branch", "shape_fit_cap", "shape_fit_extra", "shape_fit_female", "shape_bearing_kp", "shape_bearing_kfl", "shape_bearing", "shape_coupling_disc", "shape_coupling_slit",
                 "shape_coupling", "shape_shaft_support", "shape_lead_nut", "shape_linear_bushing", "shape_ballscrew", "shape_linear_guide",
                 "shape_angle_inner", "shape_pulley_gt2")


def _load_extra() -> None:
    """Подключить формы и их чертежи из модулей EXTRA_MODULES (порядок импорта любой: модули могут импортировать
    drawing сразу, drawing в конце импортирует shapes, а регистрация чертежей идёт здесь, когда модули уже загружены)."""
    import importlib
    from . import drawing
    for name in EXTRA_MODULES:
        module = importlib.import_module(f"{__package__}.{name}")
        for shape_id, shape in module.SHAPES.items():
            if shape_id in SHAPES:
                raise RuntimeError(f"форма {shape_id} из {name} уже есть")
            SHAPES[shape_id] = shape
        drawing.DRAWERS.update(module.DRAWERS)
        drawing.LEGENDS.update(module.LEGENDS)


EXTRA_MODULES += ("shape_angle_inner_rsi",)
_load_extra()
