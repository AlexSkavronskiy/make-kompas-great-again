"""Формы C04: рельс и каретка линейной направляющей HIWIN (HG и MG).

Рельс и каретка строятся узнаваемыми, а не простым бруском/коробкой: рельс — реальное сечение с двумя
V-образными дорожками качения (45°) по бокам и фасками сверху, каретка — корпус с торцевыми крышками и
уплотнениями, пазом под рельс с губами дорожек, штуцером смазки и (у фланцевой HGW) фланцем.

Размеры, которых нет в таблицах, условные (производные от табличных, документированы в notes JSON):
- рельс: фаска сверху ch = 0.06·HR, дорожка V 45° с центром 0.6·HR ниже верха, раскрытием 0.2·HR;
- каретка: уступ крышки 0.025·W, уплотнения 0.015·W, длина крышки 0.10·L, уплотнения 0.04·L, губы дорожек
  0.06·WR × 0.2·HR на середине паза, фланец HGW сверху (полная ширина W) толщиной 0.28·(H−H1) и выступом
  0.15·W с каждой стороны, штуцер смазки радиусом 0.06·W и выступом 0.10·W с каждого торца (условно: в
  черновике его нет, построение вдоль оси делает выступ на обоих торцах, внутренняя часть поглощена корпусом).

Ось детали: рельс и каретка вдоль OZ, верх в плоскости XOZ (y = 0), тело ниже (y < 0). Отверстия направлены
вдоль OY, их эскизы лежат на XOZ (x эскиза это +X, y эскиза это −Z, см. docs/MODEL3D.md). Каретка строится
симметрично относительно z = 0 (призмы `direction="both"`), чтобы торцевые крышки выходили на оба торца без
смещённых плоскостей.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from .shapes import Shape, ShapeError, _need, _positive, internal_minor_diameter

# Крупный шаг метрической резьбы по ISO 261: нужен только для внутреннего диаметра гладких отверстий под резьбу M.
# В черновиках крепежа задано лишь обозначение Mxl, поэтому шаг принят условно.
_COARSE_PITCH = ((2.0, 0.4), (2.5, 0.45), (3.0, 0.5), (3.5, 0.6), (4.0, 0.7), (5.0, 0.8), (6.0, 1.0),
                 (8.0, 1.25), (10.0, 1.5), (12.0, 1.75))

# --- условные (производные) размеры, их нет в таблицах (см. notes JSON) ---------------------------------
_RAIL_CHAMFER = 0.06    # фаска сверху (45°) = 0.06·HR
_RAIL_GROOVE_Y = 0.6    # центр дорожки ниже верха рельса = 0.6·HR
_RAIL_GROOVE_W = 0.2    # раскрытие дорожки по высоте = 0.2·HR (глубина 45° = раскрытие/2)

_CAP_W = 0.025          # уступ торцевой крышки по ширине (с каждой стороны) = 0.025·W
_SEAL_W = 0.015         # дополнительный уступ уплотнения = 0.015·W
_CAP_L = 0.10           # длина крышки = 0.10·L
_SEAL_L = 0.04          # длина уплотнения = 0.04·L
_LIP_D = 0.06           # глубина губы дорожки в паз = 0.06·WR
_LIP_H = 0.20           # высота губы дорожки = 0.20·HR
_LIP_Y = 0.50           # центр губы от верха паза = 0.50·(HR−H1)
_FLANGE_T = 0.28        # толщина фланца (HGW) = 0.28·(H−H1)
_FLANGE_W = 0.15        # выступ фланца с каждой стороны = 0.15·W
_NIPPLE_R = 0.06        # радиус штуцера смазки = 0.06·W
_NIPPLE_H = 0.10        # выступ штуцера смазки за торец = 0.10·W


def _paint(part, tag: str) -> None:
    """Метка цвета для предпросмотра без КОМПАС (tools/csg_preview.py); у настоящей детали ничего не делает."""
    fn = getattr(part, "paint", None)
    if callable(fn):
        fn(tag)


def _polygon_area(points: Sequence[tuple[float, float]]) -> float:
    """Площадь многоугольника по формуле шнурка (на тех самых точках, что уходят в эскиз КОМПАС)."""
    a2 = 0.0
    for i in range(len(points)):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % len(points)]
        a2 += x1 * y2 - x2 * y1
    return abs(a2) / 2.0


def _thread_pitch(diameter: float) -> float:
    pitch = _COARSE_PITCH[0][1]
    for dia, p in _COARSE_PITCH:
        if dia <= diameter + 1e-9:
            pitch = p
    return pitch


def _thread_minor(dims: Mapping[str, float]) -> float:
    """Внутренний диаметр резьбы M (гладкое отверстие): по крупному шагу ISO 261, если шаг не задан."""
    return internal_minor_diameter(dims["M"], dims.get("P") or _thread_pitch(dims["M"]))


# --- рельс -------------------------------------------------------------------------------------------
def _rail_holes(dims: Mapping[str, float], length: float) -> list[float]:
    """Координаты отверстий вдоль рельса: n = floor((l − 2·E)/P) + 1, первое на E от торца."""
    e, pitch = float(dims["E"]), float(dims["P"])
    n = int(math.floor((float(length) - 2.0 * e) / pitch + 1e-9)) + 1
    return [e + k * pitch for k in range(max(n, 0))]


def _rail_grooves(hr: float) -> tuple[float, float, float, float]:
    """(ch, gy, gw, gd): фаска, центр дорожки, раскрытие, глубина (45°)."""
    ch = _RAIL_CHAMFER * hr
    gy = -_RAIL_GROOVE_Y * hr
    gw = _RAIL_GROOVE_W * hr
    return ch, gy, gw, gw / 2.0


def _rail_outline(wr: float, hr: float) -> list[tuple[float, float]]:
    """Сечение рельса: прямоугольник с фасками сверху и V-дорожками по бокам (против часовой)."""
    ch, gy, gw, gd = _rail_grooves(hr)
    return [(-wr / 2.0 + ch, 0.0), (wr / 2.0 - ch, 0.0), (wr / 2.0, -ch),
            (wr / 2.0, gy + gw / 2.0), (wr / 2.0 - gd, gy), (wr / 2.0, gy - gw / 2.0),
            (wr / 2.0, -hr), (-wr / 2.0, -hr),
            (-wr / 2.0, gy - gw / 2.0), (-wr / 2.0 + gd, gy), (-wr / 2.0, gy + gw / 2.0),
            (-wr / 2.0, -ch)]


def _rail_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("WR", "HR", "D", "h", "d", "P", "E"), "рельс")
    _positive(dims, ("WR", "HR", "D", "h", "d", "P", "E"))
    if dims["d"] >= dims["D"]:
        raise ShapeError("диаметр зенковки D должен быть больше диаметра отверстия d")
    if dims["D"] > dims["WR"]:
        raise ShapeError("зенковка шире рельса WR")
    if dims["h"] >= dims["HR"]:
        raise ShapeError("глубина зенковки h должна быть меньше высоты рельса HR")
    if dims["P"] <= dims["D"]:
        raise ShapeError("шаг отверстий P должен быть больше диаметра зенковки D")
    if dims["E"] <= dims["D"] / 2.0:
        raise ShapeError("отступ E должен быть больше радиуса зенковки")
    ch, _gy, _gw, gd = _rail_grooves(dims["HR"])
    if ch >= dims["WR"] / 2.0 or gd >= dims["WR"] / 2.0:
        raise ShapeError("условные фаска и дорожки не помещаются в ширину рельса WR")
    if length is None or length <= 0:
        raise ShapeError("длина рельса должна быть больше нуля")
    if length < 2.0 * dims["E"]:
        raise ShapeError("длина рельса должна быть не меньше 2·E (два отступа до первых отверстий)")


def _rail_volume(dims: Mapping[str, float], length: float | None) -> float:
    holes = _rail_holes(dims, float(length))
    area = _polygon_area(_rail_outline(dims["WR"], dims["HR"]))
    through = math.pi * (dims["d"] / 2.0) ** 2 * dims["HR"]
    counterbore = math.pi * ((dims["D"] / 2.0) ** 2 - (dims["d"] / 2.0) ** 2) * dims["h"]
    return area * float(length) - len(holes) * (through + counterbore)


def _rail_build(part, dims: Mapping[str, float], length: float | None) -> None:
    wr, hr, d, big_d, h = dims["WR"], dims["HR"], dims["d"], dims["D"], dims["h"]
    length = float(length)
    with part.sketch("XOY") as section:
        section.polyline(_rail_outline(wr, hr))
    part.extrude(section, length)
    for z in _rail_holes(dims, length):
        with part.sketch("XOZ") as hole:                    # y эскиза на XOZ это −Z
            hole.circle(0.0, -z, d / 2.0)
        part.cut_extrude(hole, direction="both")
        with part.sketch("XOZ") as counterbore:
            counterbore.circle(0.0, -z, big_d / 2.0)
        part.cut_extrude(counterbore, h, direction="both")  # вверх воздух, вниз в тело на h


# --- каретка -----------------------------------------------------------------------------------------
def _block_is_flange(dims: Mapping[str, float]) -> bool:
    """Фланцевая каретка HGW: в её таблице нет глубины отверстия Md (отверстия сквозные)."""
    return "Md" not in dims


def _block_flange(dims: Mapping[str, float]) -> tuple[float, float]:
    """(ширина тела Wb, толщина фланца ft): у HGW фланец сверху (полная ширина W), у остальных нет (Wb = W, ft = 0)."""
    w, bh = dims["W"], dims["H"] - dims["H1"]
    if _block_is_flange(dims):
        return w - 2.0 * _FLANGE_W * w, _FLANGE_T * bh
    return w, 0.0


def _block_geom(dims: Mapping[str, float]) -> tuple:
    """Производные размеры каретки (bh, cd, wb, ft, ca, sa, cl, sl, ld, lh, lip_y)."""
    w, h, h1, big_l = dims["W"], dims["H"], dims["H1"], dims["L"]
    wr, hr = dims["WR"], dims["HR"]
    bh = h - h1
    cd = hr - h1
    wb, ft = _block_flange(dims)
    ca = _CAP_W * w
    sa = _SEAL_W * w
    cl = _CAP_L * big_l
    sl = _SEAL_L * big_l
    ld = _LIP_D * wr
    lh = _LIP_H * hr
    lip_y = _LIP_Y * cd
    return bh, cd, wb, ft, ca, sa, cl, sl, ld, lh, lip_y


def _block_body_outline(w: float, wb: float, bh: float, ft: float) -> list[tuple[float, float]]:
    """Наружный контур корпуса: прямоугольник W × bh, у HGW — тавр (фланец W сверху, узкое тело wb ниже)."""
    if ft <= 0.0:
        return [(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, -bh), (-w / 2.0, -bh)]
    return [(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, -ft), (wb / 2.0, -ft), (wb / 2.0, -bh),
            (-wb / 2.0, -bh), (-wb / 2.0, -ft), (-w / 2.0, -ft)]


def _block_hole_depth(dims: Mapping[str, float]) -> float:
    """Глубина крепёжных отверстий от верха: Md (глухие), у HGW без Md — на всю толщину фланца ft."""
    bh = dims["H"] - dims["H1"]
    if _block_is_flange(dims):
        _wb, ft = _block_flange(dims)
        return ft
    depth = dims.get("Md")
    return bh if depth is None or depth >= bh else float(depth)


def _block_check(dims: Mapping[str, float], length: float | None) -> None:
    _need(dims, ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"), "каретка")
    _positive(dims, ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"))
    if dims["H"] <= dims["HR"]:
        raise ShapeError("высота сборки H должна быть больше высоты рельса HR")
    box_height, channel = dims["H"] - dims["H1"], dims["HR"] - dims["H1"]
    if box_height <= 0 or channel <= 0:
        raise ShapeError("зазор H1 должен быть меньше высоты сборки H и высоты рельса HR")
    if dims["WR"] >= dims["W"]:
        raise ShapeError("паз рельса WR должен быть уже каретки W")
    minor = _thread_minor(dims)
    if dims["B"] + minor > dims["W"]:
        raise ShapeError("крепёжные отверстия выходят за ширину каретки W")
    if dims["C"] + minor > dims["L"]:
        raise ShapeError("крепёжные отверстия выходят за длину каретки L")
    if dims["B"] - minor < dims["WR"]:
        raise ShapeError("крепёжные отверстия попадают в паз рельса")
    if not _block_hole_depth(dims) > 0:
        raise ShapeError("глубина крепёжных отверстий должна быть больше нуля")
    bh, _cd, wb, ft, ca, sa, cl, sl, _ld, _lh, _lip_y = _block_geom(dims)
    if _block_is_flange(dims):
        if ft >= bh or wb <= dims["WR"]:
            raise ShapeError("условный фланец не помещается: тело уже паза или фланец выше корпуса")
        if dims["B"] - minor < wb:
            raise ShapeError("крепёжные отверстия фланца попадают на тело каретки")
    if wb - 2.0 * ca - 2.0 * sa <= dims["WR"]:
        raise ShapeError("уплотнение уже паза рельса WR")
    if 2.0 * sl + 2.0 * cl >= dims["L"]:
        raise ShapeError("торцевые крышки и уплотнения длиннее каретки L")


def _block_volume(dims: Mapping[str, float], length: float | None) -> float:
    w, big_l, wr = dims["W"], dims["L"], dims["WR"]
    bh, cd, wb, ft, ca, sa, cl, sl, ld, lh, _lip_y = _block_geom(dims)
    seal_area = (wb - 2.0 * ca - 2.0 * sa) * bh
    cap_area = (wb - 2.0 * ca) * bh
    body_area = wb * bh + ft * (w - wb)
    body_len = big_l - 2.0 * sl - 2.0 * cl
    v = seal_area * (2.0 * sl) + cap_area * (2.0 * cl) + body_area * body_len
    v -= wr * cd * big_l                 # паз под рельс
    v += 2.0 * ld * lh * big_l           # губы дорожек (возвращают часть паза у стенок)
    depth = _block_hole_depth(dims)
    v -= 4.0 * math.pi * (_thread_minor(dims) / 2.0) ** 2 * depth
    v += 2.0 * math.pi * (_NIPPLE_R * w) ** 2 * (_NIPPLE_H * w)   # штуцер смазки: два выступа с торцов
    return v


def _block_build(part, dims: Mapping[str, float], length: float | None) -> None:
    w, big_l, wr = dims["W"], dims["L"], dims["WR"]
    bh, cd, wb, ft, ca, sa, cl, sl, ld, lh, lip_y = _block_geom(dims)
    half = big_l / 2.0
    # вложенные призмы, симметричные по z: уплотнение (вся длина) → крышка → корпус (середина).
    seal_w = wb - 2.0 * ca - 2.0 * sa
    cap_w = wb - 2.0 * ca
    _paint(part, "red")
    with part.sketch("XOY") as sk:
        sk.rect(-seal_w / 2.0, -bh, seal_w, bh)
    part.extrude(sk, half, direction="both")
    _paint(part, "body")
    with part.sketch("XOY") as sk:
        sk.rect(-cap_w / 2.0, -bh, cap_w, bh)
    part.extrude(sk, half - sl, direction="both")
    _paint(part, "metal")
    with part.sketch("XOY") as sk:
        sk.polyline(_block_body_outline(w, wb, bh, ft))
    part.extrude(sk, half - sl - cl, direction="both")
    # паз под рельс снизу по всей длине (низ на 1 мм ниже тела, чтобы паз был открыт).
    with part.sketch("XOY") as sk:
        sk.rect(-wr / 2.0, -bh - 1.0, wr, cd + 1.0)
    part.cut_extrude(sk, direction="both")
    # губы дорожек качения (прямоугольные, возвращают материал у стенок паза).
    lip_top = -bh + cd - lip_y + lh / 2.0
    lip_bottom = lip_top - lh
    _paint(part, "metal")
    with part.sketch("XOY") as sk:
        sk.rect(wr / 2.0 - ld, lip_bottom, ld, lh)
        sk.rect(-wr / 2.0, lip_bottom, ld, lh)
    part.extrude(sk, half, direction="both")
    # крепёжные отверстия сверху (4 шт. в плане B × C).
    minor = _thread_minor(dims)
    depth = _block_hole_depth(dims)
    through = depth >= bh - 1e-9
    for x in (-dims["B"] / 2.0, dims["B"] / 2.0):
        for z in (-dims["C"] / 2.0, dims["C"] / 2.0):
            with part.sketch("XOZ") as hole:                # y эскиза на XOZ это −Z
                hole.circle(x, -z, minor / 2.0)
            part.cut_extrude(hole, None if through else depth, direction="both")
    # штуцер смазки: цилиндр вдоль оси рельса (OZ), круг на XOY у верха; "both" на half + nl,
    # внутренняя часть поглощена корпусом, наружу выступает nl с каждого торца.
    nr, nl = _NIPPLE_R * w, _NIPPLE_H * w
    _paint(part, "brass")
    with part.sketch("XOY") as nip:
        nip.circle(0.0, -1.6 * nr, nr)      # не касаться верха: касание цилиндра и плоскости КОМПАС строит плохо
    part.extrude(nip, half + nl, direction="both")


# --- чертежи -----------------------------------------------------------------------------------------
def draw_linear_rail(dims: Mapping[str, float], length: float | None = None):
    """Рельс: вид сбоку с отверстиями и вид сверху с зенковкой (длинный рельс рисуется укороченным)."""
    from .drawing import (Circle, HIDDEN, Line, THIN, _center_h, _finish, _rect, dim_h, dim_v, num)

    wr, hr, big_d, h, d, pitch, e = (dims[x] for x in ("WR", "HR", "D", "h", "d", "P", "E"))
    real_l = float(length or 1000.0)
    shown = min(real_l, max(4.0 * hr, 2.0 * e + pitch))
    gap = 0.12 * max(shown, hr, wr)
    text = 0.025 * max(shown, hr, wr) + 0.3
    holes = _rail_holes(dims, real_l)
    prims: list = []
    # вид сбоку: прямоугольник HR × shown, отверстия невидимыми линиями
    prims += _rect(0.0, 0.0, shown, -hr)
    for z in holes:
        if z + big_d / 2.0 > shown:
            continue
        prims += [Line(z - d / 2.0, 0.0, z - d / 2.0, -hr, HIDDEN), Line(z + d / 2.0, 0.0, z + d / 2.0, -hr, HIDDEN),
                  Line(z - big_d / 2.0, -h, z + big_d / 2.0, -h, HIDDEN)]
    if shown < real_l:
        x = shown * 0.55
        prims += [Line(x - 0.3 * hr, 0.0, x, -0.2 * hr, THIN), Line(x, -0.2 * hr, x + 0.3 * hr, -hr, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, -hr / 2.0)
    dim_h(prims, 0.0, shown, -hr, -hr - gap, f"l {num(real_l)}", text)
    dim_v(prims, -hr, 0.0, shown, shown + gap, f"HR {num(hr)}", text)
    if holes:
        first = holes[0]
        dim_h(prims, 0.0, first, 0.0, gap, f"E {num(e)}", text)
        dim_v(prims, -h, 0.0, -big_d / 2.0, -big_d / 2.0 - gap, f"h {num(h)}", text)
        if len(holes) > 1 and holes[1] <= shown:
            dim_h(prims, first, holes[1], -hr, -hr - gap * 2.0, f"P {num(pitch)}", text)
    side = (-gap * 2.4, -hr - gap * 3.2, shown + gap * 1.2, gap * 1.8)
    # вид сверху: полоса WR и окружности D/d
    top0 = side[1] - gap * 1.0 - wr
    prims += _rect(0.0, top0, shown, top0 + wr)
    for z in holes:
        if z + big_d / 2.0 > shown:
            continue
        prims += [Circle(z, top0 + wr / 2.0, big_d / 2.0), Circle(z, top0 + wr / 2.0, d / 2.0, THIN)]
    _center_h(prims, -gap * 0.4, shown + gap * 0.4, top0 + wr / 2.0)
    dim_v(prims, top0, top0 + wr, shown, shown + gap, f"WR {num(wr)}", text)
    if holes:
        z = holes[0]
        dim_h(prims, z - big_d / 2.0, z + big_d / 2.0, top0 + wr, top0 + wr + gap, f"D {num(big_d)}", text)
        dim_h(prims, z - d / 2.0, z + d / 2.0, top0, top0 - gap, f"d {num(d)}", text)
    top = (-gap * 2.4, top0 - gap * 1.8, shown + gap * 1.2, top0 + wr + gap * 1.8)
    return _finish(prims, [side, top], (("Вид сбоку", "слева"), ("Вид сверху", "справа")))


def draw_linear_block(dims: Mapping[str, float], length: float | None = None):
    """Каретка: вид с торца (коробка с пазом и рельс условно) и вид сверху с крепёжными отверстиями."""
    from .drawing import (Circle, HIDDEN, Line, THIN, Text, _center_h, _center_v, _finish, _poly, _rect, dim_h, dim_v, num)

    w, big_h, h1, big_l = dims["W"], dims["H"], dims["H1"], dims["L"]
    b, c, wr, hr, thread = (dims[x] for x in ("B", "C", "WR", "HR", "M"))
    box_height, channel = big_h - h1, hr - h1
    gap = 0.12 * max(w, big_h, big_l)
    text = 0.025 * max(w, big_h, big_l) + 0.3
    prims: list = []
    # вид с торца: коробка с пазом снизу, рельс показан тонкой линией (условно)
    outline = [(-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, -box_height), (wr / 2.0, -box_height),
               (wr / 2.0, -box_height + channel), (-wr / 2.0, -box_height + channel), (-wr / 2.0, -box_height),
               (-w / 2.0, -box_height)]
    prims += _poly(outline)
    prims += _rect(-wr / 2.0, -big_h, wr / 2.0, -big_h + hr, THIN)
    depth = _block_hole_depth(dims)
    for x in (-b / 2.0, b / 2.0):
        prims.append(Line(x, 0.0, x, -min(depth, box_height), HIDDEN))
    _center_v(prims, 0.0, gap * 0.4, -big_h - gap * 0.4)
    dim_h(prims, -w / 2.0, w / 2.0, 0.0, gap, f"W {num(w)}", text)
    dim_v(prims, -big_h, 0.0, -w / 2.0, -w / 2.0 - gap, f"H {num(big_h)}", text)
    dim_v(prims, -big_h, -box_height, w / 2.0, w / 2.0 + gap, f"H1 {num(h1)}", text)
    dim_v(prims, -big_h, -big_h + hr, -wr / 2.0, -wr / 2.0 - gap, f"HR {num(hr)}", text)
    dim_h(prims, -wr / 2.0, wr / 2.0, -big_h, -big_h - gap, f"WR {num(wr)}", text)
    end = (-w / 2.0 - gap * 3.0, -big_h - gap * 2.6, w / 2.0 + gap * 3.2, gap * 1.6)
    # вид сверху: W × L и четыре отверстия B × C
    ox = end[2] + gap * 2.0 + w / 2.0
    prims += _rect(ox - w / 2.0, -big_l / 2.0, ox + w / 2.0, big_l / 2.0)
    for x in (-b / 2.0, b / 2.0):
        for y in (-c / 2.0, c / 2.0):
            prims.append(Circle(ox + x, y, thread / 2.0))
    _center_h(prims, ox - w / 2.0 - gap * 0.4, ox + w / 2.0 + gap * 0.4, 0.0)
    _center_v(prims, ox, -big_l / 2.0 - gap * 0.4, big_l / 2.0 + gap * 0.4)
    dim_h(prims, ox - w / 2.0, ox + w / 2.0, big_l / 2.0, big_l / 2.0 + gap, f"W {num(w)}", text)
    dim_v(prims, -big_l / 2.0, big_l / 2.0, ox + w / 2.0, ox + w / 2.0 + gap, f"L {num(big_l)}", text)
    dim_h(prims, ox - b / 2.0, ox + b / 2.0, -c / 2.0, -big_l / 2.0 - gap, f"B {num(b)}", text)
    dim_v(prims, -c / 2.0, c / 2.0, ox - b / 2.0, ox - b / 2.0 - gap, f"C {num(c)}", text)
    prims.append(Text(ox + b / 2.0 + gap * 0.3, c / 2.0 + gap * 0.3, f"M{num(thread)}", "w"))
    top = (ox - w / 2.0 - gap * 1.8, -big_l / 2.0 - gap * 1.8,
           ox + w / 2.0 + gap * 2.6, big_l / 2.0 + gap * 1.6)
    return _finish(prims, [end, top], (("Вид с торца", "слева"), ("Вид сверху", "справа")))


SHAPES: dict[str, Shape] = {
    "linear_rail": Shape("linear_rail", "Рельс профильной линейной направляющей",
                         ("WR", "HR", "D", "h", "d", "P", "E"), True, "",
                         _rail_check, _rail_volume, _rail_build),
    "linear_block": Shape("linear_block", "Каретка линейной направляющей",
                          ("W", "H", "H1", "L", "B", "C", "WR", "HR", "M"), False, "",
                          _block_check, _block_volume, _block_build),
}

DRAWERS: dict = {"linear_rail": draw_linear_rail, "linear_block": draw_linear_block}

LEGENDS: dict[str, list[tuple[str, str, str]]] = {
    "linear_rail": [
        ("WR", "ширина рельса", "WR"),
        ("HR", "высота рельса", "HR"),
        ("D", "диаметр зенковки", "D"),
        ("h", "глубина зенковки", "h"),
        ("d", "диаметр отверстия", "d"),
        ("P", "шаг отверстий", "P"),
        ("E", "отступ до 1-го отверстия", "E"),
        ("l", "длина рельса", ""),
    ],
    "linear_block": [
        ("W", "ширина каретки", "W"),
        ("H", "высота сборки", "H"),
        ("H1", "зазор до низа рельса", "H1"),
        ("L", "длина каретки", "L"),
        ("B", "шаг отверстий по ширине", "B"),
        ("C", "шаг отверстий вдоль", "C"),
        ("WR", "ширина рельса", "WR"),
        ("HR", "высота рельса", "HR"),
        ("M", "резьба крепления", "M"),
        ("Md", "глубина отверстия", "Md"),
    ],
}
