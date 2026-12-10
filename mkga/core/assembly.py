"""Сборка как код: рецепт сборки (`type: assembly`), проверка без КОМПАСа, исполнитель и чтение сборки (задача A16).

Нормативный формат: docs/AI_AND_VERSIONS.md, раздел 4.4 (копия для подсказки агента: mkga/ai/recipe_format.md).

    from mkga.core import assembly

    data = assembly.parse(text)                  # проверка схемы, лимитов, ссылок; КОМПАС не нужен
    plan = assembly.plan(data, folder, "Плита", standards)   # какие файлы появятся (без КОМПАСа)
    with store.begin("mcp", "Создать сборку") as session:     # ВСЕ файлы одной сессией отката
        result = assembly.build(data, kompas, folder, session, "Плита", standards=standards)

Исполнитель строит детали рецептов (`mkga.core.recipe_build`), ставит изделия каталога (через переданный
`StandardMaker`: ядро не зависит от мода «Каталог комплектующих»), вставляет компоненты в НОВУЮ скрытую сборку,
задаёт положение, фиксацию и сопряжения, сверяет результат с расчётом (число компонентов, масса = сумма масс
деталей, габарит = объединение габаритов деталей в их положении, положение каждого компонента) и сохраняет
сборку и её рецепт. Всё пишется через одну сессию `safe_io`: при любой ошибке сессию откатывает владелец
(`with ... as session` делает это сам), созданные нами документы закрываются без сохранения.

Пути компонентов (п. 6 задачи A16, связь с A13): детали рецептов и изделия каталога создаются в папке сборки,
готовые файлы (`file`, `recipe_file`) берутся только из папки сборки по относительному пути без `..`. Так
сборка и все её детали лежат в одной папке проекта и попадают в версии (GitCAD).

**Что проверено на живом КОМПАС, а что нет (правило docs/MODEL3D.md: операция без живого теста в слой не
попадает).** Проверено: новый документ-сборка (`Documents.Add(ksDocumentAssembly, False)`) и вставка детали из
файла (`TopPart.Parts.AddFromFile(путь, True, False)`, tests/test_live_components.py, v24 и v25), чтение состава
открытой сборки (`Parts.Count`, `Parts.Part(i).FileName`, v25); 06.12.2026 на v25 живым тестом
`tests/test_live_assembly.py` проверены положение (SetVector X и Y, `UpdatePlacement` всегда False), фиксация,
свойства, перестроение, сохранение, масса; габарит у сборки v25 не читается, считается по компонентам.
НЕ проверено исполнителем: сопряжения (`MateConstraints.Add`).
Поэтому на НАСТОЯЩЕМ КОМПАС исполнитель отказывает ДО построения чего-либо, если рецепту нужны
непроверенные операции (`AssemblyNotVerified`); снять запрет можно только явно: `allow_unverified=True` или
переменная окружения `MKGA_ASSEMBLY_UNVERIFIED=1` (для живой проверки владельцем: `tools/probe_assembly_api.py`,
`tests/test_live_assembly.py`). После живой проверки операция вносится в `VERIFIED_OPS` с версией и датой.
Фейковый КОМПАС (`mkga.core.fake`) запрет не включает: на нём проверяется логика, а не КОМПАС.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from . import com_iface, inspect3d
from . import constants as C
from .expr import RecipeError, number
from .kompas import KompasError, com_errors

__all__ = [
    "AssemblyError", "AssemblyNotVerified", "AssemblyPlan", "AssemblyResult", "PartInfo", "StandardMaker",
    "VERIFIED_OPS", "build", "evaluate", "is_assembly", "parse", "plan", "required_ops", "rotation_matrix",
    "summarize_assembly", "to_text", "validate",
]

SCHEMA_VERSION = 1
TYPE = "assembly"
MAX_PARTS = 50
MAX_COMPONENTS = 200
MAX_MATES = 200
MAX_ROTATIONS = 3
MAX_PARAMS = 50
MAX_EXPRESSION_LENGTH = 200
MAX_ABS_VALUE = 10000.0
DEFAULT_MASS_TOL = 1e-5          # масса сборки против суммы масс деталей (одни и те же числа КОМПАС)
DEFAULT_EXPECT_MASS_TOL = 1e-3   # ожидание из рецепта (`expect.mass_g`): расчёт человека или ИИ
DEFAULT_BBOX_TOL_MM = 0.01
PLACEMENT_TOL_MM = 1e-6
RECIPE_SUFFIX = ".mkga.json"
ASSEMBLY_ID = "assembly"          # ссылка сопряжения на саму сборку: ["assembly", "XOY"]

PLANES = ("XOY", "XOZ", "YOZ")
AXES = ("OX", "OY", "OZ")
#: Виды сопряжений рецепта -> (что соединяют: плоскости или оси, нужен ли value, имя константы MateConstraintType).
#: Имена констант из справки SDK КОМПАС (IMateConstraints3D.Add(MateConstraintType)); значения НЕ проверены
#: на живом КОМПАС: их печатает `tools/probe_assembly_api.py constants`.
MATES = {
    "coincident": ("plane", False, "mc_Coincidence"),
    "parallel": ("plane", False, "mc_Parallel"),
    "perpendicular": ("plane", False, "mc_Perpendicular"),
    "distance": ("plane", True, "mc_Distance"),
    "angle": ("plane", True, "mc_Angle"),
    "coaxial": ("axis", False, "mc_Concentric"),
}
_REF_CODES = {"XOY": C.o3d_planeXOY, "XOZ": C.o3d_planeXOZ, "YOZ": C.o3d_planeYOZ,
              "OX": C.o3d_axisOX, "OY": C.o3d_axisOY, "OZ": C.o3d_axisOZ}

#: Операции КОМПАС, которые проверены на живом КОМПАС (операция -> где и когда). Остальные из `OPS` на настоящем
#: КОМПАС выполняются только с явным разрешением (`allow_unverified`, `MKGA_ASSEMBLY_UNVERIFIED=1`).
VERIFIED_OPS: dict[str, str] = {
    "new_assembly": "v24, v25: Documents.Add(ksDocumentAssembly, False), tests/test_live_components.py",
    "insert": "v24, v25: TopPart.Parts.AddFromFile(путь, True, False), tests/test_live_components.py",
    "placement": "v25 06.12.2026: SetOrigin, SetVector X затем Y (Z КОМПАС выводит сам), UpdatePlacement (всегда False), "
                 "чтение обратно; tools/probe_assembly_api.py placement, tests/test_live_assembly.py",
    "fix": "v25 06.12.2026: IPart7.Fixed, tests/test_live_assembly.py",
    "props": "v25 06.12.2026: наименование и обозначение сборки, tests/test_live_assembly.py",
    "rebuild": "v25 06.12.2026: RebuildModel(True) = True, tests/test_live_assembly.py",
    "save": "v25 06.12.2026: сохранение .a3d и подсборки, tests/test_live_assembly.py",
    "mate": "v25 10.12.2026: все шесть видов пробой (Update и Valid всегда True, ошибку видно только по положению); "
            "совпадение и параллельность сонаправленно (Alignment 1), расстояние b->a; tests/test_live_assembly.py",
}
#: Все операции исполнителя и их названия для сообщений.
OPS = {
    "new_assembly": "новая сборка",
    "insert": "вставка компонента из файла",
    "placement": "положение компонента (Placement, SetOrigin, SetVector, UpdatePlacement)",
    "fix": "фиксация компонента (Fixed)",
    "mate": "сопряжения (MateConstraints.Add)",
    "props": "наименование и обозначение сборки",
    "rebuild": "перестроение сборки (RebuildModel)",
    "save": "сохранение сборки (SaveAs .a3d)",
}
UNVERIFIED_ENV = "MKGA_ASSEMBLY_UNVERIFIED"

_TOP_KEYS = ("schema", "type", "name", "params", "parts", "components", "mates", "props", "expect")
_SOURCE_KEYS = ("recipe", "recipe_file", "standard", "file")
_PART_KEYS = (*_SOURCE_KEYS, "file_name")
_STANDARD_KEYS = ("id", "size", "length", "strength", "variant")
_COMPONENT_KEYS = ("id", "part", "position", "rotate", "fixed")
_ROTATE_KEYS = ("axis", "angle")
_MATE_KEYS = ("type", "a", "b", "value")
_PROPS_KEYS = ("title", "marking")
_EXPECT_KEYS = ("components", "mass_g", "mass_tol", "bbox_mm", "bbox_tol_mm")
_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESERVED = frozenset({"pi", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "min", "max", "abs", "round"})
_PART_SUFFIXES = (".m3d", ".a3d")


class AssemblyError(KompasError):
    """Сборка не построена или результат не совпал с расчётом (текст понятен пользователю)."""


class AssemblyNotVerified(AssemblyError):
    """Рецепту нужны операции, не проверенные на живом КОМПАС (на настоящем КОМПАС они выключены)."""


# --- проверка формата (без КОМПАСа) ---------------------------------------------------------------------

def _type_name(value: Any) -> str:
    return {dict: "объект", list: "список", str: "строка", bool: "логическое значение", int: "целое число",
            float: "число", type(None): "null"}.get(type(value), type(value).__name__)


def _object(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise RecipeError(f"{where}: ожидается объект JSON, получено {_type_name(value)}")
    return value


def _keys(body: Mapping[str, Any], allowed: Sequence[str], where: str) -> None:
    unknown = [str(key) for key in body if key not in allowed]
    if unknown:
        raise RecipeError(f"{where}: неизвестные ключи {', '.join(unknown)} (допустимы {', '.join(allowed)})")


def _text(value: Any, where: str, max_length: int = 200, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise RecipeError(f"{where}: ожидается строка, получено {_type_name(value)}")
    if not allow_empty and not value.strip():
        raise RecipeError(f"{where}: пустая строка недопустима")
    if len(value) > max_length:
        raise RecipeError(f"{where}: строка длиннее {max_length} символов")
    return value


def _expr(value: Any, where: str) -> None:
    """Форма числового поля: число JSON или строка-выражение (значение проверяет `evaluate`)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise RecipeError(f"{where}: ожидается число или выражение, получено {_type_name(value)}")
    if isinstance(value, str):
        if not value.strip():
            raise RecipeError(f"{where}: пустое выражение")
        if len(value) > MAX_EXPRESSION_LENGTH:
            raise RecipeError(f"{where}: выражение длиннее {MAX_EXPRESSION_LENGTH} символов")
    elif not math.isfinite(float(value)):
        raise RecipeError(f"{where}: число должно быть конечным")


