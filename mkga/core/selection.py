"""Выделенное в активном документе КОМПАС (A27, M03, M07): что выбрал человек, словами и числами.

Только чтение. Факты v25.0.5.0 (проба 10.12.2026, docs/MODEL3D.md, раздел «Выделение»):

- менеджер выделения: `IKompasDocument3D.SelectionManager` (у чертежа `IKompasDocument2D1.SelectionManager`);
  `SelectedObjects` отдаёт кортеж при нескольких объектах, один объект или None;
- тип объекта: `ModelObjectType` (грань 6, ребро 7, плоскости 1-3, оси 71-73 и т. п.); `obj.Part` это IPart7
  владельца: у грани компонента сборки это сам компонент (`Reference` совпадает, `FileName` путь к детали);
- геометрия грани компонента читается в СИСТЕМЕ КООРДИНАТ ДЕТАЛИ: для координат сборки её надо перенести
  положением компонента (начало и оси `Placement`), что здесь и делается;
- ось цилиндрической грани напрямую не отдаётся: направление = векторное произведение нормалей в двух точках,
  центр = точка − r·нормаль. Точку и нормаль брать у `MathSurface` (одни параметры, нормаль цилиндра всегда
  радиально наружу); `face.GetPoint` берёт параметры грани, `face.GetNormal` смотрит по материалу (у отверстия к
  оси): вместе они дают сдвинутую ось. Отверстие: `NormalOrientation` False.
- у `IFace` в 23.0.3.0 отсутствует `GetNormal`: нормаль плоской грани берётся у `MathSurface` с учётом
  `NormalOrientation`.
"""

from __future__ import annotations

import math
from typing import Any

from . import com_iface
from . import constants as C
from .kompas import Kompas, com_errors

FACE, EDGE = C.o3d_face, C.o3d_edge
_PLANES = {C.o3d_planeXOY: "XOY", C.o3d_planeXOZ: "XOZ", C.o3d_planeYOZ: "YOZ"}
_CONSTRUCTION_PLANES = {
    C.o3d_planeOffset, C.o3d_planeAngle, C.o3d_plane3Points, C.o3d_planeNormal,
    C.o3d_planeTangent, C.o3d_planeEdgePoint, C.o3d_planeParallel, C.o3d_planePerpendicular,
    C.o3d_planeLineToEdge, C.o3d_planeLineToPlane, C.o3d_planeMiddle, C.o3d_planeParam,
    C.o3d_PlaneByPointAndTangentToFace, C.o3d_PlaneByPlaneCurve, C.o3d_PlaneUnhistoried,
}
_HOLE_FEATURES = {C.o3d_cutExtrusion, C.o3d_holeOperation, C.o3d_Hole3D}
_AXES = {C.o3d_axisOX: "OX", C.o3d_axisOY: "OY", C.o3d_axisOZ: "OZ"}


def _vec(obj, name: str, *args) -> tuple[float, float, float]:
    outs = com_iface.out_doubles(3)
    com_iface.invoke_with_outs(obj, name, *args, *outs)
    return tuple(round(float(o.value), 9) for o in outs)  # type: ignore[return-value]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return None if n < 1e-12 else tuple(round(c / n, 9) for c in v)


class _Frame:
    """Перенос из системы координат детали-компонента в систему сборки (начало + оси Placement)."""

    def __init__(self, part) -> None:
        self.origin, self.axes = (0.0, 0.0, 0.0), ((1.0, 0, 0), (0, 1.0, 0), (0, 0, 1.0))
        placement = getattr(part, "Placement", None)
        if placement is None:
            return
        try:
            self.origin = _vec(placement, "GetOrigin")
            self.axes = tuple(_vec(placement, "GetVector", axis) for axis in (C.o3d_axisOX, C.o3d_axisOY, C.o3d_axisOZ))
        except Exception:     # noqa: BLE001 - у самой детали (не компонента) положения нет: оставляем единичное
            self.origin, self.axes = (0.0, 0.0, 0.0), ((1.0, 0, 0), (0, 1.0, 0), (0, 0, 1.0))

    def point(self, p):
        return tuple(round(self.origin[i] + sum(self.axes[k][i] * p[k] for k in range(3)), 6) for i in range(3))

    def vector(self, v):
        return tuple(round(sum(self.axes[k][i] * v[k] for k in range(3)), 9) for i in range(3))


