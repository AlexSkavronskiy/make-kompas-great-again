"""Форма C04: зубчатый шкив 2GT (GT2, шаг 2 мм) с настоящими зубьями.

Отличается от формы «pulley» тем, что зубчатая зона строится не гладким цилиндром по вершинам зубьев, а призмой
с настоящими канавками 2GT (условный профиль, см. ниже). Сегменты те же, что у «pulley»: ступица (hd, hl), борт
(fd, ft1), зубчатая зона (od, tw), борт (fd, ft2); сквозное отверстие bore.

Профиль канавки 2GT условный (числа, которых нет в таблице, взяты из общедоступного профиля шкива GT2 и описаны в
notes): глубина 0,75 мм от окружности вершин, дно — дуга окружности радиусом 0,555 мм, боковые стороны касаются дуги
дна, раскрытие у окружности вершин около 1,40 мм; скругление кромок вершин не делается. Если площадка зуба у вершин
была бы меньше 0,25 мм, ширину канавки уменьшают (глубина не меняется). Дуги заменяются ломаной (8 точек на дугу),
и та же ломаная идёт и в КОМПАС, и в расчёт площади (теорема Гаусса), поэтому формула объёма точная.

Ось детали OY, верх в плоскости XOZ (y = 0), тело ниже. Ориентация выбрана так, чтобы призма зубьев (диаметр od) не
вылезала там, где должен быть меньший диаметр: ступица (hd < od) всегда внизу, дальний борт (ft2) сверху. Призма
выдавливается с XOZ вниз на длину ft2 + tw + ft1 (борта fd >= od накрывают её), затем вращением приклеиваются борта и
ступица, затем вырезается отверстие.

У шкива со ступицей (hl > 0) в ступице два радиальных отверстия под установочные винты M3 (условные размеры, см.
notes): они перпендикулярны оси, стоят под 90° друг к другу, в середине длины ступицы, и идут от наружной поверхности
ступицы до отверстия. Одно отверстие вдоль X (эскиз-окружность на YOZ, вырез по нормали −X на глубину радиуса ступицы),
другое вдоль Z (эскиз на XOY, вырез по нормали +Z). Объём каждого — цилиндр радиуса a, пересечённый кольцом rb..R вдоль
своей оси: V = ∫ 2√(a²−u²)·(√(R²−u²) − √(rb²−u²)) du по u ∈ [−a, a] (u — координата поперёк отверстия, перпендикулярная
обеим осям), считается квадратурой Гаусса–Лежандра. Резьба M3 ставится условным изображением на обе цилиндрические
грани (part.thread по face_index).
"""

from __future__ import annotations

import math
from typing import Mapping

from .shapes import Point, Shape, ShapeError, _need, _positive, _revolve_profile, internal_minor_diameter

# Условный профиль 2GT (из общедоступного профиля шкива GT2; в таблицах этих чисел нет).
GROOVE_DEPTH = 0.75       # глубина канавки от окружности вершин, мм
GROOVE_BOTTOM_R = 0.555   # радиус дуги дна канавки, мм
GROOVE_MOUTH = 1.40       # раскрытие канавки у окружности вершин (хорда), мм
LAND_MIN = 0.25           # наименьшая площадка зуба у вершин, мм; уже — канавку сужаем
PER_ARC = 8               # точек на дугу (8–10): и для КОМПАС, и для площади

# Два установочных винта M3 в ступице (условные: в таблице их нет, но у реальных шкивов GT2 со ступицей они есть, 90°).
SETSCREW_R = internal_minor_diameter(3.0, 0.5) / 2.0   # радиус отверстия под M3: D1 = 3 − 1,0825·0,5 ≈ 2,459 мм


def _gauss_legendre(n: int) -> tuple[list[float], list[float]]:
    """Узлы и веса Гаусса–Лежандра на [−1, 1] (итерация Ньютона по многочлену Лежандра)."""
    xs: list[float] = []
    ws: list[float] = []
    m = (n + 1) // 2
    for i in range(m):
        z = math.cos(math.pi * (i + 0.75) / (n + 0.5))
        for _ in range(100):
            p0, p1 = 1.0, z
            for k in range(2, n + 1):
                p0, p1 = p1, ((2.0 * k - 1.0) * z * p1 - (k - 1.0) * p0) / k
            pp = n * (z * p1 - p0) / (z * z - 1.0)
            z1 = z - p1 / pp
            if abs(z - z1) < 1e-15:
                break
            z = z1
        w = 2.0 / ((1.0 - z * z) * pp * pp)
        xs.append(-z)
        ws.append(w)
        xs.append(z)
        ws.append(w)
    order = sorted(range(len(xs)), key=lambda j: xs[j])
    return [xs[j] for j in order], [ws[j] for j in order]