def _relative_path(value: Any, where: str, suffixes: Sequence[str]) -> str:
    """Относительный путь внутри папки сборки: без диска, UNC, `..` и с нужным расширением."""
    text = _text(value, where, max_length=260)
    if text.startswith(("\\\\", "//", "/", "\\")) or PureWindowsPath(text).drive or Path(text).is_absolute():
        raise RecipeError(f"{where}: нужен путь ОТНОСИТЕЛЬНО папки сборки (без диска и сетевых путей): {text!r}")
    parts = re.split(r"[\\/]+", text)
    if ".." in parts:
        raise RecipeError(f"{where}: путь не должен выходить из папки сборки ('..'): {text!r}")
    if not text.lower().endswith(tuple(suffixes)):
        raise RecipeError(f"{where}: ожидается файл {' или '.join(suffixes)}, получено {text!r}")
    return text


def is_assembly(data: Any) -> bool:
    """Рецепт сборки (`"type": "assembly"`), а не детали."""
    return isinstance(data, dict) and data.get("type") == TYPE


def validate(data: Any) -> dict:
    """Проверить структуру рецепта сборки: схема, ключи, лимиты, ссылки, рецепты деталей. Без КОМПАСа."""
    try:
        _validate(data)
    except RecursionError:
        raise RecipeError("рецепт сборки слишком глубоко вложен") from None
    return data


def _validate(data: Any) -> None:
    data = _object(data, "рецепт сборки")
    _keys(data, _TOP_KEYS, "рецепт сборки")
    schema = data.get("schema")
    if isinstance(schema, bool) or schema != SCHEMA_VERSION:
        raise RecipeError(f"schema: поддерживается {SCHEMA_VERSION}, получено {schema!r}")
    if data.get("type") != TYPE:
        raise RecipeError(f"type: для сборки нужно \"{TYPE}\", получено {data.get('type')!r}")
    if "name" in data:
        _text(data["name"], "name")

    params = data.get("params", {})
    _object(params, "params")
    if len(params) > MAX_PARAMS:
        raise RecipeError(f"параметров {len(params)}, допустимо не больше {MAX_PARAMS}")
    for name, value in params.items():
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or len(name) > 50 or name in _RESERVED:
            raise RecipeError(f"параметр {name!r}: нужен латинский идентификатор, не занятый функциями выражений")
        _expr(value, f"параметр {name}")

    parts = _object(data.get("parts"), "parts")
    if not parts:
        raise RecipeError("parts: нужна хотя бы одна деталь")
    if len(parts) > MAX_PARTS:
        raise RecipeError(f"деталей {len(parts)}, допустимо не больше {MAX_PARTS}")
    for key, part in parts.items():
        _validate_part(key, part)

    components = data.get("components")
    if not isinstance(components, list) or not components:
        raise RecipeError("components: нужен непустой список компонентов")
    if len(components) > MAX_COMPONENTS:
        raise RecipeError(f"компонентов {len(components)}, допустимо не больше {MAX_COMPONENTS}")
    ids: set[str] = set()
    for index, component in enumerate(components, 1):
        _validate_component(component, index, parts, ids)

    mates = data.get("mates", [])
    if not isinstance(mates, list):
        raise RecipeError(f"mates: ожидается список, получено {_type_name(mates)}")
    if len(mates) > MAX_MATES:
        raise RecipeError(f"сопряжений {len(mates)}, допустимо не больше {MAX_MATES}")
    for index, mate in enumerate(mates, 1):
        _validate_mate(mate, index, ids)

    if "props" in data:
        props = _object(data["props"], "props")
        _keys(props, _PROPS_KEYS, "props")
        if "title" in props:
            _text(props["title"], "props.title")
        if "marking" in props:
            _text(props["marking"], "props.marking", max_length=100, allow_empty=True)
    if "expect" in data:
        _validate_expect(_object(data["expect"], "expect"))


