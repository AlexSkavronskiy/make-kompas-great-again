"""Чтение сохранённой детали: сводка (дерево, масса, объём, габарит, свойства, переменные) и картинка.

Сводка нужна MCP-инструментам `part_inspect`/`part_image` (A04), фиксации версий (A06) и различиям «было/стало»
(A07). Документ открывается СКРЫТО и ТОЛЬКО ДЛЯ ЧТЕНИЯ, файл не меняется, документы пользователя не закрываются,
активный документ не подменяется.

    from mkga.core.inspect3d import summarize, render_image

    summary = summarize(kompas, "Втулка.m3d")          # словарь по схеме schema: 1
    render_image(kompas, "Втулка.m3d", "Втулка.png")    # изометрия без показа окна (API5, см. mkga/core/api5.py)

Схема сводки (нормативная, docs/tasks/A03-inspect-part-and-image.md):

    {"schema": 1,
     "file": "Втулка.m3d",
     "kompas_version": [25, 0, 5, 0],
     "mass_g": 49.36, "volume_mm3": 6283.19,
     "bbox_mm": [-10, -10, 0, 10, 10, 20],
     "props": {"title", "marking", "material", "density_g_cm3", "spec_section"},
     "variables": [{"name", "value", "note"}],
     "tree": [{"kind": "sketch", "name": "Эскиз:1", "plane": "XOY"},
              {"kind": "extrusion", "name": "Элемент выдавливания:1", "sketch": <элемент дерева>,
               "direction": 0, "end_type": 0, "depth_normal": 20.0, "depth_reverse": 0.0, "result": 1}]}

Единицы: длины в мм, масса в граммах, плотность в г/см³. Тип элемента дерева определяется по коллекции, в
которой он найден (`Sketchs`, `Extrusions`, `Rotateds`, `Cuts`, `Holes3D`, `Chamfers`, `Fillets`): у всех
элементов `FeatureType` одинаковый (105). Для остальных элементов дерево содержит `{"kind": "other", "name": ...}`.
Плоскости и оси по умолчанию называются как в рецепте (`XOY`, `XOZ`, `YOZ`, `OX`, `OY`, `OZ`): их имена в
КОМПАСе зависят от языка («Плоскость XY» на v25), своя плоскость идёт под своим именем. «Начало координат» в
дерево не входит: это объект по умолчанию, а не шаг построения.

Чужой документ не закрывается. `Documents.Open` вместо `False` может вернуть УЖЕ открытый объект, поэтому
идентичности документов сравниваются со снимком, сделанным ДО открытия, а скрытый документ закрывается только
если это новый объект, которого до нас не было и который появился в `Documents.Count` (скрытый документ виден
там, пока открыт, — проверено на v25). Если файл уже открыт в КОМПАСе, чтение отказывает заранее: скрыто
повторно открыть его нельзя, а закрывать чужое проект не имеет права (docs/PRINCIPLES.md, п. 1).

Имя и путь это разные вещи: у документа `Name` это имя, а не путь; путь в разных версиях называется
`FileName`, `Path` или `PathName` и читается только `mkga.core.api5.document_path` (своих правил здесь нет).

Проверено на КОМПАС-3D v25.0.5.0 (30.11.2026, исследование A01 и `tools/probe_ai_api.py`). На v24 живой прогон
делает человек (docs/COMPATIBILITY.md). Ловушки:

- API5 понимает только вызовы по номеру члена из библиотеки типов, поэтому картинка живёт в `mkga.core.api5`;
- `GetGabarit` заполняет 6 выходных чисел (x1, y1, z1, x2, y2, z2); у детали с одним телом `ResultBodies` это
  сам `IBody7`, у детали с несколькими — коллекция тел. Габарит сводки это объединение габаритов ВСЕХ тел
  (объём и масса КОМПАСа тоже считаются по всей детали);
- коллекции элементов дерева в разных версиях разные: отсутствующая коллекция пропускается, ошибка чтения
  существующей не скрывается;
- часть свойств вызывается с параметром стороны (`Depth(True)`, `ExtrusionType(True)`), остальные читаются как
  значения: отсутствие члена даёт `None`/пустую строку, сбой чтения идёт наверх.
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

from . import api5, com_iface
from . import constants as C
from .api5 import document_path, is_open, render_image  # noqa: F401  (картинка: реэкспорт из api5, задача A03)
from .kompas import KompasError, com_errors
from .model3d import Part

__all__ = ["read_tree", "read_bounds", "read_variables", "summarize", "render_image"]

#: Плоскости и оси, если объект пришёл как «объект по умолчанию» (фейковый КОМПАС: ("default-object", константа)).
_PLANES = {C.o3d_planeXOY: "XOY", C.o3d_planeXOZ: "XOZ", C.o3d_planeYOZ: "YOZ"}
_AXES = {C.o3d_axisOX: "OX", C.o3d_axisOY: "OY", C.o3d_axisOZ: "OZ"}

#: Тип объекта «Начало координат» (o3d_pointCS из ksObj3dTypeEnum; в mkga.core.constants его нет, генерация
#: на v25 добавила бы лишние константы). Проверено на v25: у элемента дерева `ModelObjectType` = 4.
_O3D_POINT_CS = 4

#: Свойство документа SPCSection (раздел и подраздел спецификации) хранится как XML свойств детали.
_SPEC_SECTION = re.compile(r'id="SPCSection"[^>]*?\bvalue="(\d+)"', re.S)

#: HRESULT «такого члена у объекта нет»: DISP_E_MEMBERNOTFOUND и DISP_E_UNKNOWNNAME.
_NO_MEMBER_HRESULTS = frozenset({-2147352573, -2147352570})

#: Исключения «свойства/метода нет»: отсутствующий атрибут заглушки, чужая сигнатура свойства, заглушка без метода.
_NO_MEMBER_ERRORS = (AttributeError, TypeError, NotImplementedError)


# --- служебное чтение ----------------------------------------------------------------------------
def _missing(e: BaseException) -> bool:
    """Означает ли ошибка «этого члена здесь нет» (а не сбой чтения, который скрывать нельзя)."""
    if isinstance(e, _NO_MEMBER_ERRORS):
        return True
    return type(e).__name__ == "com_error" and bool(e.args) and e.args[0] in _NO_MEMBER_HRESULTS


def _get(obj, name: str, *args, default=None):
    """Прочитать свойство или метод COM-объекта; отсутствие члена даёт `default`, сбой чтения идёт наверх.

    У части свойств КОМПАСа есть параметр стороны (`Depth(Normal)`), поэтому вызываемое значение вызывается с
    `args`, а обычное (у заглушек свойство может быть просто атрибутом) берётся как есть.
    """
    if obj is None:
        return default
    try:
        value = getattr(obj, name)
        # Свойство-объект COM (`Plane`, `Sketch`, `Axis`) тоже «вызываемое»: у CDispatch есть __call__ (член по
        # умолчанию). Вызов такого объекта даёт DISP_E_MEMBERNOTFOUND, и поле молча становилось None (v25, 01.12.2026).
        return value(*args) if callable(value) and not _is_com_object(value) else value
    except Exception as e:
        if _missing(e):
            return default
        raise


def _is_com_object(value) -> bool:
    """Объект COM (pywin32 CDispatch), а не метод: такой объект нельзя вызывать как свойство с параметром."""
    return hasattr(value, "_oleobj_")


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_text(value) -> str:
    return "" if value is None else str(value)


def _name(obj) -> str | None:
    """Имя COM-объекта (`Name`) или None. Это ИМЯ, а не путь: путь читает `api5.document_path`."""
    name = _get(obj, "Name", default=None)
    return str(name) if name else None


def _default_objects(top) -> dict:
    """`Reference` плоскостей и осей детали по умолчанию -> короткое имя («XOY», «OY»), как в рецепте.

    Имена этих объектов в КОМПАСе зависят от языка и версии («Плоскость XY», «Ось Y» на v25), а `Reference`
    у объекта по умолчанию и у плоскости эскиза совпадает (проверено на v25, 01.12.2026). Нет `DefaultObject`
    или `Reference` (заглушки, старые версии): словарь пуст, тогда берётся имя объекта.
    """
    refs: dict = {}
    for const, short in (*_PLANES.items(), *_AXES.items()):
        try:
            obj = top.DefaultObject(const)
        except Exception as e:
            if _missing(e):
                return refs
            raise
        ref = _get(obj, "Reference", default=None)
        if ref is not None:
            refs[ref] = short
    return refs


def _object_name(obj, names: dict, defaults: dict | None = None):
    """Имя объекта (плоскости, оси): короткое имя объекта по умолчанию («XOY»), иначе `Name` либо константа
    объекта по умолчанию (фейк, заглушки)."""
    if defaults:
        ref = _get(obj, "Reference", default=None)
        if ref is not None and ref in defaults:
            return defaults[ref]
    name = _name(obj)
    if name is not None:
        return name
    if isinstance(obj, (tuple, list)) and len(obj) == 2:
        return names.get(_as_int(obj[1]))
    return None


def _items(top, name: str):
    """Элементы коллекции модели по порядку или None, если коллекции в этой версии нет.

    Набор коллекций у разных версий разный: отсутствующую пропускаем. Ошибка чтения УЖЕ существующей
    коллекции (в том числе отдельного элемента) не скрывается.
    """
    try:
        collection = getattr(top, name)
        return [collection.Item(i) for i in range(int(collection.Count))]
    except Exception as e:
        if _missing(e):
            return None
        raise


# --- параметры элементов дерева --------------------------------------------------------------------
def _sketch_params(obj, defaults: dict) -> dict:
    return {"plane": _object_name(_get(obj, "Plane", default=None), _PLANES, defaults)}


def _extrusion_params(obj, defaults: dict) -> dict:
    """Параметры выдавливания (в том числе выреза): глубина и тип по обеим сторонам, результат операции."""
    return {
        "sketch": _name(_get(obj, "Sketch", default=None)),
        "direction": _as_int(_get(obj, "Direction", default=None)),
        "end_type": _as_int(_get(obj, "ExtrusionType", True, default=None)),
        "depth_normal": _as_float(_get(obj, "Depth", True, default=None)),
        "depth_reverse": _as_float(_get(obj, "Depth", False, default=None)),
        "result": _as_int(_get(obj, "OperationResult", default=None)),
    }


def _rotated_params(obj, defaults: dict) -> dict:
    """Параметры вращения: профиль (эскиз), ось, направление, угол и результат операции."""
    return {
        "sketch": _name(_get(obj, "Profile", default=None)),
        "axis": _object_name(_get(obj, "Axis", default=None), _AXES, defaults),
        "direction": _as_int(_get(obj, "Direction", default=None)),
        "angle": _as_float(_get(obj, "Angle", True, default=None)),
        "result": _as_int(_get(obj, "OperationResult", default=None)),
    }


def _generic_params(obj, defaults: dict) -> dict:
    """Вырез, отверстие, фаска, скругление и прочие: общее поле результата (1 тело, 2 вырез)."""
    return {"result": _as_int(_get(obj, "OperationResult", default=None))}


#: Коллекции элементов дерева: имя коллекции -> вид элемента и чтение параметров. Резервный порядок дерева,
#: когда `SubFeatures` недоступен, совпадает с порядком этого списка (эскизы идут первыми).
_COLLECTIONS = (
    ("Sketchs", "sketch", _sketch_params),
    ("Extrusions", "extrusion", _extrusion_params),
    ("Rotateds", "rotated", _rotated_params),
    ("Cuts", "cut", _generic_params),
    ("Holes3D", "hole3d", _generic_params),
    ("Chamfers", "chamfer", _generic_params),
    ("Fillets", "fillet", _generic_params),
)


def _tree_order(top) -> list[str] | None:
    """Порядок элементов дерева из `SubFeatures(0, False, False)` (имена) или None, если порядка нет.

    У заглушек и старых версий метода может не быть: тогда порядок берётся из коллекций. Незнакомые ошибки
    чтения порядка не скрываются (сводка без порядка была бы другой, а не «почти такой же»).
    """
    try:
        features = top.SubFeatures(0, False, False)
    except Exception as e:
        # RuntimeError — так о недоступном SubFeatures сообщают заглушки (mkga.core.fake, тесты).
        if _missing(e) or isinstance(e, RuntimeError):
            return None
        raise
    if features is None:
        return None
    # «Начало координат» (o3d_pointCS) это объект по умолчанию, а не шаг построения: в дерево сводки не идёт.
    order = [_name(feature) for feature in features
             if _as_int(_get(feature, "ModelObjectType", default=None)) != _O3D_POINT_CS]
    return [name for name in order if name] or None


# --- публичное чтение -------------------------------------------------------------------------------
def read_tree(top) -> list[dict]:
    """Дерево построения детали по порядку: имя, вид и параметры каждого элемента.

    Порядок берётся из `top.SubFeatures(0, False, False)` (имена вида «Эскиз:1», «Элемент выдавливания:1»).
    Вид элемента выводится из коллекции, где он найден, а не из `FeatureType` (он у всех 105). У операции в
    поле `sketch` лежит САМ элемент дерева эскиза (как в сводке JSON), у эскиза — плоскость. Незнакомые
    элементы идут как `{"kind": "other", "name": ...}`.
    """
    items: dict[str, dict] = {}
    defaults = _default_objects(top)
    for collection, kind, reader in _COLLECTIONS:
        for i, obj in enumerate(_items(top, collection) or ()):
            name = _name(obj) or f"{kind}:{i + 1}"
            items[name] = {"kind": kind, "name": name, **reader(obj, defaults)}

    # Ссылки операций на эскизы: имя -> сам элемент дерева.
    for item in items.values():
        ref = item.get("sketch")
        if isinstance(ref, str):
            item["sketch"] = items.get(ref)

    order = _tree_order(top) or list(items)
    tree = [items.get(name) or {"kind": "other", "name": name} for name in order]
    seen = {id(item) for item in tree}
    tree += [item for item in items.values() if id(item) not in seen]   # не потерять элементы вне SubFeatures
    return tree


def _bodies(bodies) -> list:
    """Тела детали списком: `ResultBodies` может быть телом, списком тел или коллекцией с Count/Item."""
    if bodies is None:
        raise KompasError("у детали нет тел: габарит не прочитать")
    if isinstance(bodies, (list, tuple)):
        result = list(bodies)
    else:
        count = _as_int(_get(bodies, "Count", default=None))
        result = [bodies] if count is None else [bodies.Item(i) for i in range(count)]
    if not result:
        raise KompasError("у детали нет тел: габарит не прочитать")
    return result


def _gabarit(body) -> tuple[float, ...]:
    """Габарит одного тела (x1, y1, z1, x2, y2, z2) в мм через `IBody7.GetGabarit`."""
    outs = com_iface.out_doubles(6)
    if not com_iface.invoke_with_outs(body, "GetGabarit", *outs):
        raise KompasError("КОМПАС не вернул габарит детали")
    return tuple(float(o.value) for o in outs)


def read_bounds(top) -> tuple[float, ...]:
    """Габарит ВСЕХ тел детали (x1, y1, z1, x2, y2, z2) в мм: объединение `IBody7.GetGabarit`.

    У многотельной детали `ResultBodies` это коллекция тел; объём и масса КОМПАСа тоже относятся ко всей
    детали, поэтому и габарит сводки берётся по всем телам, а не только по первому.
    """
    with com_errors("чтение габарита детали"):
        boxes = [_gabarit(body) for body in _bodies(com_iface.get(top, "IFeature7", "ResultBodies"))]
    return (round(min(box[0] for box in boxes), 6), round(min(box[1] for box in boxes), 6),
            round(min(box[2] for box in boxes), 6), round(max(box[3] for box in boxes), 6),
            round(max(box[4] for box in boxes), 6), round(max(box[5] for box in boxes), 6))


def read_variables(top) -> list[dict]:
    """Переменные детали: `[{"name", "value", "note"}]` (`IFeature7.VariablesCount` и `Variable(i)`)."""
    with com_errors("чтение переменных детали"):
        count = _as_int(com_iface.get(top, "IFeature7", "VariablesCount", False, False)) or 0
        out = []
        for i in range(count):
            variable = com_iface.get(top, "IFeature7", "Variable", False, False, i)
            raw = _get(variable, "Value", default=None)
            value = _as_float(raw)
            out.append({
                "name": _as_text(_get(variable, "Name", default=None)),
                "value": raw if value is None else value,
                "note": _as_text(_get(variable, "Note", default=None)),
            })
    return out


def _spec_section(doc):
    """Раздел спецификации из свойства документа SPCSection (номер) или None, если свойства нет."""
    try:
        xml = com_iface.get(doc, "IPropertyKeeper", "Properties")
    except Exception as e:
        if _missing(e):
            return None
        raise
    if not isinstance(xml, str):
        return None
    found = _SPEC_SECTION.search(xml)
    return int(found.group(1)) if found else None


# --- скрытое открытие: чужой документ не закрываем ---------------------------------------------------
class _Snapshot:
    """Что было открыто в КОМПАСе ДО нашего `Open`: сами документы, их пути и число.

    Объекты нужны, чтобы узнать уже открытый документ, даже если `Open` вернул его вместо `False` (обёртки
    pywin32 вокруг одного COM-объекта разные, поэтому сравниваются «сырые» интерфейсы, а не обёртки).
    """

    __slots__ = ("docs", "paths")

    def __init__(self, docs: list):
        self.docs = docs
        # Путь открытого документа: FileName / Path / PathName (api5.document_path), а не Name.
        self.paths = {api5._key(p) for p in map(document_path, docs) if p is not None}

    def __len__(self) -> int:
        return len(self.docs)

    def owns(self, doc) -> bool:
        """Был ли `doc` открыт до нас (тогда он чужой и закрывать его нельзя)."""
        if any(_same_object(doc, old) for old in self.docs):
            return True
        path = document_path(doc)
        return path is not None and api5._key(path) in self.paths


def _same_object(a, b) -> bool:
    """Один и тот же документ? Сравниваются идентичности объектов, а не имена и не пути."""
    return a is b or getattr(a, "_oleobj_", a) == getattr(b, "_oleobj_", b)


def _active_document(kompas):
    """Активный документ КОМПАСа или None (если свойства нет, проверять нечего)."""
    try:
        return kompas.app7.ActiveDocument
    except Exception as e:
        if _missing(e):
            return None
        raise


def _already_open(src: Path) -> KompasError:
    """Отказ для документа, открытого у пользователя: закрывать его проект не имеет права."""
    return KompasError(f"документ уже открыт в КОМПАСе: {src.name}. Закройте его и повторите "
                       "(открыть чужой документ скрыто нельзя, а закрывать его мы не будем)")


def _open_owned(kompas, src: Path):
    """Открыть файл скрыто и только на чтение; вернуть документ, который ТОЧНО открыли мы.

    Уже открытый документ не возвращается и не закрывается: если `Open` вернул существующий объект, чтение
    отказывает. Второй, независимый признак «наш»: скрытый документ появляется в `Documents.Count` (на v25
    он виден там, пока открыт), поэтому `Open`, не добавивший документа, тоже не даёт права закрывать.
    """
    snapshot = _Snapshot(_documents(kompas))
    with com_errors(f"открытие {src.name}"):
        doc = kompas.app7.Documents.Open(str(src.resolve()), False, True)
    if not doc:
        raise KompasError(f"КОМПАС не открыл {src.name} скрыто: возможно, документ уже открыт "
                          "(закройте его) или файл занят другой программой")
    if snapshot.owns(doc):
        raise _already_open(src)
    if _open_count(kompas) <= len(snapshot):
        raise KompasError(f"КОМПАС вернул документ {src.name}, но нового документа в нём не появилось: "
                          "закрывать его мы не будем (возможно, он уже открыт — закройте его и повторите)")
    return doc


def _documents(kompas) -> list:
    """Документы, открытые в КОМПАСе сейчас. Нужны САМИ объекты (сравнение идентичностей), а не только пути."""
    with com_errors("чтение списка открытых документов"):
        docs = kompas.app7.Documents
        return [docs.Item(i) for i in range(int(docs.Count))]


def _open_count(kompas) -> int:
    """Сколько документов открыто в КОМПАСе (скрытый документ виден здесь, пока открыт)."""
    with com_errors("чтение числа открытых документов"):
        return int(kompas.app7.Documents.Count)


def _close_hidden(doc, src: Path) -> None:
    """Закрыть скрыто открытый нами документ без сохранения (kdDoNotSaveChanges = 0)."""
    with com_errors(f"закрытие {src.name}"):
        doc.Close(0)


def _check_active(kompas, before, src: Path) -> None:
    """Убедиться, что скрытое чтение вернуло активный документ пользователя на место."""
    after = _active_document(kompas)
    if not _same_object(before, after):
        raise KompasError(f"после чтения {src.name} активным стал другой документ ({_name(after) or '—'}): "
                          "скрытое чтение не должно менять активный документ, верните нужный документ")


def summarize(kompas, path) -> dict:
    """Сводка сохранённой детали по схеме `schema: 1`, без показа окна и без изменения файла.

    Файл открывается скрыто и только для чтения (`Documents.Open(path, False, True)`), закрывается без
    сохранения (`Close(0)`), в том числе при исключении, но ТОЛЬКО если документ открыли мы: уже открытый
    пользователем документ не закрывается (даже если `Open` вернул его же), активный документ проверяется.
    """
    src = Path(path).expanduser()
    if not src.is_file():
        raise KompasError(f"файл не найден: {src}")
    if is_open(kompas, src):
        raise _already_open(src)
    active = _active_document(kompas)          # активный документ пользователя: после чтения должен быть тем же
    doc = _open_owned(kompas, src)
    try:
        summary = _read_summary(kompas, src, doc)
    except BaseException:
        with contextlib.suppress(Exception):   # исходная ошибка важнее ошибки закрытия скрытого документа
            _close_hidden(doc, src)
        raise
    _close_hidden(doc, src)
    _check_active(kompas, active, src)
    return summary


def _read_summary(kompas, src: Path, doc) -> dict:
    """Прочитать сводку из открытого документа; закрытием документа занимается `summarize`."""
    part = Part(kompas, doc, owned=False)      # owned=False: чужой документ не закрывается через Part.close
    top = part.top
    return {
        "schema": 1,
        "file": src.name,
        "kompas_version": list(kompas.version),
        "mass_g": part.mass_g,
        "volume_mm3": part.volume_mm3,
        "bbox_mm": list(read_bounds(top)),
        "props": {
            "title": _as_text(_name(top)),
            "marking": _as_text(_get(top, "Marking", default=None)),
            "material": _as_text(_get(top, "Material", default=None)),
            "density_g_cm3": part.density,
            "spec_section": _spec_section(doc),
        },
        "variables": read_variables(top),
        "tree": read_tree(top),
    }