_GL_XS, _GL_WS = _gauss_legendre(64)


def _set_screw_hole_volume(a: float, rb: float, R: float) -> float:
    """Объём одного радиального отверстия под установочный винт (цилиндр радиуса a вдоль X или Z),

    ограниченного кольцом rb..R вдоль оси детали: ∫∫_диск (√(R²−u²) − √(rb²−u²)) du dv, u поперёк отверстия
    (u = z для отверстия вдоль X, перпендикулярна и оси детали, и оси отверстия). Подстановка u = a·sin θ делает
    подынтегральную функцию гладкой, Гаусс–Лежандр сходится до машинной точности.
    """
    h = math.pi / 2.0
    total = 0.0
    for t, w in zip(_GL_XS, _GL_WS):
        th = h * t
        u = a * math.sin(th)
        g = 2.0 * a * a * math.cos(th) ** 2 * (math.sqrt(R * R - u * u) - math.sqrt(rb * rb - u * u))
        total += w * g
    return h * total


def _polygon_area(points: list[Point]) -> float:
    """Площадь замкнутого многоугольника (теорема Гаусса), по тем же точкам, что идут в КОМПАС."""
    s = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _mouth_half_angle(rt: float, z: int) -> float:
    """Полуугол раскрытия канавки у окружности вершин; сужается, если площадка зуба меньше LAND_MIN."""
    period = 2.0 * math.pi / z
    alpha = math.asin(min(1.0, (GROOVE_MOUTH / 2.0) / rt))
    land = period * rt - 2.0 * alpha * rt
    if land < LAND_MIN:
        alpha = period / 2.0 - LAND_MIN / (2.0 * rt)
    if not alpha > 0.0:
        raise ShapeError("канавка 2GT не помещается в шаг зубьев (слишком много зубьев или мал диаметр)")
    return alpha


def _tangent_inward(pt: Point, center: Point, rb: float, rt: float) -> tuple[Point, float]:
    """Точка касания (и её угол от центра) для боковой стороны, идущей от pt внутрь к окружности дна."""
    px, py = pt
    cx, cy = center
    dx, dy = px - cx, py - cy
    dist = math.hypot(dx, dy)
    base = math.atan2(dy, dx)
    phi = math.acos(min(1.0, rb / dist))
    for s in (1.0, -1.0):
        ang = base + s * phi
        qx = cx + rb * math.cos(ang)
        qy = cy + rb * math.sin(ang)
        if math.hypot(qx, qy) < rt:          # касание со стороны оси (внутрь), а не наружу
            return (qx, qy), ang
    raise ShapeError("не удалось построить профиль канавки 2GT")


def _star_points(rt: float, z: int) -> list[Point]:
    """Замкнутая ломаная зубчатого сечения (окружность вершин с z канавками), против часовой стрелки."""
    alpha = _mouth_half_angle(rt, z)
    rc = rt - GROOVE_DEPTH + GROOVE_BOTTOM_R          # центр дуги дна
    rb = GROOVE_BOTTOM_R
    ca, sa = math.cos(alpha), math.sin(alpha)
    pt_up = (rt * ca, rt * sa)
    pt_lo = (rt * ca, -rt * sa)
    t_up, beta = _tangent_inward(pt_up, (rc, 0.0), rb, rt)
    t_lo = (t_up[0], -t_up[1])                        # канавка симметрична
    # дуга дна от t_lo (угол 2π−β) к t_up (угол β) через угол π (стороной к оси)
    arc: list[Point] = []
    for i in range(PER_ARC + 1):
        ang = (2.0 * math.pi - beta) - (2.0 * math.pi - 2.0 * beta) * i / PER_ARC
        arc.append((rc + rb * math.cos(ang), rb * math.sin(ang)))
    local = [pt_lo] + arc + [pt_up]
    out: list[Point] = []
    for k in range(z):
        th = 2.0 * math.pi * k / z
        c, s = math.cos(th), math.sin(th)
        for x, y in local:
            out.append((x * c - y * s, x * s + y * c))
        a0 = th + alpha
        a1 = th + 2.0 * math.pi / z - alpha          # площадка зуба до следующей канавки
        for i in range(1, PER_ARC):
            ang = a0 + (a1 - a0) * i / PER_ARC
            out.append((rt * math.cos(ang), rt * math.sin(ang)))
    return out


def _star_area(rt: float, z: int) -> float:
    return _polygon_area(_star_points(rt, z))