def _validate_part(key: Any, part: Any) -> None:
    if not isinstance(key, str) or not _ID_RE.fullmatch(key):
        raise RecipeError(f"parts: ключ детали {key!r} должен быть латинским идентификатором (до 64 символов)")
    where = f"деталь {key}"
    part = _object(part, where)
    _keys(part, _PART_KEYS, where)
    sources = [name for name in _SOURCE_KEYS if name in part]
    if len(sources) != 1:
        raise RecipeError(f"{where}: задайте ровно один источник из {', '.join(_SOURCE_KEYS)} "
                          f"(сейчас: {', '.join(sources) or 'ни одного'})")
    source = sources[0]
    if "file_name" in part:
        if source not in ("recipe", "recipe_file"):
            raise RecipeError(f"{where}: file_name задаётся только детали из рецепта")
        _text(part["file_name"], f"{where}: file_name", max_length=120)
    if source == "recipe":
        from .recipe import validate as validate_part   # рецепт детали проверяется своим модулем
        try:
            validate_part(part["recipe"])
        except RecipeError as e:
            raise RecipeError(f"{where}: рецепт детали: {e}") from e
    elif source == "recipe_file":
        _relative_path(part["recipe_file"], f"{where}: recipe_file", (RECIPE_SUFFIX,))
    elif source == "file":
        _relative_path(part["file"], f"{where}: file", _PART_SUFFIXES)
    else:
        spec = _object(part["standard"], f"{where}: standard")
        _keys(spec, _STANDARD_KEYS, f"{where}: standard")
        _text(spec.get("id"), f"{where}: standard.id", max_length=40)
        _text(spec.get("size"), f"{where}: standard.size", max_length=40)
        if "length" in spec:
            _expr(spec["length"], f"{where}: standard.length")
        for name in ("strength", "variant"):
            if name in spec:
                _text(spec[name], f"{where}: standard.{name}", max_length=100)


def _validate_component(component: Any, index: int, parts: Mapping, ids: set[str]) -> None:
    where = f"компонент {index}"
    component = _object(component, where)
    _keys(component, _COMPONENT_KEYS, where)
    comp_id = component.get("id")
    if not isinstance(comp_id, str) or not _ID_RE.fullmatch(comp_id) or comp_id == ASSEMBLY_ID:
        raise RecipeError(f"{where}: id {comp_id!r} должен быть латинским идентификатором (кроме «{ASSEMBLY_ID}»)")
    if comp_id in ids:
        raise RecipeError(f"{where}: id {comp_id!r} уже занят")
    ids.add(comp_id)
    where = f"компонент {comp_id}"
    ref = component.get("part")
    if not isinstance(ref, str) or ref not in parts:
        raise RecipeError(f"{where}: part {ref!r} не объявлена в parts")
    if "position" in component:
        position = component["position"]
        if not isinstance(position, list) or len(position) != 3:
            raise RecipeError(f"{where}: position это [x, y, z] в мм")
        for axis, value in zip("xyz", position):
            _expr(value, f"{where}: position.{axis}")
    if "rotate" in component:
        rotations = component["rotate"]
        if not isinstance(rotations, list) or len(rotations) > MAX_ROTATIONS:
            raise RecipeError(f"{where}: rotate это список до {MAX_ROTATIONS} поворотов "
                              "[{\"axis\": \"OX\", \"angle\": 90}, ...]")
        for number_, rotation in enumerate(rotations, 1):
            rotation = _object(rotation, f"{where}: rotate[{number_}]")
            _keys(rotation, _ROTATE_KEYS, f"{where}: rotate[{number_}]")
            if rotation.get("axis") not in AXES:
                raise RecipeError(f"{where}: rotate[{number_}].axis: допустимы {', '.join(AXES)}")
            if "angle" not in rotation:
                raise RecipeError(f"{where}: rotate[{number_}]: нет angle (градусы)")
            _expr(rotation["angle"], f"{where}: rotate[{number_}].angle")
    if "fixed" in component and not isinstance(component["fixed"], bool):
        raise RecipeError(f"{where}: fixed должно быть true или false")


def _validate_mate(mate: Any, index: int, ids: set[str]) -> None:
    where = f"сопряжение {index}"
    mate = _object(mate, where)
    _keys(mate, _MATE_KEYS, where)
    kind = mate.get("type")
    if kind not in MATES:
        raise RecipeError(f"{where}: type {kind!r}, допустимы {', '.join(MATES)}")
    where = f"сопряжение {index} ({kind})"
    geometry, needs_value, _const = MATES[kind]
    allowed = PLANES if geometry == "plane" else AXES
    for side in ("a", "b"):
        ref = mate.get(side)
        if not isinstance(ref, list) or len(ref) != 2:
            raise RecipeError(f"{where}: {side} это [id компонента или \"{ASSEMBLY_ID}\", "
                              f"{' | '.join(allowed)}]")
        owner, element = ref
        if owner != ASSEMBLY_ID and owner not in ids:
            raise RecipeError(f"{where}: {side}: компонент {owner!r} не объявлен в components")
        if element not in allowed:
            raise RecipeError(f"{where}: {side}: {element!r}, для {kind} допустимы {', '.join(allowed)}")
    if mate["a"][0] == mate["b"][0]:
        raise RecipeError(f"{where}: a и b относятся к одному компоненту")
    if needs_value:
        if "value" not in mate:
            raise RecipeError(f"{where}: нужно value ({'мм' if kind == 'distance' else 'градусы'})")
        _expr(mate["value"], f"{where}: value")
    elif "value" in mate:
        raise RecipeError(f"{where}: value задаётся только у distance и angle")


def _validate_expect(expect: Mapping[str, Any]) -> None:
    _keys(expect, _EXPECT_KEYS, "expect")
    if not any(key in expect for key in ("components", "mass_g", "bbox_mm")):
        raise RecipeError("expect: нужен components, mass_g или bbox_mm (иначе проверять нечего)")
    if "components" in expect:
        value = expect["components"]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_COMPONENTS:
            raise RecipeError(f"expect.components: целое от 1 до {MAX_COMPONENTS}")
    for key in ("mass_g", "mass_tol", "bbox_tol_mm"):
        if key in expect:
            _expr(expect[key], f"expect.{key}")
    if "bbox_mm" in expect:
        bbox = expect["bbox_mm"]
        if not isinstance(bbox, list) or len(bbox) != 6:
            raise RecipeError("expect.bbox_mm: список из шести чисел [x1, y1, z1, x2, y2, z2]")
        for i, value in enumerate(bbox):
            _expr(value, f"expect.bbox_mm[{i}]")


def parse(text: str) -> dict:
    """Разобрать и проверить рецепт сборки из текста JSON. Повторы ключей, NaN и Infinity отвергаются."""
    from .recipe import _no_duplicate_keys, _reject_constant
    if not isinstance(text, str):
        raise RecipeError(f"рецепт сборки должен быть текстом JSON, получено {_type_name(text)}")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except RecipeError:
        raise
    except json.JSONDecodeError as exc:
        raise RecipeError(f"неверный JSON: строка {exc.lineno}, столбец {exc.colno}: {exc.msg}") from exc
    except RecursionError:
        raise RecipeError("JSON слишком глубоко вложен") from None
    return validate(data)


