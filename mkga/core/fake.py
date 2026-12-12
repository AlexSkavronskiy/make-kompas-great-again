"""Фейковый КОМПАС: для тестов, CI и запуска модов без КОМПАСа (`mkga run-dev --fake-kompas`).

Это настоящий класс `Kompas`, но вместо COM-объектов в нём простые заглушки. Поэтому код ядра и модов
(версия, активный документ, save_as, построение `mkga.core.model3d`, чтение сводки, картинка) выполняется
тот же самый.

Что фейк повторяет:

- документы: `Documents.Add/Open/Item/Count`, `Close(options)`, `save_as`, «документ уже открыт»
  (`Open` API7 возвращает уже открытый документ, API5-картинка повторно скрыто не открывает файл) и
  скрытый документ виден в `Documents.Count`, пока его не закрыли;
- построение детали: эскизы, выдавливание, вырез, вращение, резьба (`FakePart7` и его коллекции) —
  параметры и порядок вызовов записываются как на живом КОМПАСе;
- чтение детали (задача A03): дерево построения (`SubFeatures`, `Sketchs`, `Extrusions` с `Name`, `Plane`,
  `Sketch`, `Direction`, `ExtrusionType`, `Depth`, `OperationResult`), габарит (`IFeature7.ResultBodies` +
  `IBody7.GetGabarit`), переменные (`VariablesCount`, `Variable`), свойства документа;
- картинка (API5): `KompasObject.Document3D` -> `ksDocument3D.Open/RasterFormatParam/SaveAsToRasterFormat/
  close` через заглушки `mkga.core.api5.FakeApi5`, файл пишется настоящего формата (PNG/JPG);
- несколько тел (`fake_bodies_mm`): габарит сводки объединяет все тела, как `inspect3d.read_bounds`;
- сборка (задача A16, `FakeAssembly7`): `Parts.AddFromFile`/`Count`/`Part`, положение компонента (`Placement`,
  `SetOrigin`, `SetVector`, применяется только `UpdatePlacement`), `Fixed`, `MateConstraints.Add` (сопряжения только
  запоминаются, не решаются), масса = сумма масс деталей, габарит = объединение габаритов компонентов. Кроме вставки
  из файла это НЕ проверено на живом КОМПАС: фейк повторяет справку SDK, а не замер.

Чего фейк НЕ делает: он не заменяет проверку на живом КОМПАСе и **не строит настоящую геометрию**. Объём и
габарит считаются по упрощённой модели: контур эскиза это окружности и замкнутые ломаные, выдавливание по
нормали плоскости, вращение профиля по теореме Паппа. Вложенные контуры, дуги, самопересечения, фаски и
точные скругления не учитываются, частичное вращение даёт габарит как у полного. Этого достаточно, чтобы
исполнитель рецепта (A02) и сводка (A03) проверялись без КОМПАСа, но «сошлось на фейке» НЕ значит
«сошлось в КОМПАСе»: объём и габарит проверяются живым тестом.

Массу, объём и габарит можно задать вручную (`fake_mass_g`, `fake_volume_mm3`, `fake_bbox_mm`), а
несколько тел для сводки — списком `fake_bodies_mm`, если тесту нужны конкретные числа, а не расчёт по
записанным операциям.

    k = make_fake_kompas(version=(24, 0, 3, 0), documents=[FakeDocument("Деталь.m3d")])
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import constants as C
from .api5 import FakeApi5
from .kompas import Kompas

#: Допуск сравнения координат при сборке контура из отрезков (мм).
_EPS = 1e-9

#: Префиксы имён элементов дерева построения (как их называет КОМПАС).
_NAME_PREFIXES = {
    "sketch": "Эскиз",
    "extrusion": "Элемент выдавливания",
    "rotated": "Элемент вращения",
    "thread": "Условное изображение резьбы",
    "circle": "Окружность",
    "line": "Отрезок",
    "arc": "Дуга",
    "fillet": "Скругление",
    "chamfer": "Фаска",
}

#: Имена объектов по умолчанию (плоскости и оси): их показывают как `Plane.Name` и `Axis.Name`.
_OBJECT_NAMES = {          # как на живом v25: имена зависят от языка КОМПАСа, сводка их не использует
    C.o3d_planeXOY: "Плоскость XY",
    C.o3d_planeXOZ: "Плоскость ZX",
    C.o3d_planeYOZ: "Плоскость ZY",
    C.o3d_axisOX: "Ось X",
    C.o3d_axisOY: "Ось Y",
    C.o3d_axisOZ: "Ось Z",
}

#: Плоскость эскиза -> (индекс оси 3D, знак) для x эскиза, y эскиза и нормали (прямое направление выдавливания).
#: Замер на живом v25 (01.12.2026): прямоугольник x 1..11, y 2..22, выдавливание на 3 мм даёт на XOY
#: (1, 2, 0)-(11, 22, 3), на XOZ (1, 0, -22)-(11, 3, -2), на YOZ (-3, -22, -11)-(0, -2, -1). То есть на XOZ
#: y эскиза идёт в -Z, а на YOZ x эскиза в -Z, y в -Y и нормаль в -X. Объём от знаков не зависит, габарит зависит.
_PLANE_MAP = {
    C.o3d_planeXOY: ((0, 1), (1, 1), (2, 1)),
    C.o3d_planeXOZ: ((0, 1), (2, -1), (1, 1)),
    C.o3d_planeYOZ: ((2, -1), (1, -1), (0, -1)),
}

#: Ось вращения -> индекс координаты вдоль оси.
_REVOLVE_AXIS_INDEX = {C.o3d_axisOX: 0, C.o3d_axisOY: 1, C.o3d_axisOZ: 2}


# --- пути документов -------------------------------------------------------------------------------
def _key(path: str | Path) -> str:
    """Сравнимый вид пути (Windows не различает регистр; фейк ведёт себя так же)."""
    try:
        return str(Path(str(path)).expanduser().resolve()).casefold()
    except (OSError, ValueError):
        return str(path).casefold()


# --- простая геометрия для объёма и габарита (приближение, см. docstring модуля) --------------------
def _near(a: Sequence[float], b: Sequence[float]) -> bool:
    return abs(float(a[0]) - float(b[0])) <= _EPS and abs(float(a[1]) - float(b[1])) <= _EPS


def _shoelace(points: Sequence[Sequence[float]]) -> float:
    """Знаковая площадь замкнутого контура (против часовой стрелки положительная)."""
    total = 0.0
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % len(points)]
        total += float(x1) * float(y2) - float(x2) * float(y1)
    return total / 2.0


def _polygon_centroid(points: Sequence[Sequence[float]]) -> tuple[float, float, float]:
    """(знаковая площадь, cx, cy) замкнутого контура; у вырожденного контура нули."""
    twice = cx = cy = 0.0
    count = len(points)
    for i, (x1, y1) in enumerate(points):
        x2, y2 = points[(i + 1) % count]
        cross = float(x1) * float(y2) - float(x2) * float(y1)
        twice += cross
        cx += (float(x1) + float(x2)) * cross
        cy += (float(y1) + float(y2)) * cross
    if abs(twice) <= _EPS:
        return 0.0, 0.0, 0.0
    return twice / 2.0, cx / (3.0 * twice), cy / (3.0 * twice)


def _loops(segments: Iterable[Sequence[float]]) -> list[list[tuple[float, float]]]:
    """Собрать замкнутые контуры из отрезков (x1, y1, x2, y2); незамкнутые отрезки отбрасываются."""
    remaining = [(float(a), float(b), float(c), float(d)) for a, b, c, d in segments]
    loops: list[list[tuple[float, float]]] = []
    while remaining:
        x1, y1, x2, y2 = remaining.pop()
        points = [(x1, y1), (x2, y2)]
        while remaining and not (len(points) > 2 and _near(points[-1], points[0])):
            tail = points[-1]
            for index, (a, b, c, d) in enumerate(remaining):
                if _near(tail, (a, b)):
                    points.append((c, d))
                    remaining.pop(index)
                    break
                if _near(tail, (c, d)):
                    points.append((a, b))
                    remaining.pop(index)
                    break
            else:                       # цепочка оборвалась: контур не замкнут
                break
        if len(points) > 2 and _near(points[-1], points[0]):
            points.pop()
            if len(points) >= 3:
                loops.append(points)
    return loops


def _object_code(obj) -> int | None:
    """Номер объекта КОМПАСа из `DefaultObject(...)` (у фейка это пара («default-object», номер))."""
    if isinstance(obj, (tuple, list)) and len(obj) == 2 and isinstance(obj[1], int):
        return obj[1]
    return None


def _side_depth(shape: "FakeShape", normal_side: bool) -> float:
    """Глубина стороны выдавливания из записанных `SetSideParameters` (как её прочитает КОМПАС)."""
    for side, _end, depth in shape.sides:
        if side == bool(normal_side):
            return float(depth)
    return 0.0


def _extrusion_offsets(shape: "FakeShape") -> tuple[float, float]:
    """Смещения вдоль нормали эскиза (от плоскости эскиза): (от, до) в мм."""
    normal, reverse = _side_depth(shape, True), _side_depth(shape, False)
    direction = int(getattr(shape, "Direction", C.dtNormal) or C.dtNormal)
    if direction == C.dtBoth:
        return -reverse, normal
    if direction == C.dtReverse:
        return -normal, 0.0
    if direction == C.dtMiddlePlane:
        return -normal / 2.0, normal / 2.0
    return 0.0, normal


def _is_through(shape: "FakeShape") -> bool:
    """Есть ли у операции сторона «через всё» (`ksEndTypeThroughAll`)."""
    return any(end == C.etThroughAll for _side, end, _depth in shape.sides)


def _axis_range(bbox: Sequence[float] | None, axis: int) -> tuple[float, float] | None:
    if bbox is None:
        return None
    return float(bbox[axis]), float(bbox[axis + 3])


def _axis_span(bbox: Sequence[float] | None, axis: int) -> float:
    rng = _axis_range(bbox, axis)
    return 0.0 if rng is None else max(0.0, rng[1] - rng[0])


def _overlap(lo: float, hi: float, rng: tuple[float, float] | None) -> float:
    """Длина пересечения [lo, hi] с габаритом тела (глубже тела вырез не режет)."""
    if rng is None:
        return 0.0
    start, end = max(min(lo, hi), rng[0]), min(max(lo, hi), rng[1])
    return max(0.0, end - start)


def _union(bbox: Sequence[float] | None, other: Sequence[float] | None) -> tuple[float, ...] | None:
    if other is None:
        return None if bbox is None else tuple(float(v) for v in bbox)
    if bbox is None:
        return tuple(float(v) for v in other)
    return (min(bbox[0], other[0]), min(bbox[1], other[1]), min(bbox[2], other[2]),
            max(bbox[3], other[3]), max(bbox[4], other[4]), max(bbox[5], other[5]))


# --- документы ---------------------------------------------------------------------------------------
class _FakeSpecObject:
    def __init__(self, doc: "FakeDocument", section: int):
        self.doc, self.Section = doc, section
        self.geometry = None

    def IncludeGeometry(self, geometry, fill_text: bool = True) -> bool:
        self.geometry = geometry
        return True

    def Update(self) -> bool:
        return True


class _FakeBaseObjects:
    def __init__(self, doc: "FakeDocument"):
        self.doc = doc

    def Add(self, section: int, attribute: float) -> _FakeSpecObject:
        self.doc.spec_sections.append(section)
        return _FakeSpecObject(self.doc, section)


class _FakeSpecDescription:
    def __init__(self, doc: "FakeDocument"):
        self.BaseObjects = _FakeBaseObjects(doc)


class _FakeSpecDescriptions:
    def __init__(self, doc: "FakeDocument"):
        self.doc = doc

    def Add(self, layout: str, style_id: int, name: str) -> _FakeSpecDescription:
        return _FakeSpecDescription(self.doc)


class FakeDocument:
    """Документ-заглушка. SaveAs/Save записывают маленький файл, чтобы откат можно было проверить.

    Сохранённая деталь запоминается в приложении (`FakeApp7.saved`): если потом открыть этот файл, у
    документа будет ТА ЖЕ деталь с построением. Так на фейке можно проверить сводку (`summarize`) и
    «габарит/объём сохранённого файла» без КОМПАСа. Геометрия при этом остаётся приблизительной.
    """

    CONTENT = b"FAKE-KOMPAS-DOCUMENT"

    def __init__(self, name: str = "Документ1.m3d", path: str | Path | None = None):
        self.Name = name
        self.DocumentType = 4  # ksDocumentPart
        self._top: FakePart7 | None = None
        self.Path = str(path) if path else ""
        self.saved_to: list[str] = []
        self.save_result = True  # False: имитировать отказ КОМПАСа
        self.closed_with: int | None = None
        self._owner: list | None = None  # список документов приложения (для Close)
        self._app: FakeApp7 | None = None
        self._hidden = False             # открыт скрыто через API5 (только для картинки)
        self.properties: dict[int, object] = {}     # свойства по номеру (5 наименование, 14 тип объекта)
        self.spec_sections: list[int] = []          # разделы созданных объектов спецификации
        self.selection_manager = FakeSelectionManager()   # выделение (A27): Select/SelectedObjects
        self.properties_xml = '<?xml version="1.0"?>\n<infObject>\n\t<property id="author" value="fake" type="string" />\n</infObject>\n'
        self.SpecificationDescriptions = _FakeSpecDescriptions(self)

    @property
    def FileName(self) -> str:
        """Путь документа (в разных версиях КОМПАСа он называется FileName, Path или PathName)."""
        return self.Path

    @property
    def TopPart(self) -> "FakePart7":
        if self._top is None:
            self._top = FakeAssembly7(self) if self.DocumentType == C.ksDocumentAssembly else FakePart7()
        return self._top

    def SaveAs(self, file_name: str) -> bool:
        if not self.save_result:
            return False
        target = Path(file_name)
        target.write_bytes(self.CONTENT)
        self.saved_to.append(file_name)
        self.Path = str(target.resolve())
        if self._app is not None and self._top is not None:
            self._app.saved[_key(target)] = self._top
        return True

    def Save(self) -> bool:
        return self.SaveAs(self.Path) if self.Path else False

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IPropertyKeeper", "SetPropertyValue"):
            prop, value = args[0], args[1]
            self.properties[int(prop.Id)] = value
            return True
        if (iface, member) == ("IPropertyKeeper", "GetPropertyValue"):
            prop = args[0]
            return self.properties.get(int(prop.Id))
        if (iface, member) == ("IPropertyKeeper", "Properties"):
            if kind == "get":
                return self.properties_xml
            self.properties_xml = args[0]
            return None
        if (iface, member) == ("IKompasDocument3D", "SelectionManager"):
            return self.selection_manager
        raise NotImplementedError(f"фейк: {iface}.{member}")

    def Close(self, close_options: int) -> bool:
        self.closed_with = close_options   # 0 = не сохранять, 1 = сохранить (DocumentCloseOptions)
        if self._owner is not None and self in self._owner:
            self._owner.remove(self)
        return True

    def select_objects(self, *objects) -> None:
        """Поместить объекты в выделение документа (A27): для тестов чтения выделения без КОМПАСа."""
        self.selection_manager.UnselectAll()
        for obj in objects:
            self.selection_manager.Select(obj)


class FakeDocuments:
    """Коллекция Documents: Count, Item, Add, Open (как на реальном КОМПАСе v24)."""

    def __init__(self, docs: list[FakeDocument], app: "FakeApp7 | None" = None):
        self._docs, self.app = docs, app

    @property
    def Count(self) -> int:
        return len(self._docs)

    def Item(self, index: int) -> FakeDocument:
        return self._docs[index]

    def Add(self, doc_type: int, visible: bool = True) -> FakeDocument:
        doc = FakeDocument("")           # новый документ без имени, как в настоящем КОМПАСе
        doc.DocumentType = doc_type
        return self._register(doc, visible)

    def Open(self, path: str, visible: bool = True, read_only: bool = False) -> FakeDocument:
        # Как API7 настоящего КОМПАСа: уже открытый файл не открывается вторым документом, а
        # возвращается существующий объект (inspect3d по этой идентичности отказывает и не закрывает чужое).
        target = _key(path)
        for opened in self._docs:
            if opened.Path and _key(opened.Path) == target:
                return opened
        doc = FakeDocument(Path(path).name, path)
        doc.visible = visible
        doc.read_only = read_only
        if self.app is not None:
            # сохранённая на фейке деталь открывается с тем же построением (сводка A03 проверяется без КОМПАСа)
            saved = self.app.saved.get(target)
            if saved is not None:
                doc._top = saved
        if isinstance(doc._top, FakeAssembly7) or Path(path).suffix.lower() == ".a3d":
            doc.DocumentType = C.ksDocumentAssembly
        return self._register(doc, visible)

    def _register(self, doc: FakeDocument, visible: bool = True) -> FakeDocument:
        doc._owner = self._docs
        doc._app = self.app
        doc.visible = visible
        self._docs.append(doc)
        return doc


# --- объекты детали ----------------------------------------------------------------------------------
class FakeShape:
    """Объект эскиза или операции 3D: любые свойства записываются как атрибуты, вызовы запоминаются."""

    def __init__(self, kind: str, args: tuple = (), update_result: bool = True):
        self.kind, self.args, self.update_result = kind, args, update_result
        self.Name: str | None = None
        self.calls: list = []
        self.indexed: dict[str, Any] = {}    # свойства, записанные через _put_indexed (Angle, RotatedType)
        self.sides: list[tuple[bool, int, float]] = []   # стороны выдавливания из SetSideParameters
        self.Sketch = None                   # эскиз выдавливания (как в КОМПАСе)
        self.Profile = None                  # профиль вращения (как в КОМПАСе)
        self.Axis = None                     # ось вращения (объект DefaultObject)
        self.Direction: int | None = None
        self.OperationResult = 1             # 1 тело, 2 вырез (как ksOperationResult)

    def Update(self) -> bool:
        self.calls.append("Update")
        return self.update_result

    def SetSideParameters(self, *args) -> bool:
        self.calls.append(("SetSideParameters", args))
        if args:
            normal_side, end_type, depth = args[0], args[1], args[2]
            self.sides.append((bool(normal_side), int(end_type), float(depth)))
        return True

    def ExtrusionType(self, normal_side: bool = True) -> int:
        """Тип окончания стороны (`ksEndTypeBlind` / `ksEndTypeThroughAll`); как свойство с параметром."""
        for side, end_type, _depth in self.sides:
            if side == bool(normal_side):
                return end_type
        return C.etBlind

    def Depth(self, normal_side: bool = True) -> float:
        """Глубина стороны выдавливания; как свойство с параметром `Normal`."""
        return _side_depth(self, normal_side)

    def _put_indexed_(self, name: str, *args) -> None:  # запись индексируемых свойств (см. model3d._put_indexed)
        self.calls.append(("put", name, args))
        self.indexed[name] = args[-1] if args else None
        setattr(self, name, self.indexed[name])       # на живом КОМПАСе это свойство, здесь обычный атрибут


class FakeAdd:
    """Коллекция с методом Add (Circles, LineSegments, Extrusions и т. п.).

    `items` — что отдаёт Count/Item, `record` — куда писать для `FakePart7.features` (как раньше `created`),
    `tree=True` добавляет объект в дерево построения (`SubFeatures`), `sketch` — эскиз, в котором фигура.
    """

    def __init__(self, kind: str, owner: "FakePart7", items: list | None = None, record: list | None = None,
                 tree: bool = False, sketch: "FakeSketch | None" = None):
        self.kind, self.owner = kind, owner
        self.items = [] if items is None else items
        self.record, self.tree, self.sketch = record, tree, sketch

    @property
    def Count(self) -> int:
        return len(self.items)

    def Item(self, index: int):
        return self.items[index]

    def Add(self, *args):
        shape = self._new(*args)
        shape.Name = self.owner.new_name(self.kind)
        self.items.append(shape)
        if self.record is not None:
            self.record.append(shape)
        if self.tree:
            self.owner.model_items.append(shape)
        if self.sketch is not None:
            self.sketch.shapes.append(shape)
        return shape

    def _new(self, *args) -> FakeShape:
        shape = FakeShape(self.kind, args, self.owner.update_result)
        if self.kind in ("extrusion", "rotated") and args and args[0] in (C.o3d_cutExtrusion, C.o3d_cutRotated):
            shape.OperationResult = 2
        return shape


class FakeView:
    def __init__(self, owner: "FakePart7", sketch: "FakeSketch | None" = None):
        self.Circles = FakeAdd("circle", owner, record=owner.created, sketch=sketch)
        self.LineSegments = FakeAdd("line", owner, record=owner.created, sketch=sketch)
        self.Arcs = FakeAdd("arc", owner, record=owner.created, sketch=sketch)


class FakeSketch(FakeShape):
    """Эскиз: фигуры контура и, для фейка, приблизительная площадь, габарит и момент вращения."""

    def __init__(self, owner: "FakePart7", name: str = "Эскиз"):
        super().__init__("sketch", (), owner.update_result)
        self.Name = name
        self.Plane = None
        self.shapes: list[FakeShape] = []
        self.view = FakeView(owner, self)
        self.began, self.ended = False, False

    def BeginEdit(self):
        self.began = True
        views = type("Views", (), {"ActiveView": self.view})()
        return type("Fragment", (), {"ViewsAndLayersManager": type("M", (), {"Views": views})()})()

    def EndEdit(self) -> bool:
        self.ended = True
        return True

    # --- приблизительная геометрия контура (см. docstring модуля) ----------------------------------
    def circles(self) -> list[tuple[float, float, float]]:
        """Окружности контура: (xc, yc, радиус)."""
        return [(float(s.Xc), float(s.Yc), float(s.Radius)) for s in self.shapes
                if s.kind == "circle" and hasattr(s, "Radius")]

    def segments(self) -> list[tuple[float, float, float, float]]:
        """Отрезки контура: (x1, y1, x2, y2)."""
        return [(float(s.X1), float(s.Y1), float(s.X2), float(s.Y2)) for s in self.shapes
                if s.kind == "line" and hasattr(s, "X1")]

    def loops(self) -> list[list[tuple[float, float]]]:
        """Замкнутые контуры из отрезков."""
        return _loops(self.segments())

    @property
    def area_mm2(self) -> float:
        """Площадь контура: окружности плюс знаковая площадь замкнутых ломаных (дуги не учитываются)."""
        area = sum(math.pi * radius ** 2 for _x, _y, radius in self.circles())
        area += sum(_shoelace(loop) for loop in self.loops())
        return area

    def bbox_2d(self) -> tuple[float, float, float, float] | None:
        """Габарит контура в координатах эскиза (x1, y1, x2, y2) или None для пустого эскиза."""
        xs: list[float] = []
        ys: list[float] = []
        for shape in self.shapes:
            if shape.kind == "circle" or shape.kind == "arc":
                if all(hasattr(shape, attr) for attr in ("Xc", "Yc", "Radius")):
                    xs += [float(shape.Xc) - float(shape.Radius), float(shape.Xc) + float(shape.Radius)]
                    ys += [float(shape.Yc) - float(shape.Radius), float(shape.Yc) + float(shape.Radius)]
            elif shape.kind == "line" and hasattr(shape, "X1"):
                xs += [float(shape.X1), float(shape.X2)]
                ys += [float(shape.Y1), float(shape.Y2)]
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)

    def revolution_moment(self, axis_code: int | None) -> float:
        """∫ r dA по профилю (мм3 на радиан): r это расстояние точки профиля от оси вращения."""
        axis = _REVOLVE_AXIS_INDEX.get(axis_code)
        if axis is None:
            return 0.0
        plane = _PLANE_MAP.get(_object_code(self.Plane))
        if plane is not None and axis in (plane[0][0], plane[1][0]):
            radial_is_u = plane[0][0] != axis  # ось вдоль y эскиза: радиус по x эскиза, и наоборот
        else:                                  # ось не в плоскости эскиза: прежнее приближение
            radial_is_u = axis != 0            # OY и OZ: радиус по координате u эскиза, OX: по v
        moment = 0.0
        for loop in self.loops():
            area, cx, cy = _polygon_centroid(loop)
            moment += area * (cx if radial_is_u else cy)
        for cx, cy, radius in self.circles():
            moment += math.pi * radius ** 2 * (cx if radial_is_u else cy)
        return moment


class _SketchCollection(FakeAdd):
    def __init__(self, owner: "FakePart7"):
        super().__init__("sketch", owner, items=owner.sketches, record=owner.created, tree=True)

    def _new(self, *args) -> FakeSketch:
        return FakeSketch(self.owner)          # имя выдаёт FakeAdd.Add, нумерация не должна идти два раза


class FakeEdge:
    def __init__(self, point: tuple[float, float, float]):
        self.point = point

    def _call_with_outs_(self, name: str, start: bool, *outs):
        for out, value in zip(outs, self.point):
            out.value = value
        return True


class FakeModelEdge:
    """Ребро тела для `Part.edges()` (A25): отрезок или окружность по `mkga.core.edges.Edge`."""

    IsSketchEdge = False

    def __init__(self, edge):
        self.edge = edge
        self.IsCircle, self.IsStraight, self.IsArc = edge.kind == "circle", edge.kind == "line", edge.kind == "arc"
        self.Curve3DType = {"line": 2, "circle": 3}.get(edge.kind, 5)
        self.MathCurve = type("MathCurve", (), {"Radius": edge.radius})()

    def GetLength(self, *args) -> float:
        return self.edge.length

    def _call_with_outs_(self, name: str, start: bool, *outs):
        for out, value in zip(outs, self.edge.start if start else self.edge.end):
            out.value = value
        return True


class FakeEdgeFeature(FakeShape):
    """Скругление или фаска на фейке: объём уменьшается по формулам `mkga.core.edges` (как на живом v25)."""

    def __init__(self, kind: str, owner: "FakePart7"):
        super().__init__(kind, (), owner.update_result)
        self.BaseObjects = None
        self.Radius1, self.Distance1, self.Distance2 = 1.0, 5.0, 5.0

    @property
    def Valid(self) -> bool:
        base = self.BaseObjects
        return bool(self.update_result and base is not None and (not isinstance(base, (list, tuple)) or base))

    def removed_mm3(self) -> float:
        from . import edges as E
        base = self.BaseObjects
        items = list(base) if isinstance(base, (list, tuple)) else [base]
        total = 0.0
        for item in items:
            edge = item.edge
            if self.kind == "fillet":
                r = float(self.Radius1)
                total += E.fillet_circle_removed(edge.radius, r) if edge.kind == "circle" else E.fillet_line_removed(r, edge.length)
            else:
                d1, d2 = float(self.Distance1), float(self.Distance2)
                total += (E.chamfer_circle_removed(edge.radius, d1) if edge.kind == "circle"
                          else E.chamfer_line_removed(d1, edge.length, d2))
        if self.kind == "chamfer" and abs(float(self.Distance1) - float(self.Distance2)) < 1e-12:
            # углы, где сходятся два ребра одной фаски, сняты один раз: + d³/3 на угол (как на живом v25)
            ends = [p for item in items if item.edge.kind == "line" for p in (item.edge.start, item.edge.end)]
            corners = sum(1 for i, p in enumerate(ends) for q in ends[i + 1:] if p == q)
            total -= corners * float(self.Distance1) ** 3 / 3.0
        return total


class _EdgeFeatureCollection(FakeAdd):
    def _new(self, *args) -> FakeEdgeFeature:
        return FakeEdgeFeature(self.kind, self.owner)


class FakeFace:
    """Грань-заглушка: цилиндр заданного радиуса с двумя торцевыми кромками."""

    def __init__(self, radius: float, edge_points: list | None = None):
        self.Radius, self.IsCylinder, self.IsPlanar = radius, True, False
        points = edge_points or [(radius, 0.0, 0.0), (radius, -1000.0, 0.0)]
        self.LimitingEdges = tuple(FakeEdge(p) for p in points)


# --- выделение (задача A27): фейковые выделяемые объекты и менеджер ----------------------------------
class FakeMathSurface:
    """Поверхность грани, как её читает `mkga.core.selection._face`: пределы параметров, точка и нормаль.

    Как на живом v25: нормаль поверхности цилиндра всегда радиально наружу (и у отверстия).
    """

    def __init__(self, u_range=(0.0, 1.0), v_range=(0.0, 1.0), face=None):
        self.ParamUMin, self.ParamUMax = float(u_range[0]), float(u_range[1])
        self.ParamVMin, self.ParamVMax = float(v_range[0]), float(v_range[1])
        self._face = face

    def _call_with_outs_(self, name: str, *args):
        if name not in ("GetPoint", "GetNormal") or self._face is None:
            raise NotImplementedError(f"фейк: поверхность.{name}")
        u, v = float(args[0]), float(args[1])
        face = self._face
        if name == "GetPoint":
            values = face._point_at(u, v)
        elif face.IsCylinder:
            values = (math.cos(u), math.sin(u), 0.0)
        else:
            values = face._normal
        for out, value in zip(args[2:], values):
            out.value = value
        return True


class FakeSelectedFace:
    """Выделяемая грань для `mkga.core.selection.read_selection`: плоская или цилиндрическая (отверстие).

    `point` это точка на плоскости (или ось цилиндра для `center`), `normal` нормаль плоскости; у цилиндра
    ось вдоль Z, центр `point`, радиус `radius`, `hole=True` даёт нормаль к оси (`NormalOrientation=False`).
    """

    ModelObjectType = C.o3d_face

    def __init__(self, surface: str, *, point=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0),
                 area: float = 1.0, radius: float | None = None, hole: bool = False, part=None):
        self.surface = surface
        self.IsPlanar = surface == "plane"
        self.IsCylinder = surface == "cylinder"
        self.Radius = float(radius or 0.0)
        self.NormalOrientation = not hole
        self._point = tuple(float(v) for v in point)
        self._normal = tuple(float(v) for v in normal)
        self._area = float(area)
        self.Part = part
        self.MathSurface = FakeMathSurface((0.0, 2.0 * math.pi) if self.IsCylinder else (0.0, 1.0),
                                           (0.0, 1.0), face=self)

    def GetArea(self, units=1) -> float:
        return self._area

    def _point_at(self, u: float, v: float) -> tuple[float, float, float]:
        if self.IsCylinder:
            return (self._point[0] + self.Radius * math.cos(u),
                    self._point[1] + self.Radius * math.sin(u), self._point[2])
        return self._point

    def _normal_at(self, u: float, v: float) -> tuple[float, float, float]:
        if self.IsCylinder:
            sign = 1.0 if self.NormalOrientation else -1.0   # отверстие: нормаль к оси
            return (sign * math.cos(u), sign * math.sin(u), 0.0)
        return self._normal

    def _call_with_outs_(self, name: str, *args):
        if name not in ("GetPoint", "GetNormal"):
            raise NotImplementedError(f"фейк: грань.{name}")
        u, v = float(args[0]), float(args[1])
        values = self._point_at(u, v) if name == "GetPoint" else self._normal_at(u, v)
        for out, value in zip(args[2:], values):
            out.value = value
        return True


class _FakeSelectedCurve:
    def __init__(self, radius, center):
        self.Radius = radius
        self.Placement = FakePlacement3D(center)

    def _call_with_outs_(self, name: str, *outs):
        if name != "GetCentre":
            raise NotImplementedError(name)
        for out, value in zip(outs, self.Placement.origin):
            out.value = value
        return True


class FakeSelectedEdge:
    """Выделяемое ребро для `mkga.core.selection.read_selection`: отрезок или окружность/дуга."""

    ModelObjectType = C.o3d_edge

    def __init__(self, curve: str = "line", *, start=(0.0, 0.0, 0.0), end=(0.0, 0.0, 0.0),
                 length: float = 0.0, radius: float | None = None, center=(0.0, 0.0, 0.0), part=None):
        self.IsCircle = curve == "circle"
        self.IsStraight = curve == "line"
        self.IsArc = curve == "arc"
        self._start = tuple(float(v) for v in start)
        self._end = tuple(float(v) for v in end)
        self._length = float(length)
        self.Part = part
        self.MathCurve = _FakeSelectedCurve(radius, center)

    def GetLength(self, units=1) -> float:
        return self._length

    def _call_with_outs_(self, name: str, start: bool, *outs):
        for out, value in zip(outs, self._start if start else self._end):
            out.value = value
        return True


class FakeSelectedPlane:
    """Выделяемая конструктивная плоскость с геометрией в системе координат владельца."""

    def __init__(self, code=C.o3d_planeOffset, *, point=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0), part=None):
        self.ModelObjectType = code
        self.Name = "Опорная плоскость"
        self.Part = part
        self.Surface = FakeSelectedFace("plane", point=point, normal=normal).MathSurface


class FakeSelectionManager:
    """ISelectionManager документа-заглушки: Select/Unselect/UnselectAll/IsSelected/SelectedObjects."""

    def __init__(self):
        self._selected: list = []

    def Select(self, objects) -> bool:
        items = list(objects) if isinstance(objects, (list, tuple)) else [objects]
        for obj in items:
            if obj is not None and obj not in self._selected:
                self._selected.append(obj)
        return True

    def Unselect(self, obj) -> bool:
        if obj in self._selected:
            self._selected.remove(obj)
        return True

    def UnselectAll(self) -> bool:
        self._selected.clear()
        return True

    def IsSelected(self, obj) -> bool:
        return obj in self._selected

    @property
    def SelectedObjects(self):
        """Как на живом v25: один объект, кортеж при нескольких или None, когда ничего не выделено."""
        if not self._selected:
            return None
        if len(self._selected) == 1:
            return self._selected[0]
        return tuple(self._selected)


class FakeThread(FakeShape):
    def __init__(self, owner: "FakePart7"):
        super().__init__("thread", (), owner.update_result)
        self.limits = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def _call_with_outs_(self, name: str, *outs):
        for out, value in zip(outs, self.limits):
            out.value = value
        return True


class _ThreadCollection(FakeAdd):
    def __init__(self, owner: "FakePart7"):
        super().__init__("thread", owner, items=owner.threads, record=owner.created, tree=True)

    def _new(self, *args) -> FakeThread:
        return FakeThread(self.owner)


class FakeBody:
    """Тело детали: отдаёт габарит в выходные параметры `IBody7.GetGabarit` (x1, y1, z1, x2, y2, z2)."""

    def __init__(self, bbox: Sequence[float]):
        self.bbox = tuple(float(v) for v in bbox)

    def _call_with_outs_(self, name: str, *outs):
        if name != "GetGabarit":
            raise NotImplementedError(f"фейк: тело.{name}")
        for out, value in zip(outs, self.bbox):
            out.value = value
        return True


class _FakeBodies:
    """Коллекция тел детали (`ResultBodies.Count/Item`) для многотельной детали на фейке."""

    def __init__(self, boxes: Iterable[Sequence[float]]):
        self._bodies = [FakeBody(box) for box in boxes]

    @property
    def Count(self) -> int:
        return len(self._bodies)

    def Item(self, index: int) -> FakeBody:
        return self._bodies[index]


class FakeVariable:
    """Переменная детали (имя, значение, комментарий): так её читает `IFeature7.Variable`."""

    def __init__(self, name: str, value: float, note: str = ""):
        self.Name, self.Value, self.Note = name, float(value), note


class FakeDefaultObject(tuple):
    """`DefaultObject(номер)` как на живом КОМПАСе: пара («объект по умолчанию», номер) плюс имя.

    Сравнивается с обычным кортежем (старые тесты), а чтение дерева получает `.Name` (плоскость, ось) и
    `.Reference` (у живого КОМПАСа он одинаков у объекта по умолчанию и у плоскости эскиза).
    """

    def __new__(cls, object_type: int):
        obj = super().__new__(cls, ("default-object", int(object_type)))
        obj._name = _OBJECT_NAMES.get(int(object_type), f"Объект {object_type}")
        return obj

    @property
    def Name(self) -> str:
        return self._name

    @property
    def Reference(self) -> int:
        return 0x40000000 + self[1]


class FakeOrigin:
    """«Начало координат»: на живом v25 первый элемент `SubFeatures`, тип объекта o3d_pointCS (4)."""

    Name = "Начало координат"
    ModelObjectType = 4


class FakePart7:
    """IPart7 без настоящей геометрии: запоминает построение и считает УПРОЩЁННЫЙ объём и габарит.

    Объём и габарит нужны тестам ядра, рецепта (A02) и сводки (A03) и НЕ заменяют живой КОМПАС.
    Значения можно переопределить: `fake_mass_g` (граммы), `fake_volume_mm3`, `fake_bbox_mm` (6 чисел, мм).
    """

    def __init__(self) -> None:
        self.created: list[FakeShape] = []           # всё, что создано (для features)
        self.sketches: list[FakeSketch] = []
        self.extrusions: list[FakeShape] = []
        self.rotateds: list[FakeShape] = []
        self.threads: list[FakeThread] = []
        self.model_items: list[FakeShape] = []       # дерево построения по порядку (SubFeatures)
        self._names: dict[str, int] = {}
        self.update_result = True      # False: имитировать отказ КОМПАСа построить операцию
        self.Name, self.Marking = "", ""
        self.Material, self.Density = "Сталь 10 ГОСТ 1050-2013", 7.856
        self.fake_mass_g: float | None = None        # None: масса по упрощённому объёму и плотности
        self.fake_volume_mm3: float | None = None    # None: объём по записанным операциям
        self.fake_bbox_mm: tuple[float, ...] | None = None   # None: габарит по записанным операциям
        self.fake_bodies_mm: list[tuple[float, ...]] | None = None  # несколько тел для сводки (габарит = объединение)
        self.variables: list[FakeVariable] = []
        self.fake_color = 9474192            # цвет по умолчанию как у новой детали на v24
        self.advanced_color: tuple | None = None
        self.material_accepted = True
        self.fake_cylinder_radii: list[float] | None = None   # радиусы цилиндрических граней; None: вывести из эскизов
        self.fake_cylinder_edges: dict[float, list] = {}   # точки торцевых кромок по радиусу (по умолчанию y = 0 и y = -1000)
        self.Sketchs = _SketchCollection(self)
        self.Extrusions = FakeAdd("extrusion", self, items=self.extrusions, record=self.created, tree=True)
        self.Rotateds = FakeAdd("rotated", self, items=self.rotateds, record=self.created, tree=True)
        self.Threads = _ThreadCollection(self)
        self.fake_edges: list | None = None   # рёбра тела (mkga.core.edges.Edge); None: 12 рёбер габарита
        self.Fillets = _EdgeFeatureCollection("fillet", self, record=self.created, tree=True)
        self.Chamfers = _EdgeFeatureCollection("chamfer", self, record=self.created, tree=True)

    # --- имена и дерево построения ------------------------------------------------------------------
    def new_name(self, kind: str) -> str:
        """Имя нового элемента как в КОМПАСе: «Эскиз:1», «Элемент выдавливания:2» (нумерация по типу)."""
        prefix = _NAME_PREFIXES.get(kind, "Элемент")
        self._names[kind] = self._names.get(kind, 0) + 1
        return f"{prefix}:{self._names[kind]}"

    def SubFeatures(self, *args) -> tuple[FakeShape, ...]:
        """Элементы дерева построения по порядку (`IPart7.SubFeatures(0, False, False)`)."""
        return (FakeOrigin(), *self.model_items)

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        """Замена QueryInterface-вызовов (mkga.core.com_iface) для фейка."""
        if (iface, member) == ("IFeature7", "ModelObjects") and args and args[-1] == C.o3d_edge:
            return tuple(FakeModelEdge(e) for e in self._edges())
        if (iface, member) == ("IFeature7", "ModelObjects"):
            if self.fake_cylinder_radii is not None:
                return tuple(FakeFace(r, self.fake_cylinder_edges.get(r)) for r in self.fake_cylinder_radii)
            return tuple(self._auto_faces())
        if (iface, member) == ("IFeature7", "ResultBodies"):
            if self.fake_bodies_mm is not None:
                return _FakeBodies(self.fake_bodies_mm)
            bbox = self.bbox_mm
            return None if bbox is None else FakeBody(bbox)
        if (iface, member) == ("IFeature7", "VariablesCount"):
            return len(self.variables)
        if (iface, member) == ("IFeature7", "Variable"):
            index = int(args[-1]) if args else 0
            return self.variables[index]
        if (iface, member) == ("IFeature7", "SubFeatures"):
            return self.SubFeatures(*args)
        if iface == "IColorParam7":
            if (kind, member) == ("call", "SetAdvancedColor"):
                self.advanced_color = tuple(args)
                self.fake_color = int(args[0])
                return True
            if (kind, member) == ("get", "Color"):
                return self.fake_color
        raise NotImplementedError(f"фейк: {iface}.{member}")

    def _edges(self) -> list:
        from .edges import box_edges
        if self.fake_edges is not None:
            return list(self.fake_edges)
        bbox = self._material()[1]
        return [] if bbox is None else box_edges(*bbox)

    def _auto_faces(self) -> list[FakeFace]:
        """Цилиндры, которые получились бы из эскизов: вертикальные отрезки профиля (при вращении) и окружности."""
        faces: dict[float, list] = {}
        for shape in self.created:
            if shape.kind == "line" and hasattr(shape, "X1") and shape.X1 == shape.X2 and shape.X1 > 0:
                faces.setdefault(float(shape.X1), []).extend([(shape.X1, shape.Y1, 0.0), (shape.X2, shape.Y2, 0.0)])
            elif shape.kind == "circle" and hasattr(shape, "Radius"):
                faces.setdefault(float(shape.Radius), [])
        return [FakeFace(r, pts or None) for r, pts in faces.items()]

    # --- переменные (как IFeature7.AddVariable / VariablesCount / Variable) -------------------------
    def AddVariable(self, name: str, value: float, note: str = "") -> FakeVariable:
        variable = FakeVariable(name, value, note)
        self.variables.append(variable)
        return variable

    # --- измерения: УПРОЩЁННАЯ геометрия (см. docstring модуля) -------------------------------------
    def _material(self) -> tuple[float, tuple[float, ...] | None]:
        """Объём (мм3) и габарит (x1, y1, z1, x2, y2, z2) по записанным операциям; приближение."""
        volume = 0.0
        bbox: tuple[float, ...] | None = None
        for item in self.model_items:
            if item.kind == "extrusion":
                sketch = item.Sketch
                if not isinstance(sketch, FakeSketch) or sketch.bbox_2d() is None:
                    continue
                axes = _PLANE_MAP.get(_object_code(sketch.Plane))
                if axes is None:
                    continue
                normal_axis, sign = axes[2]
                area = sketch.area_mm2
                low, high = sorted(sign * v for v in _extrusion_offsets(item))
                if item.OperationResult == 2:            # вырез: уменьшает объём, габарит не меняет
                    if _is_through(item):
                        span = _axis_span(bbox, normal_axis)
                    else:
                        span = _overlap(low, high, _axis_range(bbox, normal_axis))
                    volume -= area * span
                else:
                    volume += area * (high - low)
                    bbox = _union(bbox, self._extrusion_bbox(sketch, axes, low, high))
            elif item.kind == "rotated":
                profile = item.Profile
                if not isinstance(profile, FakeSketch) or profile.bbox_2d() is None:
                    continue
                axis_code = _object_code(item.Axis)
                angle = float(item.indexed.get("Angle", getattr(item, "Angle", 360.0)) or 360.0)
                part_volume = abs(profile.revolution_moment(axis_code) * math.radians(angle))
                if item.OperationResult == 2:
                    volume -= part_volume
                else:
                    volume += part_volume
                    bbox = _union(bbox, self._revolve_bbox(profile, axis_code,
                                                           _PLANE_MAP.get(_object_code(profile.Plane))))
            elif item.kind in ("fillet", "chamfer") and item.Valid:
                volume -= item.removed_mm3()
            # резьба объём не меняет: как и на живом КОМПАСе
        return max(0.0, volume), bbox

    @staticmethod
    def _extrusion_bbox(sketch: FakeSketch, axes: Sequence[int], low: float, high: float) -> tuple[float, ...] | None:
        box = sketch.bbox_2d()
        if box is None:
            return None
        (first, s1), (second, s2), (normal, _sign) = axes      # low/high уже со знаком нормали
        result = [0.0] * 6
        result[first], result[first + 3] = sorted((s1 * box[0], s1 * box[2]))
        result[second], result[second + 3] = sorted((s2 * box[1], s2 * box[3]))
        result[normal], result[normal + 3] = min(low, high), max(low, high)
        return tuple(result)

    @staticmethod
    def _revolve_bbox(sketch: FakeSketch, axis_code: int | None,
                      plane: Sequence | None = None) -> tuple[float, ...] | None:
        """Габарит тела вращения: как у полного оборота (частичное вращение на фейке не уточняется)."""
        axis = _REVOLVE_AXIS_INDEX.get(axis_code)
        box = sketch.bbox_2d()
        if axis is None or box is None:
            return None
        if plane is not None and axis in (plane[0][0], plane[1][0]):
            # Углы профиля в 3D (профиль лежит в плоскости эскиза): вдоль оси их диапазон, поперёк радиус.
            (a1, s1), (a2, s2) = plane[0], plane[1]
            corners = []
            for u in (box[0], box[2]):
                for v in (box[1], box[3]):
                    point = [0.0, 0.0, 0.0]
                    point[a1] += s1 * u
                    point[a2] += s2 * v
                    corners.append(point)
            radius = max(abs(c[i]) for c in corners for i in range(3) if i != axis)
            result = [0.0] * 6
            result[axis], result[axis + 3] = min(c[axis] for c in corners), max(c[axis] for c in corners)
            for other in range(3):
                if other != axis:
                    result[other], result[other + 3] = -radius, radius
            return tuple(result)
        u1, v1, u2, v2 = box
        if axis == 1:                    # OY: радиус по u, длина по v
            radius, axial = max(abs(u1), abs(u2)), (v1, v2)
        elif axis == 0:                  # OX: радиус по v, длина по u
            radius, axial = max(abs(v1), abs(v2)), (u1, u2)
        else:                            # OZ: радиус по u, длина по v
            radius, axial = max(abs(u1), abs(u2)), (v1, v2)
        result = [0.0] * 6
        result[axis], result[axis + 3] = axial
        for other in range(3):
            if other != axis:
                result[other], result[other + 3] = -radius, radius
        return tuple(result)

    @property
    def volume_mm3(self) -> float:
        """Объём по упрощённой модели (мм3); `fake_volume_mm3` переопределяет."""
        if self.fake_volume_mm3 is not None:
            return float(self.fake_volume_mm3)
        return self._material()[0]

    @property
    def bbox_mm(self) -> tuple[float, ...] | None:
        """Габарит (x1, y1, z1, x2, y2, z2) по упрощённой модели; `fake_bbox_mm` переопределяет."""
        if self.fake_bbox_mm is not None:
            return tuple(float(v) for v in self.fake_bbox_mm)
        return self._material()[1]

    @property
    def Mass(self) -> float:
        if self.fake_mass_g is not None:
            return float(self.fake_mass_g)
        return self.volume_mm3 * float(self.Density) / 1000.0

    # --- свойства и прочее --------------------------------------------------------------------------
    def DefaultObject(self, object_type: int):
        return FakeDefaultObject(object_type)

    def SetMaterial(self, name: str, density: float) -> bool:
        if not self.material_accepted:
            return False
        self.Material, self.Density = name, density
        return True

    def Update(self) -> bool:
        return False                   # как на реальном КОМПАСе: после успешного пересчёта бывает False

    def features(self, kind: str) -> list[FakeShape]:
        return [s for s in self.created if s.kind == kind]



# --- сборка (задача A16): НЕ проверено на живом КОМПАС, кроме Documents.Add и Parts.AddFromFile ----------
def _transform_box(box: Sequence[float], origin: Sequence[float], axes: Sequence[Sequence[float]]) -> tuple[float, ...]:
    """Габарит детали после переноса в `origin` и поворота (столбцы `axes` это оси детали в сборке)."""
    corners = [(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
    moved = [[origin[i] + sum(axes[k][i] * c[k] for k in range(3)) for i in range(3)] for c in corners]
    return (min(p[0] for p in moved), min(p[1] for p in moved), min(p[2] for p in moved),
            max(p[0] for p in moved), max(p[1] for p in moved), max(p[2] for p in moved))


class FakePlacement3D:
    """IPlacement3D: начало и оси локальной системы координат компонента (копия; применяет UpdatePlacement)."""

    _AXIS_INDEX = {C.o3d_axisOX: 0, C.o3d_axisOY: 1, C.o3d_axisOZ: 2}
    #: Для тестов: "z_as_y" изображает то, что видели на живом v25 (06.12.2026) после SetVector X, Y, Z при
    #: повороте вокруг OX: ось Z читалась (0, 0, -1). Модель: SetVector(OZ) пишет в Y, Z = X × Y.
    quirk: str | None = None

    def __init__(self, origin=(0.0, 0.0, 0.0), axes=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))):
        self.origin = [float(v) for v in origin]
        self.axes = [[float(v) for v in axis] for axis in axes]

    def copy(self) -> "FakePlacement3D":
        return FakePlacement3D(self.origin, self.axes)

    def SetOrigin(self, x: float, y: float, z: float) -> bool:
        self.origin = [float(x), float(y), float(z)]
        return True

    def SetVector(self, axis: int, x: float, y: float, z: float) -> bool:
        index = self._AXIS_INDEX[axis]
        if self.quirk == "z_as_y" and index == 2:
            index = 1
        self.axes[index] = [float(x), float(y), float(z)]
        if self.quirk == "z_as_y":
            (a1, a2, a3), (b1, b2, b3) = self.axes[0], self.axes[1]
            self.axes[2] = [a2 * b3 - a3 * b2, a3 * b1 - a1 * b3, a1 * b2 - a2 * b1]
        return True

    def _call_with_outs_(self, name: str, *args):
        if name == "GetOrigin":
            values, outs = self.origin, args
        elif name == "GetVector":
            values, outs = self.axes[self._AXIS_INDEX[args[0]]], args[1:]
        else:
            raise NotImplementedError(f"фейк: IPlacement3D.{name}")
        for out, value in zip(outs, values):
            out.value = value
        return True


class FakeComponent7:
    """Компонент сборки (IPart7 вставки): файл, положение, фиксация; масса и габарит берутся из детали-источника."""

    def __init__(self, path: str, source: "FakePart7 | None"):
        self.FileName = str(path)
        self.source = source
        self.Name = Path(str(path)).stem
        self.Marking = ""
        self.Fixed = False
        self.placement = FakePlacement3D()
        self._pending: FakePlacement3D | None = None
        self.placement_updates = 0
        self._parts: "FakeParts7 | None" = None   # коллекция, куда вставлен компонент (для Delete)

    def _delete(self) -> bool:
        """Удалить компонент из сборки (M03: отмена расстановки). Живой v25: только `IFeature7.Delete`, у IPart7
        метода нет (простое обращение raw.Delete при позднем связывании уже удаляет и отдаёт bool)."""
        if self._parts is not None and self in self._parts.items:
            self._parts.items.remove(self)
        return True

    @property
    def Placement(self) -> FakePlacement3D:
        """Как в КОМПАС: отдаётся объект положения; изменение вступает в силу только после UpdatePlacement."""
        self._pending = self.placement.copy()
        return self._pending

    def UpdatePlacement(self, redraw: bool = True) -> bool:
        if self._pending is not None:
            self.placement = self._pending.copy()
        self.placement_updates += 1
        return False          # как живой v25 (06.12.2026): всегда False, хотя положение применяется

    def DefaultObject(self, object_type: int):
        return ("component-object", self.Name, int(object_type))

    @property
    def Mass(self) -> float:
        return float(self.source.Mass) if self.source is not None else 0.0

    @property
    def Parts(self):
        """У вставленной подсборки: её компоненты (как IPart7 подсборки)."""
        parts = getattr(self.source, "Parts", None)
        if parts is None:
            raise AttributeError("Parts")
        return parts

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IFeature7", "Delete"):
            return self._delete()
        # Тела вставки в её собственной системе координат (на живом КОМПАС НЕ проверено); у подсборки тел нет.
        if (iface, member) == ("IFeature7", "ResultBodies"):
            if self.source is None or isinstance(self.source, FakeAssembly7):
                raise NotImplementedError("фейк: у вставки подсборки нет ResultBodies")
            box = self.source.bbox_mm
            return None if box is None else FakeBody(box)
        raise NotImplementedError(f"фейк: {iface}.{member}")

    def bbox(self) -> tuple[float, ...] | None:
        box = self.source.bbox_mm if self.source is not None else None
        if box is None:
            return None
        return _transform_box(box, self.placement.origin, self.placement.axes)


class FakeParts7:
    """IParts7: Count, Part(i), AddFromFile(путь, внешний, перерисовать)."""

    def __init__(self, owner: "FakeAssembly7"):
        self.owner = owner
        self.items: list[FakeComponent7] = []

    @property
    def Count(self) -> int:
        return len(self.items)

    def Part(self, index: int) -> FakeComponent7:
        return self.items[index]

    Item = Part

    def AddFromFile(self, path: str, external: bool = True, redraw: bool = True):
        if not Path(str(path)).is_file():
            return None                          # файла нет: компонент не вставлен
        app = self.owner.app
        source = app.saved.get(_key(path)) if app is not None else None
        component = FakeComponent7(str(path), source)
        component._parts = self
        self.items.append(component)
        return component


class FakeMate:
    """Сопряжение: только запоминается (фейк не решает сопряжения и не двигает компоненты)."""

    def __init__(self, constraint_type: int):
        self.ConstraintType = constraint_type
        self.BaseObject1 = self.BaseObject2 = None
        self.ParamValue = 0.0
        self.Fixed = False
        self.update_result = True

    def Update(self) -> bool:
        return self.update_result


class FakeMates:
    def __init__(self):
        self.items: list[FakeMate] = []

    @property
    def Count(self) -> int:
        return len(self.items)

    def Add(self, constraint_type: int) -> FakeMate:
        mate = FakeMate(constraint_type)
        self.items.append(mate)
        return mate


class FakeAssembly7:
    """IPart7 верхнего уровня сборки: компоненты, сопряжения, масса (сумма) и габарит (объединение компонентов)."""

    fake_bbox_mm: tuple[float, ...] | None = None   # задать габарит сборки вручную
    bounds_supported = False      # как живой v25 (06.12.2026): у сборки нет ResultBodies («у детали нет тел»)

    def __init__(self, doc: "FakeDocument | None" = None):
        self.doc = doc
        self.Parts = FakeParts7(self)
        self.MateConstraints = FakeMates()
        self.Name, self.Marking = "", ""
        self.Density = 7.856
        self.rebuilds = 0

    @property
    def app(self) -> "FakeApp7 | None":
        return self.doc._app if self.doc is not None else None

    @property
    def Mass(self) -> float:
        return sum(component.Mass for component in self.Parts.items)

    @property
    def bbox_mm(self) -> tuple[float, ...] | None:
        if self.fake_bbox_mm is not None:
            return tuple(self.fake_bbox_mm)
        boxes = [box for box in (c.bbox() for c in self.Parts.items) if box is not None]
        return _union(None, None) if not boxes else tuple(
            f(b[i] for b in boxes) for f, i in ((min, 0), (min, 1), (min, 2), (max, 3), (max, 4), (max, 5)))

    def DefaultObject(self, object_type: int):
        return FakeDefaultObject(object_type)

    def RebuildModel(self, redraw: bool = True) -> bool:
        self.rebuilds += 1
        return True

    def Update(self) -> bool:
        return False

    def SubFeatures(self, *args):
        return ()

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IFeature7", "ResultBodies"):
            if not self.bounds_supported:
                raise NotImplementedError("фейк: у сборки нет ResultBodies")
            box = self.bbox_mm
            return None if box is None else FakeBody(box)
        raise NotImplementedError(f"фейк: {iface}.{member}")


# --- приложение и API5 --------------------------------------------------------------------------------
class FakeApp7:
    """IApplication: только то, что подтверждено на реальном КОМПАСе v24."""

    #: Признак фейка: ядро не включает на нём запрет непроверенных операций сборки (mkga.core.assembly).
    is_fake = True
    #: Типы сопряжений фейка (MateConstraintType). Значения УСЛОВНЫЕ: настоящие печатает tools/probe_assembly_api.py.
    MATE_CONSTANTS = {"mc_Coincidence": 1001, "mc_Parallel": 1002, "mc_Perpendicular": 1003,
                      "mc_Distance": 1004, "mc_Angle": 1005, "mc_Concentric": 1006}

    def mate_constant(self, name: str) -> int:
        return self.MATE_CONSTANTS[name]

    def __init__(self, version: tuple[int, int, int, int], documents: list[FakeDocument]):
        self._version = version
        self.documents = documents
        self.saved: dict[str, FakePart7] = {}     # путь -> сохранённая деталь (открывается с построением)
        self.Documents = FakeDocuments(documents, self)
        for d in documents:
            d._owner = documents
            d._app = self
        self.active: FakeDocument | None = documents[0] if documents else None
        self.Visible = True

    @property
    def ActiveDocument(self) -> FakeDocument | None:
        return self.active

    def GetSystemVersion(self):
        return (True, *self._version)

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("IPropertyMng", "GetProperties"):
            return tuple(type("FakeProperty", (), {"Id": float(pid), "Name": name})()
                         for pid, name in ((5, "Наименование"), (14, "Тип объекта"), (7, "Примечание")))
        raise NotImplementedError(f"фейк: {iface}.{member}")

    def ApplicationName(self, full_name: bool = True) -> str:
        return f"КОМПАС-3D v{self._version[0]}" if full_name else "KOMPAS-3D"


class _FakeImageExport:
    """API5-экспорт картинки для фейка: заглушки настоящего формата (`api5.FakeApi5`) и поведение КОМПАСа.

    Повторено то, что подтверждено на v25: уже открытый документ скрыто не открывается повторно (`Open`
    возвращает False), скрыто открытый документ виден в `Documents.Count`, пока его не закрыли, а `close`
    вызывается всегда. Формат задаёт поле `format` параметра, а не расширение файла.
    """

    def __init__(self, app: FakeApp7 | None = None):
        self.app = app
        self.api = FakeApi5()
        self.hidden: list[FakeDocument] = []

    # доступ к тому, что запомнили заглушки (для тестов и отладки)
    @property
    def opened(self) -> list[str]:
        return self.api.opened

    @property
    def rendered(self) -> list[Path]:
        return self.api.rendered

    @property
    def params(self) -> list[dict]:
        return self.api.params

    @property
    def closed(self) -> int:
        return self.api.closed

    @property
    def open_result(self) -> bool:
        return self.api.open_result

    @open_result.setter
    def open_result(self, value: bool) -> None:
        self.api.open_result = bool(value)

    @property
    def save_result(self) -> bool:
        return self.api.save_result

    @save_result.setter
    def save_result(self, value: bool) -> None:
        self.api.save_result = bool(value)

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        if (iface, member) == ("KompasObject", "Document3D"):
            return self                    # дальше вызываются члены ksDocument3D уже на этой заглушке
        if (iface, member) == ("ksDocument3D", "Open"):
            path = Path(str(args[0]))
            if self.is_open(path):
                return False            # настоящий КОМПАС: «документ уже открыт»
            opened = self.api._iface_(iface, kind, member, args)
            if opened:
                self.hidden.append(self._hidden_document(path))
            return opened
        if iface == "ksDocument3D" and member in ("close", "Close"):
            self._close_hidden()
            return self.api._iface_(iface, kind, member, args)
        return self.api._iface_(iface, kind, member, args)

    def is_open(self, path: str | Path) -> bool:
        """Открыт ли файл (видимо в Documents или скрыто сейчас)."""
        target = _key(path)
        if any(_key(doc.Path) == target and doc.Path for doc in self._documents()):
            return True
        return any(doc.Path and _key(doc.Path) == target for doc in self.hidden)

    def _documents(self) -> list[FakeDocument]:
        return self.app.documents if self.app is not None else []

    def _hidden_document(self, path: Path) -> FakeDocument:
        doc = FakeDocument(path.name, path)
        doc._hidden = True
        if self.app is not None:
            doc._app = self.app
            saved = self.app.saved.get(_key(path))
            if saved is not None:
                doc._top = saved
            if isinstance(doc._top, FakeAssembly7) or path.suffix.lower() == ".a3d":
                doc.DocumentType = C.ksDocumentAssembly
            doc._owner = self.app.documents
            self.app.documents.append(doc)
        return doc

    def _close_hidden(self) -> None:
        while self.hidden:
            doc = self.hidden.pop()
            doc.closed_with = 0
            if self.app is not None and doc in self.app.documents:
                self.app.documents.remove(doc)


class _Recorder:
    """Заглушка API5: запоминает вызовы ksMessage и т.п. Остальное не подтверждено, не выдумываем."""

    def __init__(self, study: bool = False, home: bool = False, spds: bool = False,
                 version: tuple[int, int, int, int] = (24, 0, 3, 0),
                 image: _FakeImageExport | None = None) -> None:
        self.messages: list[str] = []
        self._version = version
        self.image = image if image is not None else _FakeImageExport()
        # свойства редакции (на реальном КОМПАСе это свойства API5, не методы)
        self.ksIsStudyVersion = study
        self.ksIsHomeVersion = home
        self.ksIsSpdsVersion = spds

    def ksMessage(self, text: str) -> None:
        self.messages.append(text)

    def ksGetSystemVersion(self, *outs) -> int:
        """Как настоящий метод API5: пишет версию в выходные параметры (.value), возвращает код результата."""
        for out, value in zip(outs, self._version):
            out.value = value
        return 1

    def _iface_(self, iface: str, kind: str, member: str, args: tuple):
        """API5 по номеру члена (mkga.core.api5): у фейка всё уходит в заглушку картинки."""
        return self.image._iface_(iface, kind, member, args)

    # короткий доступ к тому, что сделала заглушка картинки (для тестов ядра и рецепта)
    @property
    def opened(self) -> list[str]:
        return self.image.opened

    @property
    def rendered(self) -> list[Path]:
        return self.image.rendered

    @property
    def params(self) -> list[dict]:
        return self.image.params

    @property
    def closed(self) -> int:
        return self.image.closed

    @property
    def open_result(self) -> bool:
        return self.image.open_result

    @open_result.setter
    def open_result(self, value: bool) -> None:
        self.image.open_result = value

    def is_open(self, path: str | Path) -> bool:
        """Открыт ли файл в фейковом КОМПАСе (для проверок «документ уже открыт»)."""
        return self.image.is_open(path)


def make_fake_kompas(
    version: tuple[int, int, int, int] = (24, 0, 3, 0),
    documents: list[FakeDocument] | None = None,
    study: bool = False,
    home: bool = False,
) -> Kompas:
    docs = list(documents or [])
    app7: Any = FakeApp7(version, docs)
    api7 = type("FakeApi7", (), {"Application": app7})()
    image = _FakeImageExport(app7)
    app7.api5 = image                              # для тестов: k.app7.api5.rendered и т.п.
    return Kompas(api5=_Recorder(study=study, home=home, version=version, image=image), api7=api7, app7=app7)