def _side_profile(dims: Mapping[str, float]) -> list[Point]:
    """Правая половина сечения (для чертежа), сверху вниз: борт ft2, зубья, борт ft1, ступица."""
    segments = [(dims["fd"], dims.get("ft2", 0.0)), (dims["od"], dims["tw"]),
                (dims["fd"], dims.get("ft1", 0.0)), (dims.get("hd", 0.0), dims.get("hl", 0.0))]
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
    out: list[Point] = []
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > 1e-9 or abs(out[-1][1] - p[1]) > 1e-9:
            out.append(p)
    return out


def _total(dims: Mapping[str, float]) -> float:
    return dims.get("ft2", 0.0) + dims["tw"] + dims.get("ft1", 0.0) + dims.get("hl", 0.0)


def _pulley_gt2_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("bore", "od", "tw", "fd", "z"), "шкив")
    _positive(dims, ("bore", "od", "tw", "fd", "z"))
    for k in ("hl", "ft1", "ft2"):
        if dims.get(k, 0.0) < 0:
            raise ShapeError(f"размер {k} не может быть отрицательным")
    if dims.get("hl", 0.0) > 0 and not dims.get("hd", 0.0) > 0:
        raise ShapeError("у ступицы нужен диаметр hd")
    if dims["fd"] < dims["od"]:
        raise ShapeError("диаметр бортов fd не может быть меньше диаметра зубьев od")
    z = dims["z"]
    if float(z) != int(z) or z < 3:
        raise ShapeError("число зубьев z должно быть целым и не меньше 3")
    root = dims["od"] - 2.0 * GROOVE_DEPTH                    # диаметр дна канавок
    if root <= dims["bore"] + 1.0:
        raise ShapeError("диаметр дна канавок (od − 1,5 мм) должен быть больше диаметра отверстия + 1 мм")
    if dims.get("hl", 0.0) > 0 and dims["hd"] <= dims["bore"] + 1.0:
        raise ShapeError("диаметр ступицы hd должен быть больше диаметра отверстия + 1 мм")
    if dims.get("hl", 0.0) > 0 and dims["hl"] <= 2.0 * SETSCREW_R + 1.0:
        raise ShapeError("длина ступицы hl должна быть больше диаметра отверстия под установочный винт M3 + 1 мм")
    _star_points(dims["od"] / 2.0, int(z))                   # канавка должна помещаться в шаг


def _pulley_gt2_volume(dims: Mapping[str, float], length: float | None) -> float:
    bore, od, tw, fd = dims["bore"], dims["od"], dims["tw"], dims["fd"]
    ft1 = dims.get("ft1", 0.0)
    ft2 = dims.get("ft2", 0.0)
    hd = dims.get("hd", 0.0)
    hl = dims.get("hl", 0.0)
    z = int(dims["z"])
    area = _star_area(od / 2.0, z)
    fd_r = fd / 2.0
    solid = math.pi * fd_r ** 2 * (ft2 + ft1) + area * tw + math.pi * (hd / 2.0) ** 2 * hl
    volume = solid - math.pi * (bore / 2.0) ** 2 * _total(dims)
    if hl > 0:   # минус два отверстия под установочные винты M3 в ступице
        volume -= 2.0 * _set_screw_hole_volume(SETSCREW_R, bore / 2.0, hd / 2.0)
    return volume


def _pulley_gt2_build(part, dims: Mapping[str, float], length: float | None) -> None:
    od, tw, fd = dims["od"], dims["tw"], dims["fd"]
    bore = dims["bore"]
    ft1 = dims.get("ft1", 0.0)
    ft2 = dims.get("ft2", 0.0)
    hd = dims.get("hd", 0.0)
    hl = dims.get("hl", 0.0)
    z = int(dims["z"])
    total = _total(dims)

    # 1) призма зубчатого сечения с XOZ вниз на длину ft2 + tw + ft1
    prism_len = ft2 + tw + ft1
    if prism_len <= 0:
        raise ShapeError("ширина зубьев и бортов должна быть больше нуля")
    with part.sketch("XOZ") as sk:
        sk.polyline(_star_points(od / 2.0, z))
    part.extrude(sk, prism_len, direction="reverse")

    # 2) борта (fd >= od накрывают призму) и ступица (снизу) — вращением
    if ft2 > 0:
        _revolve_profile(part, [(0.0, 0.0), (fd / 2.0, 0.0), (fd / 2.0, -ft2), (0.0, -ft2)])
    if ft1 > 0:
        y0 = -(ft2 + tw)
        _revolve_profile(part, [(0.0, y0), (fd / 2.0, y0), (fd / 2.0, y0 - ft1), (0.0, y0 - ft1)])
    if hl > 0:
        y0 = -(ft2 + tw + ft1)
        _revolve_profile(part, [(0.0, y0), (hd / 2.0, y0), (hd / 2.0, y0 - hl), (0.0, y0 - hl)])

    # 3) сквозное отверстие
    _revolve_profile(part, [(0.0, 0.0), (bore / 2.0, 0.0), (bore / 2.0, -total), (0.0, -total)], cut=True)

    # 4) два радиальных отверстия под установочные винты M3 в ступице (90° друг к другу, середина длины ступицы)
    if hl > 0:
        ym = -(ft2 + tw + ft1) - hl / 2.0                # середина ступицы (y < 0)
        with part.sketch("YOZ") as sk:                   # ось отверстия вдоль X; нормаль YOZ это −X
            sk.circle(0.0, -ym, SETSCREW_R)              # эскиз: x→−Z, y→−Y, центр (0, −ym)
        part.cut_extrude(sk, hd / 2.0, direction="normal")   # режет на −X (от оси к наружной поверхности)
        with part.sketch("XOY") as sk:                   # ось отверстия вдоль Z; нормаль XOY это +Z
            sk.circle(0.0, ym, SETSCREW_R)
        part.cut_extrude(sk, hd / 2.0, direction="normal")   # режет на +Z
        part.thread(SETSCREW_R, face_index=0)          # условная резьба M3 на первой грани (объём не меняет)
        part.thread(SETSCREW_R, face_index=1)          # и на второй (два отверстия под 90°)