def to_text(data: dict) -> str:
    """Стабильная запись рецепта сборки (ключи верхнего уровня в порядке формата, отступ 2)."""
    validate(data)
    ordered = {key: data[key] for key in _TOP_KEYS if key in data}
    return json.dumps(ordered, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


# --- вычисление ----------------------------------------------------------------------------------------

def _value(value: Any, where: str, params: Mapping[str, float], *, positive: bool = False,
           max_abs: float | None = MAX_ABS_VALUE) -> float:
    try:
        result = float(number(value, params))
    except RecipeError as e:
        raise RecipeError(f"{where}: {e}") from e
    if not math.isfinite(result):
        raise RecipeError(f"{where}: число должно быть конечным")
    if max_abs is not None and abs(result) > max_abs:
        raise RecipeError(f"{where}: значение по модулю больше {max_abs:g}")
    if positive and result <= 0:
        raise RecipeError(f"{where}: значение должно быть больше нуля, получено {result:g}")
    return result


def evaluate(data: dict) -> dict:
    """Проверить и вычислить рецепт сборки: выражения положения, углов, значений сопряжений и ожиданий -> числа.

    Рецепты деталей внутри (`parts.*.recipe`) остаются как есть: их вычисляет исполнитель рецепта детали.
    Добавляются умолчания: position [0, 0, 0], rotate [], допуски expect.
    """
    from .recipe import resolve_params
    validate(data)
    params = resolve_params(data.get("params", {}))
    for name, value in params.items():
        if abs(value) > MAX_ABS_VALUE:
            raise RecipeError(f"параметр {name}: значение по модулю больше {MAX_ABS_VALUE:g}")
    out: dict[str, Any] = {"schema": SCHEMA_VERSION, "type": TYPE}
    if "name" in data:
        out["name"] = data["name"]
    out["params"] = params
    parts: dict[str, dict] = {}
    for key, part in data["parts"].items():
        part = dict(part)
        if "standard" in part:
            spec = dict(part["standard"])
            if "length" in spec:
                spec["length"] = _value(spec["length"], f"деталь {key}: standard.length", params, positive=True)
            part["standard"] = spec
        parts[key] = part
    out["parts"] = parts
    components = []
    for component in data["components"]:
        where = f"компонент {component['id']}"
        position = [_value(v, f"{where}: position.{axis}", params)
                    for axis, v in zip("xyz", component.get("position", [0, 0, 0]))]
        rotations = [{"axis": r["axis"], "angle": _value(r["angle"], f"{where}: rotate.angle", params, max_abs=3600)}
                     for r in component.get("rotate", [])]
        item = {"id": component["id"], "part": component["part"], "position": position, "rotate": rotations}
        if "fixed" in component:
            item["fixed"] = component["fixed"]
        components.append(item)
    out["components"] = components
    mates = []
    for index, mate in enumerate(data.get("mates", []), 1):
        item = {"type": mate["type"], "a": list(mate["a"]), "b": list(mate["b"])}
        if "value" in mate:
            item["value"] = _value(mate["value"], f"сопряжение {index}: value", params,
                                   max_abs=MAX_ABS_VALUE if mate["type"] == "distance" else 360)
        mates.append(item)
    out["mates"] = mates
    if "props" in data:
        out["props"] = dict(data["props"])
    if "expect" in data:
        expect = dict(data["expect"])
        if "mass_g" in expect:
            expect["mass_g"] = _value(expect["mass_g"], "expect.mass_g", params, positive=True, max_abs=None)
        expect["mass_tol"] = _value(expect.get("mass_tol", DEFAULT_EXPECT_MASS_TOL), "expect.mass_tol", params,
                                    positive=True, max_abs=1.0)
        if "bbox_mm" in expect:
            expect["bbox_mm"] = [_value(v, f"expect.bbox_mm[{i}]", params) for i, v in enumerate(expect["bbox_mm"])]
        expect["bbox_tol_mm"] = _value(expect.get("bbox_tol_mm", DEFAULT_BBOX_TOL_MM), "expect.bbox_tol_mm", params,
                                       positive=True, max_abs=100.0)
        out["expect"] = expect
    return out


# --- геометрия: поворот и габарит ------------------------------------------------------------------------

Matrix = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]
IDENTITY: Matrix = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def _clean(value: float) -> float:
    """Убрать шум 1e-17 у синусов кратных 90° углов (иначе габарит «-0.0000000001»)."""
    rounded = round(value)
    return float(rounded) if abs(value - rounded) < 1e-12 else value


def _axis_rotation(axis: str, degrees: float) -> Matrix:
    c, s = _clean(math.cos(math.radians(degrees))), _clean(math.sin(math.radians(degrees)))
    if axis == "OX":
        return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))
    if axis == "OY":
        return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))
    return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))


def _matmul(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))  # type: ignore[return-value]


def rotation_matrix(rotations: Iterable[Mapping[str, Any]]) -> Matrix:
    """Матрица поворота компонента: повороты вокруг осей СБОРКИ по порядку (сначала первый). Столбцы это оси
    компонента X, Y, Z в координатах сборки. Углы в градусах, положительный угол против часовой стрелки, если
    смотреть с конца оси."""
    result = IDENTITY
    for rotation in rotations:
        result = _matmul(_axis_rotation(rotation["axis"], float(rotation["angle"])), result)
    return result


def _column(matrix: Matrix, index: int) -> tuple[float, float, float]:
    return (matrix[0][index], matrix[1][index], matrix[2][index])


def _right_angles(rotations: Iterable[Mapping[str, Any]]) -> bool:
    return all(abs(float(r["angle"]) / 90.0 - round(float(r["angle"]) / 90.0)) < 1e-9 for r in rotations)


def transform_bbox(bbox: Sequence[float], position: Sequence[float], matrix: Matrix) -> tuple[float, ...]:
    """Габарит детали (в её системе координат) после поворота и переноса: габарит восьми углов."""
    corners = [(x, y, z) for x in (bbox[0], bbox[3]) for y in (bbox[1], bbox[4]) for z in (bbox[2], bbox[5])]
    moved = [tuple(position[i] + sum(matrix[i][k] * corner[k] for k in range(3)) for i in range(3))
             for corner in corners]
    return (min(p[0] for p in moved), min(p[1] for p in moved), min(p[2] for p in moved),
            max(p[0] for p in moved), max(p[1] for p in moved), max(p[2] for p in moved))


def _union(boxes: Iterable[Sequence[float]]) -> tuple[float, ...] | None:
    boxes = list(boxes)
    if not boxes:
        return None
    return tuple(round(v, 6) for v in (min(b[0] for b in boxes), min(b[1] for b in boxes), min(b[2] for b in boxes),
                                       max(b[3] for b in boxes), max(b[4] for b in boxes), max(b[5] for b in boxes)))


# --- план: какие файлы появятся (без КОМПАСа) ---------------------------------------------------------------

class StandardMaker(Protocol):
    """Изделия каталога для исполнителя (реализация в `mkga.mcp.assembly_tools`, ядро от мода не зависит)."""

    def path(self, spec: Mapping[str, Any], folder: Path) -> Path:
        """Путь файла изделия в папке `folder` (проверка спецификации по таблице стандарта, без КОМПАСа)."""

    def create(self, spec: Mapping[str, Any], folder: Path, session, kompas, overwrite: bool) -> Path:
        """Построить изделие и сохранить его через ПЕРЕДАННУЮ сессию (без своей фиксации)."""


@dataclass
class PlannedPart:
    key: str
    source: str                 # recipe | recipe_file | standard | file
    path: Path                  # файл детали (.m3d или готовый .m3d/.a3d)
    recipe_path: Path | None = None   # рядом с деталью из рецепта
    recipe: dict | None = None        # рецепт детали (для recipe и recipe_file)
    creates: bool = True              # создаётся исполнителем (иначе берётся готовый файл)


@dataclass
class AssemblyPlan:
    folder: Path
    path: Path                  # файл сборки .a3d
    recipe_path: Path           # рецепт сборки рядом
    parts: dict[str, PlannedPart]

    def created_files(self) -> list[Path]:
        """Все файлы, которые запишет исполнитель (по порядку записи): детали, их рецепты, сборка, её рецепт."""
        files: list[Path] = []
        for part in self.parts.values():
            if part.creates:
                files.append(part.path)
                if part.recipe_path is not None:
                    files.append(part.recipe_path)
        return [*files, self.path, self.recipe_path]

    def used_files(self) -> list[Path]:
        """Готовые файлы проекта, которые сборка только читает (`file`)."""
        return [part.path for part in self.parts.values() if not part.creates]