def _face(face, frame: _Frame, face_get_normal: bool | None) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "face", "area_mm2": round(float(face.GetArea(C.ksLUnMM)), 6)}
    surface = face.MathSurface
    u0, u1 = float(surface.ParamUMin), float(surface.ParamUMax)
    v0, v1 = float(surface.ParamVMin), float(surface.ParamVMax)
    um, vm = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    # face.GetPoint берёт параметры ГРАНИ (обрезает до края), face.GetNormal параметры поверхности и смотрит
    # по материалу; у surface обе согласованы, нормаль цилиндра всегда радиально наружу (живой v25, 10.12.2026).
    point = _vec(surface, "GetPoint", um, vm)
    if face.IsPlanar:
        if face_get_normal is None:
            face_get_normal = callable(getattr(face, "GetNormal", None))
        if face_get_normal:
            normal = _vec(face, "GetNormal", um, vm)
        else:
            normal = _vec(surface, "GetNormal", um, vm)
            if not face.NormalOrientation:
                normal = tuple(-c for c in normal)
        out.update(surface="plane", point=frame.point(point), normal=frame.vector(normal))
    elif face.IsCylinder:
        r = float(face.Radius)
        normal = _vec(surface, "GetNormal", um, vm)
        n2 = _vec(surface, "GetNormal", u0 + (u1 - u0) * 0.25, vm)
        axis = _unit(_cross(normal, n2)) or (0.0, 0.0, 1.0)
        inward = not bool(face.NormalOrientation)            # отверстие: материал снаружи
        center = tuple(point[i] - r * normal[i] for i in range(3))
        out.update(surface="cylinder", radius=round(r, 9), hole=inward, axis_point=frame.point(center),
                   axis_dir=frame.vector(axis))
    else:
        out.update(surface="other", point=frame.point(point), normal=frame.vector(_vec(surface, "GetNormal", um, vm)))
    return out


def _edge(edge, frame: _Frame) -> dict[str, Any]:
    kind = "circle" if edge.IsCircle else "line" if edge.IsStraight else "arc" if edge.IsArc else "other"
    out: dict[str, Any] = {"kind": "edge", "curve": kind, "length_mm": round(float(edge.GetLength(C.ksLUnMM)), 6),
                           "start": frame.point(_vec(edge, "GetPoint", True)),
                           "end": frame.point(_vec(edge, "GetPoint", False))}
    if kind in ("circle", "arc"):
        curve = edge.MathCurve
        out["radius"] = round(float(curve.Radius), 9)
        if kind == "circle":
            out["axis_point"] = frame.point(_vec(curve, "GetCentre"))
            out["axis_dir"] = frame.vector(_vec(curve.Placement, "GetVector", C.o3d_axisOZ))
    return out


def _plane(obj, frame: _Frame, code: int) -> dict[str, Any]:
    surface = obj.Surface
    name = _PLANES[code] if code in _PLANES else str(obj.Name)
    return {"kind": "plane", "surface": "plane", "name": name,
            "point": frame.point(_vec(surface, "GetPoint", 0.0, 0.0)),
            "normal": frame.vector(_vec(surface, "GetNormal", 0.0, 0.0))}


def describe(obj, top=None, *, face_get_normal: bool | None = None) -> dict[str, Any]:
    """Вид, геометрия в координатах документа и владелец. Без флага доступность `IFace.GetNormal` определяется по объекту."""
    code = int(getattr(obj, "ModelObjectType", -1))
    part = getattr(obj, "Part", None)
    in_component = part is not None and top is not None and getattr(part, "Reference", None) != getattr(top, "Reference", None)
    frame = _Frame(part) if in_component else _Frame(None)
    if code == FACE:
        out = _face(obj, frame, face_get_normal)
    elif code == EDGE:
        out = _edge(obj, frame)
    elif code in _PLANES or code in _CONSTRUCTION_PLANES:
        out = _plane(obj, frame, code)
    elif code in _AXES:
        out = {"kind": "axis", "name": _AXES[code]}
    else:
        kind = "feature" if code in _HOLE_FEATURES else "other"
        out = {"kind": kind, "model_object_type": code, "type": int(getattr(obj, "Type", -1))}
    if in_component:
        out["component"] = {"name": str(getattr(part, "Name", "")), "file": str(getattr(part, "FileName", ""))}
    return out


def selected_raw(doc) -> list:
    """Объекты, выделенные в документе (3D: деталь или сборка)."""
    with com_errors("чтение выделения"):
        manager = com_iface.get(doc, "IKompasDocument3D", "SelectionManager")
        raw = manager.SelectedObjects
    if raw is None:
        return []
    if isinstance(raw, (tuple, list)):
        return [o for o in raw if o is not None]
    return [raw]


def read_selection(kompas: Kompas, doc=None) -> list[dict[str, Any]]:
    """Описание выделенного в активном 3D-документе (или в `doc`). Пустой список: ничего не выделено."""
    with com_errors("активный документ"):
        doc = doc if doc is not None else kompas.app7.ActiveDocument
        if doc is None:
            return []
        top = doc.TopPart
    raw = selected_raw(doc)
    face_get_normal = kompas.supports("face_get_normal") if raw else None
    return [describe(obj, top, face_get_normal=face_get_normal) for obj in raw]


def summary(items: list[dict[str, Any]]) -> str:
    """«Выделено: 2 грани, 1 ребро» для строки над запросом."""
    if not items:
        return "Ничего не выделено"
    words = {"face": ("грань", "грани", "граней"), "edge": ("ребро", "ребра", "рёбер"),
             "plane": ("плоскость", "плоскости", "плоскостей"), "axis": ("ось", "оси", "осей"),
             "feature": ("операция", "операции", "операций"),
             "other": ("объект", "объекта", "объектов")}
    counts: dict[str, int] = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    parts = []
    for kind, n in counts.items():
        one, few, many = words.get(kind, words["other"])
        form = one if n % 10 == 1 and n % 100 != 11 else few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many
        parts.append(f"{n} {form}")
    return "Выделено: " + ", ".join(parts)