def draw_pulley_gt2(dims: Mapping[str, float], length: float | None = None):
    """Шкив GT2: разрез по оси слева и вид с торца (зубчатый контур) справа."""
    from .drawing import Circle, Poly, THIN, _center_h, _center_v, _finish, dim_h, dim_v, num

    bore, od, tw, fd = dims["bore"], dims["od"], dims["tw"], dims["fd"]
    z = int(dims["z"])
    total = _total(dims)
    big_d = max(fd, od, dims.get("hd", 0.0))
    gap = 0.16 * max(big_d, total)
    text = gap * 0.28

    right = _side_profile(dims)
    prims: list = [Poly(tuple(right), "#C4C7CB"), Poly(tuple((-x, y) for x, y in right), "#C4C7CB")]
    _center_v(prims, 0.0, gap * 0.4, -total - gap * 0.4)
    dim_h(prims, -od / 2.0, od / 2.0, -total, -total - gap, f"Ø{num(od)}", text)
    dim_v(prims, -total, 0.0, big_d / 2.0, big_d / 2.0 + gap, f"{num(total)}", text)
    dim_h(prims, -bore / 2.0, bore / 2.0, 0.0, gap, f"Ø{num(bore)}", text)
    side = (-big_d / 2.0 - gap * 0.6, -total - gap * 1.8, big_d / 2.0 + gap * 2.6, gap * 1.8)

    cx = side[2] + gap * 0.8 + big_d / 2.0
    cy = -total / 2.0
    star = _star_points(od / 2.0, z)
    prims += [Poly(tuple((cx + x, cy + y) for x, y in star), "#C4C7CB"),
              Circle(cx, cy, fd / 2.0, THIN), Circle(cx, cy, bore / 2.0)]
    _center_h(prims, cx - big_d / 2.0 - gap * 0.4, cx + big_d / 2.0 + gap * 0.4, cy)
    _center_v(prims, cx, cy - big_d / 2.0 - gap * 0.4, cy + big_d / 2.0 + gap * 0.4)
    top = (cx - big_d / 2.0 - gap * 0.6, cy - big_d / 2.0 - gap * 0.6, cx + big_d / 2.0 + gap * 0.6, cy + big_d / 2.0 + gap * 0.6)
    return _finish(prims, [side, top], (("Разрез", "слева"), ("Вид с торца", "справа")))


SHAPES: dict[str, Shape] = {
    "pulley_gt2": Shape("pulley_gt2", "Шкив зубчатый GT2 (ступица, борта, настоящие зубья 2GT, отверстие, винты M3)",
                        ("bore", "od", "tw", "fd", "z"), False, "internal",
                        _pulley_gt2_check, _pulley_gt2_volume, _pulley_gt2_build,
                        volume_tol=2e-3),   # КОМПАС неточен на пересечении цилиндров отверстий и ступицы (~1e-3)
}

DRAWERS: dict = {"pulley_gt2": draw_pulley_gt2}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "pulley_gt2": [("bore", "диаметр отверстия", "bore"), ("od", "диаметр вершин зубьев", "od"),
                   ("tw", "ширина зубьев", "tw"), ("fd", "диаметр бортов", "fd"),
                   ("ft1", "толщина борта у ступицы", "ft1"), ("ft2", "толщина дальнего борта", "ft2"),
                   ("hd", "диаметр ступицы", "hd"), ("hl", "длина ступицы", "hl"), ("z", "число зубьев", "z")],
}