def _safe_stem(text: str) -> str:
    from ..recipe_cli import safe_stem
    name = str(text).strip().replace("/", "_").replace("\\", "_")
    for suffix in (RECIPE_SUFFIX, ".m3d", ".a3d"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    return safe_stem(name + RECIPE_SUFFIX)


def project_path(folder: Path, relative: str) -> Path:
    """Файл внутри папки сборки по относительному пути; выход за папку (ссылка, `..`) это ошибка."""
    folder = Path(folder).resolve()
    target = (folder / Path(*re.split(r"[\\/]+", relative))).resolve()
    if target != folder and folder not in target.parents:
        raise RecipeError(f"файл {relative!r} лежит вне папки сборки {folder}: компоненты берутся только из папки "
                          "проекта (иначе они не попадут в версии)")
    return target


def plan(data: dict, folder: str | Path, stem: str, standards: StandardMaker | None = None,
         sources: str | Path | None = None) -> AssemblyPlan:
    """Рассчитать файлы сборки без КОМПАСа: детали из рецептов и каталога создаются в `folder`, готовые файлы
    (`file`, `recipe_file`) берутся из папки проекта `sources` (по умолчанию та же `folder`; другая только у
    предпросмотра во временной папке). Две детали с одним файлом, отсутствующий готовый файл или рецепт это
    `RecipeError`."""
    from .recipe import parse_file
    folder = Path(folder)
    sources = Path(sources) if sources is not None else folder
    stem = _safe_stem(stem)
    parts: dict[str, PlannedPart] = {}
    seen: dict[str, str] = {}
    for key, part in data["parts"].items():
        where = f"деталь {key}"
        if "recipe" in part or "recipe_file" in part:
            if "recipe" in part:
                recipe = part["recipe"]
            else:
                source = project_path(sources, part["recipe_file"])
                if not source.is_file():
                    raise RecipeError(f"{where}: нет файла рецепта {source}")
                try:
                    recipe = parse_file(source)
                except RecipeError as e:
                    raise RecipeError(f"{where}: {source.name}: {e}") from e
            name = part.get("file_name") or str(recipe.get("name") or "").split(";", 1)[0].strip() or key
            part_stem = _safe_stem(name)
            planned = PlannedPart(key, "recipe" if "recipe" in part else "recipe_file", folder / f"{part_stem}.m3d",
                                  folder / f"{part_stem}{RECIPE_SUFFIX}", recipe)
            if "recipe_file" in part and planned.recipe_path.resolve() == project_path(sources, part["recipe_file"]):
                planned.recipe_path = None        # рецепт уже лежит рядом: не переписываем его
        elif "standard" in part:
            if standards is None:
                raise RecipeError(f"{where}: каталог комплектующих недоступен")
            try:
                path = Path(standards.path(part["standard"], folder))
            except RecipeError:
                raise
            except Exception as e:     # noqa: BLE001 - ошибка каталога (типоразмер, длина) понятна модели
                raise RecipeError(f"{where}: {e}") from e
            planned = PlannedPart(key, "standard", path)
        else:
            path = project_path(sources, part["file"])
            if not path.is_file():
                raise RecipeError(f"{where}: нет файла {path}")
            planned = PlannedPart(key, "file", path, creates=False)
        for candidate in (planned.path, planned.recipe_path):
            if candidate is None:
                continue
            marker = str(candidate.resolve()).casefold()
            if marker in seen:
                raise RecipeError(f"{where}: файл {candidate.name} уже даёт деталь {seen[marker]}: используйте один "
                                  "ключ parts для одинаковых деталей (компонентов может быть сколько угодно)")
            seen[marker] = key
        parts[key] = planned
    assembly_path, recipe_path = folder / f"{stem}.a3d", folder / f"{stem}{RECIPE_SUFFIX}"
    for candidate in (assembly_path, recipe_path):
        if str(candidate.resolve()).casefold() in seen:
            raise RecipeError(f"файл сборки {candidate.name} совпадает с файлом детали: задайте другое имя сборки")
    return AssemblyPlan(folder, assembly_path, recipe_path, parts)


# --- проверенность операций -----------------------------------------------------------------------------------

def _is_fake(kompas) -> bool:
    return getattr(getattr(kompas, "app7", None), "is_fake", False) is True


def required_ops(data: dict) -> list[str]:
    """Операции КОМПАС, которые нужны рецепту (для запрета непроверенного и для сообщения)."""
    ops = ["new_assembly", "insert"]
    if any(c.get("position", [0, 0, 0]) != [0, 0, 0] or c.get("rotate") for c in data["components"]):
        ops.append("placement")
    if any("fixed" in c for c in data["components"]):
        ops.append("fix")
    if data.get("mates"):
        ops.append("mate")
    if data.get("props"):
        ops.append("props")
    return [*ops, "rebuild", "save"]


def unverified_ops(data: dict) -> list[str]:
    return [op for op in required_ops(data) if op not in VERIFIED_OPS]


def check_allowed(data: dict, kompas, allow_unverified: bool | None = None) -> list[str]:
    """Запрет непроверенных операций на настоящем КОМПАС. Возвращает список непроверенных (для предупреждения).

    Фейк: разрешено всё. Настоящий КОМПАС: непроверенные операции только с `allow_unverified=True` или
    `MKGA_ASSEMBLY_UNVERIFIED=1`, иначе `AssemblyNotVerified` ДО построения чего-либо.
    """
    missing = unverified_ops(data)
    if _is_fake(kompas) or not missing:
        return []
    if allow_unverified is None:
        allow_unverified = os.environ.get(UNVERIFIED_ENV) == "1"
    if not allow_unverified:
        names = "; ".join(OPS[op] for op in missing)
        raise AssemblyNotVerified(
            f"создание сборок на настоящем КОМПАС пока выключено: не проверены на живом КОМПАС операции: {names}. "
            f"Владелец проверяет их скриптом tools/probe_assembly_api.py и тестом tests/test_live_assembly.py "
            f"(для такой проверки {UNVERIFIED_ENV}=1). Детали по рецепту и из каталога создавать можно.")
    return missing


# --- исполнитель ---------------------------------------------------------------------------------------------

@dataclass
class PartInfo:
    """Деталь сборки после построения: файл и измерения (масса г, габарит мм в системе координат детали)."""

    key: str
    source: str
    path: Path
    mass_g: float
    bbox_mm: tuple[float, ...] | None
    title: str = ""


@dataclass
class AssemblyResult:
    path: Path
    recipe_path: Path
    parts: dict[str, PartInfo]
    components: int
    mass_g: float
    expected_mass_g: float
    bbox_mm: tuple[float, ...] | None
    expected_bbox_mm: tuple[float, ...] | None
    files: list[Path] = field(default_factory=list)       # всё, что записано сессией
    warnings: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)       # что сверено (для текста результата)


def build(data: dict, kompas, folder: str | Path, session, stem: str, *, standards: StandardMaker | None = None,
          replace: bool = False, allow_unverified: bool | None = None, sources: str | Path | None = None,
          summarize: Callable[[Any, Path], dict] | None = None) -> AssemblyResult:
    """Построить детали, собрать сборку, сверить с расчётом и сохранить ВСЁ через `session`.

    `session` это сессия `safe_io` владельца: исполнитель её не фиксирует и не откатывает (это делает `with`
    владельца), но закрывает свои документы при любой ошибке. `replace=False`: существующий файл результата это
    ошибка до построения. `sources` это папка проекта для готовых файлов (по умолчанию `folder`).
    `summarize` (по умолчанию `inspect3d.summarize`) читает массу и габарит деталей.
    """
    evaluated = evaluate(data)
    warnings = [f"не проверено на живом КОМПАС: {OPS[op]}" for op in check_allowed(evaluated, kompas,
                                                                                   allow_unverified)]
    summarize = summarize or inspect3d.summarize
    the_plan = plan(data, folder, stem, standards, sources)
    if not replace:
        existing = [p for p in the_plan.created_files() if p.exists()]
        if existing:
            raise RecipeError("файлы уже есть: " + ", ".join(str(p) for p in existing)
                              + ". Нужна замена (replace) или другое имя")
    files: list[Path] = []
    parts: dict[str, PartInfo] = {}
    for key, planned in the_plan.parts.items():
        parts[key] = _make_part(planned, data["parts"][key], kompas, session, standards, replace, summarize, files)

    checks: list[str] = []
    doc = kompas.new_document(C.ksDocumentAssembly, False)
    try:
        top = doc.TopPart
        inserted = _insert_components(top, evaluated, parts)
        if evaluated["mates"]:
            _add_mates(kompas, top, evaluated["mates"], inserted)
        if evaluated.get("props"):
            _set_props(kompas, doc, top, evaluated["props"])
        _rebuild(top)
        measured = _verify(top, evaluated, parts, inserted, checks, warnings)
        kompas.save_as(session, doc, the_plan.path)
        files.append(the_plan.path)
    finally:
        with contextlib.suppress(Exception):     # созданный нами документ закрываем всегда, без сохранения
            kompas.close_document(doc)
    session.write_text(the_plan.recipe_path, to_text(data))
    files.append(the_plan.recipe_path)
    mass, expected_mass, bbox, expected_bbox = measured
    return AssemblyResult(the_plan.path, the_plan.recipe_path, parts, len(inserted), mass, expected_mass, bbox,
                          expected_bbox, files, warnings, checks)


def _make_part(planned: PlannedPart, spec: Mapping, kompas, session, standards, replace: bool,
               summarize, files: list[Path]) -> PartInfo:
    """Построить и сохранить деталь (рецепт, каталог) или взять готовый файл; прочитать массу и габарит."""
    where = f"деталь {planned.key}"
    if planned.source in ("recipe", "recipe_file"):
        from .recipe import to_text as recipe_text
        from .recipe_build import build as build_part
        try:
            result = build_part(planned.recipe, kompas)
        except RecipeError as e:
            raise RecipeError(f"{where}: {e}") from e
        try:
            result.part.save_as(session, planned.path)
        finally:
            result.close()
        files.append(planned.path)
        if planned.recipe_path is not None:
            session.write_text(planned.recipe_path, recipe_text(planned.recipe))
            files.append(planned.recipe_path)
    elif planned.source == "standard":
        try:
            made = Path(standards.create(spec["standard"], planned.path.parent, session, kompas, replace))
        except RecipeError:
            raise
        except KompasError:
            raise
        except Exception as e:     # noqa: BLE001 - ошибка каталога понятна модели
            raise RecipeError(f"{where}: {e}") from e
        if made.resolve() != planned.path.resolve():
            raise AssemblyError(f"{where}: каталог создал {made.name}, а ожидался {planned.path.name}")
        files.append(planned.path)
    if session.dry_run:
        raise AssemblyError("предпросмотр сборки строится настоящей записью во временную папку, а не dry_run")
    try:
        if planned.path.suffix.lower() == ".a3d":       # подсборка: своя сводка (масса и габарит, если читаются)
            summary = summarize_assembly(kompas, planned.path)
        else:
            summary = summarize(kompas, planned.path)
    except KompasError as e:
        raise AssemblyError(f"{where}: не удалось прочитать {planned.path.name}: {e}") from e
    bbox = summary.get("bbox_mm")
    mass = summary.get("mass_g")
    if not isinstance(mass, (int, float)) or not math.isfinite(mass) or mass <= 0:
        raise AssemblyError(f"{where}: масса {planned.path.name} не положительна ({mass!r})")
    title = str((summary.get("props") or {}).get("title") or "")
    return PartInfo(planned.key, planned.source, planned.path, float(mass),
                    tuple(float(v) for v in bbox) if bbox else None, title)


@dataclass
class _Inserted:
    id: str
    part: str
    raw: Any
    position: tuple[float, float, float]
    matrix: Matrix


def _insert_components(top, data: dict, parts: Mapping[str, PartInfo]) -> list[_Inserted]:
    inserted: list[_Inserted] = []
    for component in data["components"]:
        info = parts[component["part"]]
        where = f"компонент {component['id']}"
        with com_errors(f"{where}: вставка {info.path.name}"):
            raw = top.Parts.AddFromFile(str(info.path.resolve()), True, False)
        if not raw:
            raise AssemblyError(f"{where}: КОМПАС не вставил {info.path.name}")
        position = tuple(component["position"])
        matrix = rotation_matrix(component["rotate"])
        if position != (0.0, 0.0, 0.0) or matrix != IDENTITY:
            _place(raw, position, matrix, where)
        if "fixed" in component:
            with com_errors(f"{where}: фиксация"):
                raw.Fixed = bool(component["fixed"])
        inserted.append(_Inserted(component["id"], component["part"], raw, position, matrix))  # type: ignore[arg-type]
    return inserted


AXIS_TOL = 1e-6
_AXIS_CODES = (C.o3d_axisOX, C.o3d_axisOY, C.o3d_axisOZ)
#: Порядки `SetVector` (индексы осей X=0, Y=1, Z=2), которые пробует `_place`. На живом v25 (06.12.2026) после
#: SetVector X, Y, Z при повороте вокруг OX на 90° ось Z читалась (0, 0, -1) вместо (0, -1, 0), поэтому оси
#: проверяются чтением обратно (`GetVector`), а при расхождении пробуется следующий порядок.
#: Живая проба v25 (06.12.2026): подходят X, Y (ось Z КОМПАС выводит сам) и Z, Y, X; X, Y, Z / X, Z / Z, X / Y, Z дают
#: неверные оси (последний SetVector перезаписывает Z). Первым идёт проверенный X, Y, остальные запасные.
PLACEMENT_ORDERS: tuple[tuple[int, ...], ...] = ((0, 1), (2, 1, 0), (0, 1, 2), (0, 2), (2, 0), (1, 2))


def _axes(raw) -> tuple[tuple[float, float, float], ...]:
    """Оси X, Y, Z локальной системы компонента, прочитанные из КОМПАС (`IPlacement3D.GetVector`)."""
    placement = raw.Placement
    out = []
    for code in _AXIS_CODES:
        outs = com_iface.out_doubles(3)
        with com_errors("чтение осей компонента"):
            if not com_iface.invoke_with_outs(placement, "GetVector", code, *outs):
                raise KompasError("КОМПАС не вернул ось системы координат компонента")
        out.append(tuple(round(float(o.value), 9) for o in outs))
    return tuple(out)  # type: ignore[return-value]


def _axes_match(got, matrix: Matrix) -> bool:
    return all(abs(got[i][r] - matrix[r][i]) <= AXIS_TOL for i in range(3) for r in range(3))


def _place(raw, position: Sequence[float], matrix: Matrix, where: str) -> str:
    """Положение компонента: начало и оси, затем UpdatePlacement; результат проверяется чтением обратно.

    Живой v25 (06.12.2026): SetOrigin и SetVector возвращают True, UpdatePlacement(True) всегда False, хотя
    положение применяется; поэтому результат UpdatePlacement не признак ошибки, а начало и оси читаются обратно.
    Возвращает порядок осей, который подошёл (для журнала)."""
    last = None
    for order in (PLACEMENT_ORDERS if matrix != IDENTITY else ((),)):
        with com_errors(f"{where}: положение"):
            placement = raw.Placement
            placement.SetOrigin(*(float(v) for v in position))
            for index in order:
                placement.SetVector(_AXIS_CODES[index], *_column(matrix, index))
            raw.UpdatePlacement(True)
        origin = _origin(raw)
        if max(abs(a - b) for a, b in zip(origin, position)) > PLACEMENT_TOL_MM:
            raise AssemblyError(f"{where}: КОМПАС не принял положение: начало {origin} вместо {tuple(position)}")
        if not order:
            return "начало"
        last = _axes(raw)
        if _axes_match(last, matrix):
            return "оси " + "".join("XYZ"[i] for i in order)
    want = tuple(_column(matrix, i) for i in range(3))
    raise AssemblyError(f"{where}: КОМПАС не принял поворот: оси {last} вместо {want} "
                        "(ни один порядок SetVector не подошёл; запустите tools/probe_assembly_api.py placement)")


def _mate_constant(kompas, name: str) -> int:
    """Значение MateConstraintType по имени: у фейка из `app7.mate_constant`, у КОМПАС из библиотеки типов."""
    hook = getattr(kompas.app7, "mate_constant", None)
    if callable(hook):
        return int(hook(name))
    from . import typelib
    for guid in (typelib.CONSTANTS3D_TYPELIB, None):
        try:
            enums = typelib.read_enums() if guid else typelib.read_enums(com_iface.API7_TYPELIB)
        except Exception:     # noqa: BLE001 - библиотеки нет: ищем в следующей
            continue
        for members in enums.values():
            if name in members:
                return int(members[name])
    raise AssemblyError(f"в библиотеках типов КОМПАС нет константы сопряжения {name}: "
                        "запустите tools/probe_assembly_api.py constants")


def _ref(top, inserted: Mapping[str, _Inserted], ref: Sequence[str]):
    owner, element = ref
    obj = top if owner == ASSEMBLY_ID else inserted[owner].raw
    with com_errors(f"объект {owner}.{element}"):
        return obj.DefaultObject(_REF_CODES[element])


_COORIENTED = ("coincident", "parallel")
_ALIGN_COORIENTED = 1       # ksMateConstraintAlignmentEnum: Opposite -1, Closest 0, Cooriented 1


def _add_mates(kompas, top, mates: Sequence[Mapping], inserted: list[_Inserted]) -> None:
    by_id = {item.id: item for item in inserted}
    for index, mate in enumerate(mates, 1):
        where = f"сопряжение {index} ({mate['type']})"
        constant = _mate_constant(kompas, MATES[mate["type"]][2])
        a, b = _ref(top, by_id, mate["a"]), _ref(top, by_id, mate["b"])
        with com_errors(where):
            raw = top.MateConstraints.Add(constant)
            if mate["type"] == "distance":
                # v25 (10.12.2026): КОМПАС кладёт BaseObject2 на +value по нормали BaseObject1. В рецепте «a на value
                # по нормали b», поэтому порядок обратный.
                raw.BaseObject1, raw.BaseObject2 = b, a
            else:
                raw.BaseObject1, raw.BaseObject2 = a, b
            if mate["type"] in _COORIENTED:
                # По умолчанию (ksMCAlignmentClosest) совпадение плоскостей даёт встречные нормали и переворачивает
                # компонент (v25, 10.12.2026); сонаправленно = без переворота, как ждёт автор рецепта.
                raw.Alignment = _ALIGN_COORIENTED
            if "value" in mate:
                raw.ParamValue = float(mate["value"])
            built = raw.Update()
        if built is False:
            raise AssemblyError(f"{where}: КОМПАС не построил сопряжение (проверьте, что положения ему не противоречат)")


def _set_props(kompas, doc, top, props: Mapping) -> None:
    from .model3d import PROP_TITLE, Part
    with com_errors("свойства сборки"):
        if "title" in props:
            Part(kompas, doc, owned=False)._doc_property(PROP_TITLE, props["title"])
            top.Name = props["title"]
        if "marking" in props:
            top.Marking = props["marking"]


def _rebuild(top) -> None:
    with com_errors("перестроение сборки"):
        rebuild = getattr(top, "RebuildModel", None)
        if rebuild is not None:
            rebuild(True)
        top.Update()      # как у детали: результат Update не признак ошибки


def _origin(raw) -> tuple[float, float, float]:
    outs = com_iface.out_doubles(3)
    with com_errors("чтение положения компонента"):
        if not com_iface.invoke_with_outs(raw.Placement, "GetOrigin", *outs):
            raise KompasError("КОМПАС не вернул начало системы координат компонента")
    return tuple(round(float(o.value), 9) for o in outs)  # type: ignore[return-value]


def _verify(top, data: dict, parts: Mapping[str, PartInfo], inserted: list[_Inserted], checks: list[str],
            warnings: list[str]) -> tuple[float, float, tuple | None, tuple | None]:
    """Сверить сборку с расчётом: число компонентов, положение каждого, массу, габарит; и `expect` рецепта."""
    with com_errors("чтение состава сборки"):
        count = int(top.Parts.Count)
    if count != len(inserted):
        raise AssemblyError(f"в сборке {count} компонентов, а вставлено {len(inserted)}")
    checks.append(f"компонентов {count}")

    for item in inserted:
        got = _origin(item.raw)
        if max(abs(a - b) for a, b in zip(got, item.position)) > PLACEMENT_TOL_MM:
            raise AssemblyError(f"компонент {item.id}: положение {got} вместо {item.position}: "
                                "КОМПАС не применил положение или его сдвинуло сопряжение (задайте положение так, "
                                "чтобы сопряжения уже выполнялись: КОМПАС двигает компонент к ближайшему решению)")
    checks.append("положение каждого компонента")

    expected_mass = sum(parts[item.part].mass_g for item in inserted)
    with com_errors("чтение массы сборки"):
        top.Update()
        mass = float(top.Mass)
    if abs(mass - expected_mass) > DEFAULT_MASS_TOL * expected_mass:
        raise AssemblyError(f"масса сборки {mass:.6g} г отличается от суммы масс деталей {expected_mass:.6g} г "
                            f"(допуск {DEFAULT_MASS_TOL:.0e})")
    checks.append(f"масса {mass:.6g} г = сумма масс деталей")

    boxes = [transform_bbox(parts[i.part].bbox_mm, i.position, i.matrix) for i in inserted if parts[i.part].bbox_mm]
    expected_bbox = _union(boxes) if len(boxes) == len(inserted) else None
    bbox: tuple | None
    try:
        bbox = tuple(inspect3d.read_bounds(top))
    except Exception:     # noqa: BLE001 - у сборки v25 нет ResultBodies («у детали нет тел»), живьём 06.12.2026
        bbox = _placed_bounds(inserted, parts, warnings)
    if bbox is not None and expected_bbox is not None:
        if _all_right(data):
            diff = max(abs(a - b) for a, b in zip(bbox, expected_bbox))
            if diff > DEFAULT_BBOX_TOL_MM:
                raise AssemblyError(f"габарит сборки {_fmt(bbox)} отличается от расчёта {_fmt(expected_bbox)} "
                                    f"на {diff:.4g} мм (допуск {DEFAULT_BBOX_TOL_MM:g})")
            checks.append(f"габарит {_fmt(bbox)} = объединение габаритов деталей")
        else:
            warnings.append("габарит не сверялся с расчётом: есть поворот не кратный 90°")

    expect = data.get("expect")
    if expect:
        if "components" in expect and expect["components"] != count:
            raise AssemblyError(f"expect.components: ожидалось {expect['components']}, в сборке {count}")
        if "mass_g" in expect:
            error = abs(mass - expect["mass_g"]) / expect["mass_g"]
            if error > expect["mass_tol"]:
                raise AssemblyError(f"масса {mass:.6g} г отличается от ожидаемой {expect['mass_g']:.6g} г на "
                                    f"{error:.2e} (допуск {expect['mass_tol']:.0e})")
        if "bbox_mm" in expect:
            got = bbox if bbox is not None else expected_bbox
            if got is None:
                raise AssemblyError("expect.bbox_mm задан, но габарит сборки не определить")
            diff = max(abs(a - b) for a, b in zip(got, expect["bbox_mm"]))
            if diff > expect["bbox_tol_mm"]:
                raise AssemblyError(f"габарит {_fmt(got)} отличается от ожидаемого {_fmt(expect['bbox_mm'])} "
                                    f"на {diff:.4g} мм (допуск {expect['bbox_tol_mm']:g})")
        checks.append("ожидание рецепта (expect)")
    return mass, expected_mass, bbox, expected_bbox


def _placed_bounds(inserted: list[_Inserted], parts: Mapping[str, PartInfo], warnings: list[str]):
    """Габарит сборки по габаритам деталей (прочитаны КОМПАС из файлов деталей) и положениям компонентов,
    прочитанным обратно из КОМПАС (начало и оси). У сборки v25 `ResultBodies` нет, поэтому так."""
    boxes = []
    try:
        for item in inserted:
            box = parts[item.part].bbox_mm
            if not box:
                raise KompasError(f"у детали {item.part} габарит не прочитан")
            boxes.append(transform_bbox(box, _origin(item.raw), _component_matrix(item.raw)))
    except Exception as e:     # noqa: BLE001 - без габарита сверяем остальное
        warnings.append(f"габарит сборки не прочитан ({e}): сверены состав, положения и масса")
        return None
    return _union(boxes)


def _component_matrix(raw) -> Matrix:
    axes = _axes(raw)
    return tuple(tuple(axes[c][r] for c in range(3)) for r in range(3))  # type: ignore[return-value]


def assembly_bounds(top, depth: int = 0) -> tuple[float, ...]:
    """Габарит сборки (x1, y1, z1, x2, y2, z2) в мм.

    Сначала `ResultBodies` самой сборки (на v25 у сборки тел нет: «у детали нет тел», 06.12.2026), иначе
    объединение габаритов компонентов: тела компонента (`IFeature7.ResultBodies` вставки, в его системе координат)
    или, у подсборки, её компоненты рекурсивно; затем перенос по началу и осям компонента, прочитанным из КОМПАС.
    Чтение тел вставки и система координат их габарита на живом КОМПАС НЕ проверены."""
    try:
        return tuple(inspect3d.read_bounds(top))
    except Exception:     # noqa: BLE001 - у сборки нет своих тел: собираем по компонентам
        if depth > 8:
            raise
    boxes = []
    with com_errors("чтение состава сборки"):
        parts = top.Parts
        items = [parts.Part(i) for i in range(int(parts.Count))]
    for raw in items:
        local = assembly_bounds(raw, depth + 1)
        boxes.append(transform_bbox(local, _origin(raw), _component_matrix(raw)))
    box = _union(boxes)
    if box is None:
        raise KompasError("в сборке нет компонентов с телами: габарит не прочитать")
    return box


def _all_right(data: dict) -> bool:
    return all(_right_angles(c["rotate"]) for c in data["components"])


def _fmt(values: Sequence[float]) -> str:
    return "(" + ", ".join(f"{float(v):g}" for v in values) + ")"


# --- чтение сохранённой сборки ----------------------------------------------------------------------------------

def _read_component(raw, folder: Path) -> dict:
    item: dict[str, Any] = {"name": "", "file": "", "in_folder": None, "origin": None, "fixed": None, "mass_g": None}
    with contextlib.suppress(Exception):
        item["name"] = str(raw.Name or "")
    with contextlib.suppress(Exception):
        item["file"] = str(raw.FileName or "")
    if item["file"]:
        try:
            path = Path(item["file"]).resolve()
            item["in_folder"] = folder in path.parents
        except (OSError, ValueError):
            item["in_folder"] = False
    with contextlib.suppress(Exception):
        item["origin"] = list(_origin(raw))
    with contextlib.suppress(Exception):
        item["fixed"] = bool(raw.Fixed)
    with contextlib.suppress(Exception):
        item["mass_g"] = float(raw.Mass)
    return item


def summarize_assembly(kompas, path) -> dict:
    """Сводка сохранённой сборки `.a3d`: масса, габарит, наименование, состав (файл, положение, фиксация).

    Открывается скрыто и только для чтения, закрывается без сохранения; чужой открытый документ не трогается
    (те же правила, что у `inspect3d.summarize`). Чтение состава (`Parts`, `FileName`) проверено на v25; масса,
    габарит, положение и фиксация компонентов на живом КОМПАС НЕ проверены: что не прочиталось, остаётся `None`.
    """
    src = Path(path).expanduser()
    if not src.is_file():
        raise KompasError(f"файл не найден: {src}")
    if inspect3d.is_open(kompas, src):
        raise inspect3d._already_open(src)
    active = inspect3d._active_document(kompas)
    doc = inspect3d._open_owned(kompas, src)
    try:
        summary = _read_assembly(kompas, src, doc)
    except BaseException:
        with contextlib.suppress(Exception):
            inspect3d._close_hidden(doc, src)
        raise
    inspect3d._close_hidden(doc, src)
    inspect3d._check_active(kompas, active, src)
    return summary


def _read_assembly(kompas, src: Path, doc) -> dict:
    with com_errors("чтение сборки"):
        top = doc.TopPart
        parts = top.Parts
        components = [_read_component(parts.Part(i), src.parent.resolve()) for i in range(int(parts.Count))]
    mass = None
    with contextlib.suppress(Exception):
        top.Update()
        mass = float(top.Mass)
    bbox = None
    with contextlib.suppress(Exception):
        bbox = list(assembly_bounds(top))
    mates = None
    with contextlib.suppress(Exception):
        mates = int(top.MateConstraints.Count)
    title = marking = ""
    with contextlib.suppress(Exception):
        title = str(top.Name or "")
    with contextlib.suppress(Exception):
        marking = str(top.Marking or "")
    return {
        "schema": 1,
        "kind": "assembly",
        "file": src.name,
        "kompas_version": list(kompas.version),
        "mass_g": mass,
        "bbox_mm": bbox,
        "props": {"title": title, "marking": marking},
        "component_count": len(components),
        "components": components,
        "mates": mates,
        "outside_folder": [c["file"] for c in components if c["in_folder"] is False],
    }
