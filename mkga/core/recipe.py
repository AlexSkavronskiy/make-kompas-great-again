"""Рецепт детали (`*.mkga.json`, `schema: 1`): разбор, проверка и вычисление выражений.

Нормативная спецификация формата: `docs/AI_AND_VERSIONS.md`, раздел 4.1; задача A02
(`docs/tasks/A02-recipe-format-and-executor.md`). Здесь только проверка и вычисление, БЕЗ КОМПАСа:

    recipe = parse(text)          # JSON -> проверенный словарь (выражения остаются строками)
    recipe = evaluate(recipe)     # все выражения заменены числами, подставлены умолчания
    text = to_text(recipe)        # стабильная запись (фиксированный порядок ключей) для сравнения версий
    result = build(recipe, kompas)  # построение: `mkga.core.recipe_build` (нужен КОМПАС)

Рецепт это обычный словарь (`Recipe` это псевдоним `dict`), а не класс: так его удобно читать из JSON,
сравнивать в различиях версий и передавать в инструменты MCP. Построение детали живёт отдельно
(`mkga.core.recipe_build`), чтобы проверка рецепта работала без COM.

Правила формата (docs/AI_AND_VERSIONS.md, п. 4.1): длины в мм, углы в градусах; `schema` равно 1;
неизвестные ключи отвергаются (а не «молча игнорируются»); не больше 200 операций, 50 фигур в эскизе,
50 параметров; |значение| не больше 10000 (для объёма предел не действует, это не длина детали);
длина выражения не больше 200 символов; `id` эскизов уникальны, ссылки `sketch` только на ранее
объявленные эскизы. Всё это проверяется ДО обращения к КОМПАСу.

Числовые поля (в том числе целые: `sides`, `face_index`, `spec_section`, компоненты `color`) принимают
как число JSON, так и строку-выражение. Числовые правила заданы один раз в `_NumberRule` и применяются
и при проверке литералов (`validate`), и при вычислении (`evaluate`), поэтому ограничения не расходятся.
Целые поля: числовой литерал обязан быть целым (как `type: integer` в JSON Schema), а выражение должно
давать целое с точностью `_INTEGER_TOL` (плавающая арифметика вроде `0.1*60` не должна мешать).

Выражения вычисляются безопасным разбором AST в `mkga.core.expr` (никакого `eval`): число или строка с
арифметикой над `params`, константа `pi` и функции `sqrt sin cos tan asin acos atan min max abs round`.
Параметры могут ссылаться друг на друга; круг в ссылках это ошибка.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence, TypeAlias

from .expr import RecipeError, number
from .edges import AXIS_NAMES, KINDS, SELECTOR_KEYS

#: Виды рёбер, которые можно выбрать селектором (в edges.KINDS есть ещё "other", но его выбирать нельзя).
_EDGE_KINDS = KINDS[:3]

#: Рецепт: обычный словарь (ключи и значения см. спецификацию формата).
Recipe: TypeAlias = dict[str, Any]

SCHEMA_VERSION = 1
MAX_OPS = 200
MAX_SHAPES = 50
MAX_PARAMS = 50
MAX_EXPRESSION_LENGTH = 200
MAX_ABS_VALUE = 10000.0
DEFAULT_VOLUME_TOL = 1e-3

PLANES = ("XOY", "XOZ", "YOZ")
AXES = ("OX", "OY", "OZ")

#: Оси эскиза на плоскостях по умолчанию: замер на КОМПАС v25 (`docs/MODEL3D.md`, раздел
#: «Оси эскиза на плоскостях по умолчанию»; те же факты в `mkga/ai/chat.py`, `_RULES`).
PLANE_AXIS_FACTS = {
    "XOY": "на XOY x эскиза это +X, y это +Y, выдавливание по +Z",
    "XOZ": "на XOZ x эскиза это +X, y это −Z, выдавливание по +Y",
    "YOZ": "на YOZ x эскиза это −Z, y это −Y, выдавливание по −X",
}
DIRECTIONS = ("normal", "reverse", "both", "middle")
SHAPES = ("circle", "line", "arc", "polyline", "rect", "polygon")
SPEC_SECTIONS = (25, 30)  # 25 «Стандартные изделия», 30 «Прочие изделия»

_TOP_ORDER = ("schema", "name", "params", "ops", "props", "expect")
_OP_ORDER = {
    "sketch": ("op", "id", "plane", "shapes"),
    "extrude": ("op", "sketch", "depth", "direction", "depth2"),
    "cut_extrude": ("op", "sketch", "depth", "direction", "depth2"),
    "revolve": ("op", "sketch", "axis", "angle", "cut"),
    "thread": ("op", "radius", "length", "start_near", "face_index"),
    "fillet": ("op", "edges", "radius"),
    "chamfer": ("op", "edges", "distance", "distance2"),
}
_SHAPE_ORDER = {
    "circle": ("x", "y", "r"),
    "line": ("x1", "y1", "x2", "y2"),
    "arc": ("cx", "cy", "r", "start_deg", "end_deg"),
    "polyline": ("points", "closed"),
    "rect": ("x", "y", "w", "h"),
    "polygon": ("sides", "cx", "cy", "circumradius", "across_flats", "angle_deg"),
}
_PROPS_ORDER = ("title", "marking", "material", "spec_section", "object_type", "color")
_EXPECT_ORDER = ("volume_mm3", "volume_tol", "bbox_mm", "bbox_tol_mm")

_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Шаблон id эскиза (как в docs/recipe.schema.json).
_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
#: Допуск проверки «выражение дало целое»: только для вычисленных значений, не для литералов.
_INTEGER_TOL = 1e-9

#: Имена, которые в выражениях заняты константой и функциями: параметром их называть нельзя.
RESERVED_NAMES = frozenset({
    "pi", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "min", "max", "abs", "round",
})

__all__ = [
    "DEFAULT_VOLUME_TOL", "MAX_ABS_VALUE", "MAX_EXPRESSION_LENGTH", "MAX_OPS", "MAX_PARAMS",
    "MAX_SHAPES", "PLANE_AXIS_FACTS", "Recipe", "RecipeError", "SCHEMA_VERSION", "build",
    "evaluate", "fix_hint", "parse", "parse_file", "resolve_params", "to_text", "validate",
]

_TYPE_NAMES = {
    dict: "объект", list: "список", str: "строка", bool: "логическое значение",
    int: "целое число", float: "число", type(None): "null",
}

_HINT_MARK = "Как исправить:"


def _near(value: float, target: float) -> bool:
    """Отношение близко к target с допуском ±2 % (как в задаче A18, п. 3)."""
    return abs(value - target) <= abs(target) * 0.02 + 1e-12


def _with_ratio(message: str, actual: float, expected: float) -> str:
    """Добавить к первому предложению отношение фактического объёма к ожидаемому."""
    if not message or "отношение" in message or not expected:
        return message
    addition = f"отношение фактического к ожидаемому {actual / expected:.4g}"
    if message.endswith(")"):
        return f"{message[:-1].rstrip()}; {addition})"
    return f"{message} ({addition})"


def _volume_hint(actual: float, expected: float) -> str:
    """Подсказка по отношению объёмов (диаметр/радиус, двойная толщина, вырез)."""
    ratio = actual / expected if expected else float("inf")
    if _near(ratio, 4.0) or _near(ratio, 0.25):
        return ("похоже, диаметр вместо радиуса (или радиус вместо диаметра): "
                "в поле r нужен радиус, для диаметра D это D/2")
    if _near(ratio, 2.0) or _near(ratio, 0.5):
        return ("выдавливание в обе стороны или двойная толщина? "
                "Проверьте direction (normal, both, middle) и глубину")
    if actual > expected:
        return ("не вырезано отверстие или паз (проверьте cut_extrude и его направление) "
                "либо завышен размер профиля")
    if actual < expected:
        return "лишний или слишком глубокий вырез либо занижен размер профиля (радиус, длина ступени)"
    return ""


def _bbox_hint(actual: Sequence[float], expected: Sequence[float],
               planes: Sequence[str], tol: float) -> str:
    """Подсказка по габариту: ориентация, сдвиг или отличающийся размер."""
    got, want = [float(v) for v in actual], [float(v) for v in expected]
    if len(got) != 6 or len(want) != 6:
        return ""
    got_dims = [got[3] - got[0], got[4] - got[1], got[5] - got[2]]
    want_dims = [want[3] - want[0], want[4] - want[1], want[5] - want[2]]

    def close(a: float, b: float) -> bool:
        return abs(a - b) <= max(float(tol), 1e-9)

    if all(close(a, b) for a, b in zip(sorted(got_dims), sorted(want_dims))):
        facts = [PLANE_AXIS_FACTS[p] for p in planes if p in PLANE_AXIS_FACTS]
        facts = "; ".join(facts or [PLANE_AXIS_FACTS[p] for p in PLANES])
        if all(close(a, b) for a, b in zip(got_dims, want_dims)):
            return f"сдвиг: размеры совпадают, деталь смещена; проверьте знаки координат эскиза ({facts})"
        return f"ориентация: размеры габарита совпадают, но оси переставлены; {facts}"
    differs = [f"{axis}: {g:g} вместо {w:g} мм"
               for axis, g, w in zip("XYZ", got_dims, want_dims) if not close(g, w)]
    if not differs:
        return ""
    return "размер отличается по осям " + ", ".join(differs)


def fix_hint(message: str, kind: str, **facts: Any) -> str:
    """Дополнить ошибку рецепта вторым предложением «Как исправить: ...», если исправление известно.

    `kind`: `volume` (`actual`, `expected`), `bbox` (`actual`, `expected`, `planes`, `tol`),
    `shape_fields` (`shape`, `allowed`), `polygon_size`. Уже дополненное сообщение возвращается как есть.
    """
    if _HINT_MARK in message:
        return message
    if kind == "volume":
        actual, expected = float(facts["actual"]), float(facts["expected"])
        message, hint = _with_ratio(message, actual, expected), _volume_hint(actual, expected)
    elif kind == "bbox":
        hint = _bbox_hint(facts["actual"], facts["expected"],
                          facts.get("planes", ()), float(facts.get("tol", 1e-3)))
    elif kind == "shape_fields":
        hint = (f"допустимые поля фигуры {facts['shape']}: "
                f"{', '.join(str(field) for field in facts['allowed'])}")
    elif kind == "polygon_size":
        hint = ("для шестигранника «под ключ» используйте across_flats (это размер ключа); "
                "circumradius — радиус описанной окружности")
    elif kind == "edge_selection":
        hint = ("по селектору не нашлось ни одного ребра: посмотрите список рёбер в ошибке "
                "и уточните селектор (kind, parallel, at, max, min, radius, index)")
    elif kind == "edge_size":
        hint = f"уменьшите {facts.get('what', 'радиус')}"
    else:
        hint = ""
    if not hint:
        return message
    separator = "" if message.endswith((".", "!", "?")) else "."
    return f"{message}{separator} {_HINT_MARK} {hint}"


# --- числовые правила: одно описание на поле, два режима (проверка и вычисление) -------------------

@dataclass(frozen=True)
class _NumberRule:
    """Допустимое числовое поле: литерал и результат выражения проверяются одинаково."""

    positive: bool = False
    maximum: float | None = None
    max_abs: float | None = MAX_ABS_VALUE
    integer: bool = False
    minimum: float | None = None
    allowed: tuple[int, ...] | None = None


_EXPR = _NumberRule()
_POSITIVE = _NumberRule(positive=True)
_ANGLE = _NumberRule(positive=True, maximum=360.0)
_DENSITY = _NumberRule(positive=True, maximum=30.0)
_VOLUME = _NumberRule(positive=True, max_abs=None)
_VOLUME_TOL = _NumberRule(positive=True, maximum=1.0, max_abs=None)
_BBOX = _NumberRule()  # координата габарита: |значение| <= 10000, как у любой длины
_BBOX_TOL = _NumberRule(positive=True, maximum=100.0, max_abs=None)
_SPEC_SECTION = _NumberRule(integer=True, allowed=SPEC_SECTIONS, max_abs=None)
_COLOR = _NumberRule(integer=True, minimum=0, maximum=255, max_abs=None)
_FACE_INDEX = _NumberRule(integer=True, minimum=0, maximum=MAX_ABS_VALUE, max_abs=None)
_SIDES = _NumberRule(integer=True, minimum=3, maximum=MAX_ABS_VALUE, max_abs=None)

_OP_NUMBER_RULES = {
    "sketch": {},
    "extrude": {"depth": _POSITIVE, "depth2": _POSITIVE},
    "cut_extrude": {"depth": _POSITIVE, "depth2": _POSITIVE},
    "revolve": {"angle": _ANGLE},
    "thread": {"radius": _POSITIVE, "length": _POSITIVE, "face_index": _FACE_INDEX},
    "fillet": {"radius": _POSITIVE},
    "chamfer": {"distance": _POSITIVE, "distance2": _POSITIVE},
}
_OP_REQUIRED_NUMBERS = {
    "extrude": ("depth",),
    "thread": ("radius",),
    "fillet": ("radius",),
    "chamfer": ("distance",),
}
_SHAPE_NUMBER_RULES = {
    "circle": {"x": _EXPR, "y": _EXPR, "r": _POSITIVE},
    "line": {"x1": _EXPR, "y1": _EXPR, "x2": _EXPR, "y2": _EXPR},
    "arc": {"cx": _EXPR, "cy": _EXPR, "r": _POSITIVE,
            "start_deg": _EXPR, "end_deg": _EXPR},
    "polyline": {},
    "rect": {"x": _EXPR, "y": _EXPR, "w": _POSITIVE, "h": _POSITIVE},
    "polygon": {"sides": _SIDES, "cx": _EXPR, "cy": _EXPR,
                "circumradius": _POSITIVE, "across_flats": _POSITIVE, "angle_deg": _EXPR},
}
_SHAPE_REQUIRED_NUMBERS = {
    "circle": ("x", "y", "r"),
    "line": ("x1", "y1", "x2", "y2"),
    "arc": ("cx", "cy", "r", "start_deg", "end_deg"),
    "polyline": (),
    "rect": ("x", "y", "w", "h"),
    "polygon": ("sides",),
}


# --- мелкие помощники проверки -------------------------------------------------------------------

def _type_name(value: Any) -> str:
    return _TYPE_NAMES.get(type(value), type(value).__name__)


def _require_field(body: Mapping[str, Any], key: str, where: str) -> Any:
    if key not in body:
        raise RecipeError(f"{where}: нет обязательного поля {key}")
    return body[key]


def _require_object(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise RecipeError(f"{where}: ожидается объект JSON, получено {_type_name(value)}")
    return value


def _require_text(value: Any, where: str, *, max_length: int = 500, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise RecipeError(f"{where}: ожидается строка, получено {_type_name(value)}")
    if not allow_empty and not value.strip():
        raise RecipeError(f"{where}: пустая строка недопустима")
    if len(value) > max_length:
        raise RecipeError(f"{where}: строка длиннее {max_length} символов")
    return value


def _checked_number(result: float, where: str, rule: _NumberRule, *, computed: bool = False) -> float | int:
    """Проверить уже полученное число по правилу поля (общая часть литералов и выражений).

    `computed=True` значит, что число пришло из выражения: его целость проверяется с допуском
    `_INTEGER_TOL`. Литерал (как в JSON Schema `type: integer`) должен быть целым точно.
    """
    if not math.isfinite(result):
        raise RecipeError(f"{where}: число должно быть конечным")
    if rule.max_abs is not None and abs(result) > rule.max_abs:
        raise RecipeError(f"{where}: значение по модулю больше допустимого {rule.max_abs:g}")
    if rule.positive and result <= 0:
        raise RecipeError(f"{where}: значение должно быть больше нуля, получено {result:g}")
    if rule.maximum is not None and result > rule.maximum:
        raise RecipeError(f"{where}: значение больше допустимого {rule.maximum:g}")
    if rule.integer:
        if computed:
            rounded = int(round(result))
            if abs(result - rounded) > _INTEGER_TOL:
                raise RecipeError(f"{where}: ожидается целое число, получено {result!r}")
        elif not float(result).is_integer():
            raise RecipeError(f"{where}: ожидается целое число, получено {result!r}")
        else:
            rounded = int(result)
        result = rounded
    if rule.minimum is not None and result < rule.minimum:
        raise RecipeError(f"{where}: значение {result:g} меньше {rule.minimum:g}")
    if rule.allowed is not None and result not in rule.allowed:
        raise RecipeError(f"{where}: значение {result!r}, допустимы "
                          f"{', '.join(str(item) for item in rule.allowed)}")
    return result


def _numeric(value: Any, where: str, rule: _NumberRule = _EXPR,
             params: Mapping[str, float] | None = None) -> Any:
    """Проверить числовое поле; при `params` вычислить выражение и вернуть число.

    Без `params` (режим `validate`) строка-выражение только проверяется по длине и остаётся строкой:
    её значение зависит от параметров и будет проверено при `evaluate`. Литерал проверяется сразу.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise RecipeError(f"{where}: ожидается число или выражение, получено {_type_name(value)}")

    if isinstance(value, str):
        if not value.strip():
            raise RecipeError(f"{where}: пустое выражение")
        if len(value) > MAX_EXPRESSION_LENGTH:
            raise RecipeError(f"{where}: выражение длиннее {MAX_EXPRESSION_LENGTH} символов")
        if params is None:
            return value

    if isinstance(value, str):
        try:
            result = float(number(value, params))
        except RecipeError as exc:
            raise RecipeError(f"{where}: {exc}") from exc
        except Exception as exc:  # неожиданная ошибка вычислителя не должна уходить из слоя рецепта
            raise RecipeError(f"{where}: не удалось вычислить {value!r}: {exc}") from exc
    else:
        try:
            result = float(value)
        except (OverflowError, ValueError):
            raise RecipeError(f"{where}: слишком большое число") from None

    checked = _checked_number(result, where, rule, computed=isinstance(value, str))
    return checked if params is not None else value


def _numbers(body: Mapping[str, Any], where: str, rules: Mapping[str, _NumberRule],
             params: Mapping[str, float] | None = None,
             required: Sequence[str] = ()) -> dict[str, Any]:
    """Проверить (и при `params` вычислить) числовые поля по общим правилам."""
    for key in required:
        _require_field(body, key, where)
    return {key: _numeric(body[key], f"{where}: {key}", rule, params)
            for key, rule in rules.items() if key in body}


# --- проверка структуры (без вычисления выражений) -----------------------------------------------

def validate(recipe: Recipe) -> Recipe:
    """Проверить структуру рецепта: схема, ключи, типы, лимиты, имена и ссылки.

    Выражения не вычисляются (для этого `evaluate`): проверяется только их форма и длина. Возвращает
    тот же рецепт, чтобы вызов можно было писать в одну строку.
    """
    try:
        _validate(recipe)
    except RecursionError:
        raise RecipeError("рецепт слишком глубоко вложен") from None
    return recipe


def _validate(recipe: Recipe) -> None:
    if not isinstance(recipe, dict):
        raise RecipeError(f"рецепт должен быть объектом JSON, получено {_type_name(recipe)}")
    unknown = [key for key in recipe if key not in _TOP_ORDER]
    if unknown:
        raise RecipeError(f"неизвестные ключи рецепта: {', '.join(map(str, unknown))}")

    schema = _require_field(recipe, "schema", "рецепт")
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise RecipeError(f"schema: ожидается целое число {SCHEMA_VERSION}, получено {schema!r}")
    if schema != SCHEMA_VERSION:
        raise RecipeError(f"версия схемы {schema} не поддерживается (поддерживается {SCHEMA_VERSION})")

    if "name" in recipe:
        _require_text(recipe["name"], "name", max_length=200, allow_empty=False)

    _validate_params(recipe.get("params", {}))

    ops = recipe.get("ops")
    if ops is None:
        raise RecipeError("нет поля ops (список операций)")
    if not isinstance(ops, list):
        raise RecipeError(f"ops: ожидается список операций, получено {_type_name(ops)}")
    if not ops:
        raise RecipeError("рецепт пуст: в ops нет ни одной операции")
    if len(ops) > MAX_OPS:
        raise RecipeError(f"операций {len(ops)}, допустимо не больше {MAX_OPS}")

    declared: set[str] = set()
    bodies = 0  # сколько операций уже добавили материал (основание, приклеивание, вращение)
    for index, op in enumerate(ops, 1):
        bodies += _validate_op(op, index, declared, bodies)

    if "props" in recipe:
        _validate_props(recipe["props"])
    if "expect" in recipe:
        _validate_expect(recipe["expect"])


def _validate_params(params: Any) -> None:
    if not isinstance(params, dict):
        raise RecipeError(f"params: ожидается объект «имя: число или выражение», получено {_type_name(params)}")
    if len(params) > MAX_PARAMS:
        raise RecipeError(f"параметров {len(params)}, допустимо не больше {MAX_PARAMS}")
    for name, value in params.items():
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or len(name) > 50:
            raise RecipeError(f"параметр {name!r}: имя должно быть латинским идентификатором "
                              f"(буквы, цифры, подчёркивание; не длиннее 50 символов)")
        if name in RESERVED_NAMES:
            raise RecipeError(f"параметр {name!r}: это имя занято константой или функцией выражений")
        _numeric(value, f"параметр {name}", _EXPR)


def _validate_op(op: Any, index: int, declared: set[str], bodies: int) -> int:
    """Проверить операцию. Возвращает, насколько она увеличивает число тел детали (0 или 1)."""
    where = f"операция {index}"
    op = _require_object(op, where)
    kind = op.get("op")
    if not isinstance(kind, str):
        raise RecipeError(f"{where}: нет поля op (или это не строка)")
    if kind not in _OP_ORDER:
        raise RecipeError(f"{where}: неизвестная операция {kind!r} (допустимы {', '.join(_OP_ORDER)})")
    where = f"операция {index} ({kind})"
    unknown = [key for key in op if key not in _OP_ORDER[kind]]
    if unknown:
        raise RecipeError(f"{where}: неизвестные поля {', '.join(map(str, unknown))}")

    rules = _OP_NUMBER_RULES[kind]
    required = _OP_REQUIRED_NUMBERS.get(kind, ())

    if kind == "sketch":
        sketch_id = _require_field(op, "id", where)
        if not isinstance(sketch_id, str) or not _ID_RE.fullmatch(sketch_id):
            raise RecipeError(f"{where}: id эскиза {sketch_id!r} должен быть латинским идентификатором "
                              f"(буквы, цифры, подчёркивание; не длиннее 64 символов)")
        if sketch_id in declared:
            raise RecipeError(f"{where}: id эскиза {sketch_id!r} уже занят")
        declared.add(sketch_id)
        plane = _require_field(op, "plane", where)
        if not isinstance(plane, str) or plane not in PLANES:
            raise RecipeError(f"{where}: плоскость {plane!r}, допустимы {', '.join(PLANES)}")
        _validate_shapes(_require_field(op, "shapes", where), f"{where}: shapes")
        return 0

    if kind in ("extrude", "cut_extrude"):
        _check_sketch_ref(op, where, declared)
        _numbers(op, where, rules, required=required)
        _check_direction(op, where)
        if kind == "extrude":
            return 1
        _require_body(bodies, where, "вырезать")
        return 0

    if kind == "revolve":
        _check_sketch_ref(op, where, declared)
        _numbers(op, where, rules, required=required)
        if "axis" in op:
            axis = op["axis"]
            if not isinstance(axis, str) or axis not in AXES:
                raise RecipeError(f"{where}: ось {axis!r}, допустимы {', '.join(AXES)}")
        cut = op.get("cut", False)
        if not isinstance(cut, bool):
            raise RecipeError(f"{where}: cut должно быть true или false, получено {_type_name(cut)}")
        if cut:
            _require_body(bodies, where, "вырезать вращением")
            return 0
        return 1

    if kind in ("fillet", "chamfer"):
        _validate_selector(_require_field(op, "edges", where), f"{where}: edges")
        _numbers(op, where, rules, required=required)
        _require_body(bodies, where, "скруглить" if kind == "fillet" else "снять фаску")
        return 0

    # kind == "thread"
    _numbers(op, where, rules, required=required)
    if "start_near" in op:
        start = op["start_near"]
        if not isinstance(start, (list, tuple)) or len(start) != 3:
            raise RecipeError(f"{where}: start_near должен быть списком из трёх чисел [x, y, z]")
        for axis_index, value in enumerate(start):
            _numeric(value, f"{where}: start_near[{axis_index}]", _EXPR)
    _require_body(bodies, where, "нарезать резьбу")
    return 0


def _require_body(bodies: int, where: str, what: str) -> None:
    if bodies == 0:
        raise RecipeError(f"{where}: {what} не из чего: раньше нет операции, добавляющей материал")


def _check_sketch_ref(op: Mapping[str, Any], where: str, declared: set[str]) -> None:
    ref = _require_field(op, "sketch", where)
    if not isinstance(ref, str):
        raise RecipeError(f"{where}: sketch должен быть строкой (id эскиза), получено {_type_name(ref)}")
    if ref not in declared:
        raise RecipeError(f"{where}: ссылка на эскиз {ref!r}, который не объявлен раньше")


def _validate_selector(selector: Any, where: str) -> None:
    """Селектор рёбер (поле `edges` у fillet и chamfer): ключи, значения и выражения по edges.SELECTOR_KEYS."""
    selector = _require_object(selector, where)
    unknown = [key for key in selector if key not in SELECTOR_KEYS]
    if unknown:
        raise RecipeError(f"{where}: неизвестные поля селектора {', '.join(map(str, unknown))} "
                          f"(допустимы {', '.join(SELECTOR_KEYS)})")
    if "kind" in selector:
        kind = selector["kind"]
        if not isinstance(kind, str) or kind not in _EDGE_KINDS:
            raise RecipeError(f"{where}: kind {kind!r}, допустимы {', '.join(_EDGE_KINDS)}")
    for key in ("parallel", "max", "min"):
        if key in selector:
            axis = selector[key]
            if not isinstance(axis, str) or axis not in AXIS_NAMES:
                raise RecipeError(f"{where}: {key} {axis!r}, допустимы {', '.join(AXIS_NAMES)}")
    if "radius" in selector:
        _numeric(selector["radius"], f"{where}: radius", _POSITIVE)
    if "at" in selector:
        at = _require_object(selector["at"], f"{where}: at")
        if not at:
            raise RecipeError(f"{where}: at не должен быть пустым (нужно вида {{\"z\": 20}})")
        for name, value in at.items():
            if name not in AXIS_NAMES:
                raise RecipeError(f"{where}: at: ось {name!r}, допустимы {', '.join(AXIS_NAMES)}")
            _numeric(value, f"{where}: at.{name}", _EXPR)
    if "index" in selector:
        index = selector["index"]
        if not isinstance(index, (list, tuple)) or not index:
            raise RecipeError(f"{where}: index должен быть непустым списком номеров рёбер")
        for position, value in enumerate(index):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RecipeError(f"{where}: index[{position}] должен быть неотрицательным целым числом, "
                                  f"получено {value!r}")


def _check_direction(op: Mapping[str, Any], where: str) -> None:
    if "direction" in op:
        direction = op["direction"]
        if not isinstance(direction, str) or direction not in DIRECTIONS:
            raise RecipeError(f"{where}: направление {direction!r}, допустимы {', '.join(DIRECTIONS)}")


def _validate_shapes(shapes: Any, where: str) -> None:
    if not isinstance(shapes, list):
        raise RecipeError(f"{where}: ожидается список фигур, получено {_type_name(shapes)}")
    if not shapes:
        raise RecipeError(f"{where}: эскиз пуст (нет ни одной фигуры)")
    if len(shapes) > MAX_SHAPES:
        raise RecipeError(f"{where}: фигур {len(shapes)}, допустимо не больше {MAX_SHAPES}")
    for index, shape in enumerate(shapes, 1):
        _validate_shape(shape, f"{where}, фигура {index}")


def _validate_shape(shape: Any, where: str) -> None:
    shape = _require_object(shape, where)
    if len(shape) != 1:
        raise RecipeError(f"{where}: ожидается ровно один ключ фигуры ({', '.join(SHAPES)}), "
                          f"получено {sorted(map(str, shape))}")
    kind, body = next(iter(shape.items()))
    if not isinstance(kind, str) or kind not in _SHAPE_ORDER:
        raise RecipeError(f"{where}: неизвестная фигура {kind!r} (допустимы {', '.join(SHAPES)})")
    where = f"{where} ({kind})"
    body = _require_object(body, where)
    unknown = [key for key in body if key not in _SHAPE_ORDER[kind]]
    if unknown:
        message = f"{where}: неизвестные поля {', '.join(map(str, unknown))}"
        raise RecipeError(fix_hint(message, "shape_fields", shape=kind,
                                   allowed=_SHAPE_ORDER[kind]))

    if kind == "polyline":
        closed = body.get("closed", True)
        if not isinstance(closed, bool):
            raise RecipeError(f"{where}: closed должно быть true или false, получено {_type_name(closed)}")
        points = _require_field(body, "points", where)
        if not isinstance(points, (list, tuple)):
            raise RecipeError(f"{where}: points должен быть списком точек [[x, y], ...]")
        minimum = 3 if closed else 2
        if len(points) < minimum:
            raise RecipeError(f"{where}: в ломаной меньше {minimum} точек (замкнутая ломаная требует три)")
        for point_index, point in enumerate(points, 1):
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise RecipeError(f"{where}: точка {point_index} должна быть парой [x, y]")
            for axis_index, value in enumerate(point):
                _numeric(value, f"{where}: точка {point_index}[{axis_index}]", _EXPR)
        return

    if kind == "polygon":
        sizes = [key for key in ("circumradius", "across_flats") if key in body]
        if len(sizes) != 1:
            message = (f"{where}: задайте ровно одно из circumradius и across_flats "
                       f"(сейчас: {', '.join(sizes) or 'ни одного'})")
            raise RecipeError(fix_hint(message, "polygon_size"))

    values = _numbers(body, where, _SHAPE_NUMBER_RULES[kind],
                      required=_SHAPE_REQUIRED_NUMBERS[kind])

    if kind == "line":
        if all(not isinstance(value, str) for value in values.values()):
            if (float(values["x1"]), float(values["y1"])) == (float(values["x2"]), float(values["y2"])):
                raise RecipeError(f"{where}: отрезок нулевой длины")
    elif kind == "arc":
        start, end = values["start_deg"], values["end_deg"]
        if not isinstance(start, str) and not isinstance(end, str) and float(start) == float(end):
            raise RecipeError(f"{where}: начальный и конечный углы дуги совпадают")


def _validate_props(props: Any) -> None:
    props = _require_object(props, "props")
    unknown = [key for key in props if key not in _PROPS_ORDER]
    if unknown:
        raise RecipeError(f"props: неизвестные ключи {', '.join(map(str, unknown))}")
    if "title" in props:
        _require_text(props["title"], "props.title", max_length=200, allow_empty=False)
    if "marking" in props:
        _require_text(props["marking"], "props.marking", max_length=100)
    if "material" in props:
        material = _require_object(props["material"], "props.material")
        unknown = [key for key in material if key not in ("name", "density_g_cm3")]
        if unknown:
            raise RecipeError(f"props.material: неизвестные ключи {', '.join(map(str, unknown))}")
        _require_text(_require_field(material, "name", "props.material"), "props.material.name",
                      max_length=200, allow_empty=False)
        _numbers(material, "props.material", {"density_g_cm3": _DENSITY},
                 required=("density_g_cm3",))
    _numbers(props, "props", {"spec_section": _SPEC_SECTION})
    if "object_type" in props:
        _require_text(props["object_type"], "props.object_type", max_length=100, allow_empty=False)
    if "color" in props:
        color = props["color"]
        if not isinstance(color, (list, tuple)) or len(color) != 3:
            raise RecipeError("props.color: ожидается список из трёх чисел [r, g, b]")
        for index, component in enumerate(color):
            _numeric(component, f"props.color[{index}]", _COLOR)


def _validate_expect(expect: Any) -> None:
    expect = _require_object(expect, "expect")
    unknown = [key for key in expect if key not in _EXPECT_ORDER]
    if unknown:
        raise RecipeError(f"expect: неизвестные ключи {', '.join(map(str, unknown))}")
    if "volume_mm3" not in expect and "bbox_mm" not in expect:
        raise RecipeError("expect: нужен volume_mm3 или bbox_mm (иначе проверять нечего)")
    _numbers(expect, "expect", {"volume_mm3": _VOLUME, "volume_tol": _VOLUME_TOL,
                                "bbox_tol_mm": _BBOX_TOL})
    if "bbox_mm" in expect:
        bbox = expect["bbox_mm"]
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 6:
            raise RecipeError("expect.bbox_mm: ожидается список из шести чисел [x1, y1, z1, x2, y2, z2]")
        for axis_index, value in enumerate(bbox):
            _numeric(value, f"expect.bbox_mm[{axis_index}]", _BBOX)


# --- вычисление: выражения становятся числами -----------------------------------------------------

def resolve_params(params: Mapping[str, Any]) -> dict[str, float]:
    """Вычислить параметры рецепта: числа остаются числами, выражения считаются над другими параметрами.

    Параметр может ссылаться на параметр, объявленный позже (порядок не важен), но ссылки не должны
    образовывать круг: тогда `RecipeError` с именами виновных параметров.
    """
    resolved: dict[str, float] = {}
    pending = dict(params)
    while pending:
        progressed = False
        errors: dict[str, RecipeError] = {}
        for name in list(pending):
            try:
                resolved[name] = _numeric(pending[name], f"параметр {name}", _EXPR, resolved)
            except RecipeError as exc:
                errors[name] = exc
                continue
            del pending[name]
            progressed = True
        if not progressed:
            names = ", ".join(sorted(pending))
            reason = next(iter(errors.values()))
            raise RecipeError(f"параметры {names}: ссылка по кругу или на неизвестное имя ({reason})")
    return resolved


def evaluate(recipe: Recipe) -> Recipe:
    """Вычислить рецепт: все выражения заменены числами, подставлены умолчания формата.

    Проверка (`validate`), вычисление параметров и полей идёт ДО КОМПАСа. Возвращается новый словарь,
    исходный рецепт не меняется.
    """
    validate(recipe)
    params = resolve_params(recipe.get("params", {}))
    ops: list[dict[str, Any]] = []
    bodies = 0
    for index, op in enumerate(recipe["ops"], 1):
        evaluated, bodies = _evaluate_op(op, index, params, bodies)
        ops.append(evaluated)

    result: Recipe = {"schema": SCHEMA_VERSION}
    if "name" in recipe:
        result["name"] = recipe["name"]
    result["params"] = params
    result["ops"] = ops
    if "props" in recipe:
        result["props"] = _evaluate_props(recipe["props"], params)
    if "expect" in recipe:
        result["expect"] = _evaluate_expect(recipe["expect"], params)
    return result


def _evaluate_op(op: Mapping[str, Any], index: int, params: Mapping[str, float],
                 bodies: int) -> tuple[dict[str, Any], int]:
    kind = op["op"]
    where = f"операция {index} ({kind})"
    out: dict[str, Any] = {"op": kind}
    rules = _OP_NUMBER_RULES[kind]
    required = _OP_REQUIRED_NUMBERS.get(kind, ())

    if kind == "sketch":
        out["id"] = op["id"]
        out["plane"] = op["plane"]
        out["shapes"] = [_evaluate_shape(shape, f"{where}, фигура {shape_index}", params)
                         for shape_index, shape in enumerate(op["shapes"], 1)]
        return out, bodies

    numbers = _numbers(op, where, rules, params, required=required)

    if kind in ("extrude", "cut_extrude"):
        out["sketch"] = op["sketch"]
        if "depth" in numbers:
            out["depth"] = numbers["depth"]
        out["direction"] = op.get("direction", "normal")
        if "depth2" in numbers:
            out["depth2"] = numbers["depth2"]
        if kind == "extrude":
            return out, bodies + 1
        _require_body(bodies, where, "вырезать")
        return out, bodies

    if kind == "revolve":
        out["sketch"] = op["sketch"]
        out["axis"] = op.get("axis", "OY")
        out["angle"] = numbers.get("angle", _numeric(360, f"{where}: angle", _ANGLE, params))
        out["cut"] = cut = bool(op.get("cut", False))
        if cut:
            _require_body(bodies, where, "вырезать вращением")
            return out, bodies
        return out, bodies + 1

    if kind in ("fillet", "chamfer"):
        out["edges"] = _evaluate_selector(op["edges"], f"{where}: edges", params)
        if kind == "fillet":
            out["radius"] = numbers["radius"]
        else:
            out["distance"] = numbers["distance"]
            if "distance2" in numbers:
                out["distance2"] = numbers["distance2"]
        _require_body(bodies, where, "скруглить" if kind == "fillet" else "снять фаску")
        return out, bodies

    # kind == "thread"
    out["radius"] = numbers["radius"]
    if "length" in numbers:
        out["length"] = numbers["length"]
    if "start_near" in op:
        out["start_near"] = [_numeric(value, f"{where}: start_near[{axis_index}]", _EXPR, params)
                             for axis_index, value in enumerate(op["start_near"])]
    out["face_index"] = numbers.get("face_index",
                                    _numeric(0, f"{where}: face_index", _FACE_INDEX, params))
    _require_body(bodies, where, "нарезать резьбу")
    return out, bodies


def _evaluate_shape(shape: Mapping[str, Any], where: str, params: Mapping[str, float]) -> dict[str, Any]:
    kind, body = next(iter(shape.items()))
    rules = _SHAPE_NUMBER_RULES[kind]
    required = _SHAPE_REQUIRED_NUMBERS[kind]

    if kind == "polyline":
        points = [[_numeric(point[0], f"{where}: точка {i}[0]", _EXPR, params),
                   _numeric(point[1], f"{where}: точка {i}[1]", _EXPR, params)]
                  for i, point in enumerate(body["points"], 1)]
        return {"polyline": {"points": points, "closed": bool(body.get("closed", True))}}

    numbers = _numbers(body, where, rules, params, required=required)

    if kind == "circle":
        return {"circle": {"x": numbers["x"], "y": numbers["y"], "r": numbers["r"]}}
    if kind == "line":
        if (numbers["x1"], numbers["y1"]) == (numbers["x2"], numbers["y2"]):
            raise RecipeError(f"{where}: отрезок нулевой длины")
        return {"line": numbers}
    if kind == "arc":
        if numbers["start_deg"] == numbers["end_deg"]:
            raise RecipeError(f"{where}: начальный и конечный углы дуги совпадают")
        return {"arc": numbers}
    if kind == "rect":
        return {"rect": {"x": numbers["x"], "y": numbers["y"],
                         "w": numbers["w"], "h": numbers["h"]}}

    # kind == "polygon"
    size_key = "circumradius" if "circumradius" in body else "across_flats"
    out = {"sides": numbers["sides"],
           "cx": numbers.get("cx", _numeric(0, f"{where}: cx", _EXPR, params)),
           "cy": numbers.get("cy", _numeric(0, f"{where}: cy", _EXPR, params)),
           size_key: numbers[size_key],
           "angle_deg": numbers.get("angle_deg",
                                    _numeric(0, f"{where}: angle_deg", _EXPR, params))}
    return {"polygon": out}


def _evaluate_selector(selector: Mapping[str, Any], where: str,
                       params: Mapping[str, float]) -> dict[str, Any]:
    """Вычислить выражения селектора рёбер (radius и координаты at) и вернуть новый словарь."""
    out: dict[str, Any] = {}
    for key in SELECTOR_KEYS:
        if key not in selector:
            continue
        value = selector[key]
        if key == "radius":
            out[key] = _numeric(value, f"{where}: radius", _POSITIVE, params)
        elif key == "at":
            out[key] = {name: _numeric(v, f"{where}: at.{name}", _EXPR, params)
                        for name, v in value.items()}
        elif key == "index":
            out[key] = list(value)
        else:
            out[key] = value
    return out


def _evaluate_props(props: Mapping[str, Any], params: Mapping[str, float]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "title" in props:
        out["title"] = props["title"]
    if "marking" in props:
        out["marking"] = props["marking"]
    if "material" in props:
        material = props["material"]
        out["material"] = {
            "name": material["name"],
            "density_g_cm3": _numeric(material["density_g_cm3"],
                                      "props.material.density_g_cm3", _DENSITY, params),
        }
    if "spec_section" in props:
        out["spec_section"] = _numeric(props["spec_section"], "props.spec_section",
                                       _SPEC_SECTION, params)
    if "object_type" in props:
        out["object_type"] = props["object_type"]
    if "color" in props:
        out["color"] = [_numeric(component, f"props.color[{index}]", _COLOR, params)
                        for index, component in enumerate(props["color"])]
    return out


def _evaluate_expect(expect: Mapping[str, Any], params: Mapping[str, float]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "volume_mm3" in expect:
        out["volume_mm3"] = _numeric(expect["volume_mm3"], "expect.volume_mm3", _VOLUME, params)
    if "volume_tol" in expect:
        out["volume_tol"] = _numeric(expect["volume_tol"], "expect.volume_tol", _VOLUME_TOL, params)
    if "bbox_mm" in expect:
        bbox = [_numeric(value, f"expect.bbox_mm[{axis_index}]", _BBOX, params)
                for axis_index, value in enumerate(expect["bbox_mm"])]
        if bbox[0] > bbox[3] or bbox[1] > bbox[4] or bbox[2] > bbox[5]:
            raise RecipeError("expect.bbox_mm: начало габарита больше конца "
                              "(ожидается [x1, y1, z1, x2, y2, z2], где x1 <= x2 и так далее)")
        out["bbox_mm"] = bbox
    if "bbox_tol_mm" in expect:
        out["bbox_tol_mm"] = _numeric(expect["bbox_tol_mm"], "expect.bbox_tol_mm",
                                      _BBOX_TOL, params)
    return out


# --- разбор текста ---------------------------------------------------------------------------------

def parse(text: str) -> Recipe:
    """Разобрать и проверить рецепт из текста JSON (`schema: 1`). КОМПАС не нужен.

    Выражения не вычисляются: результат это проверенный рецепт с теми же значениями. NaN, Infinity и
    повторяющиеся ключи JSON отвергаются, чтобы рецепт нельзя было прочитать двумя способами.
    """
    if not isinstance(text, str):
        raise RecipeError(f"рецепт должен быть текстом JSON, получено {_type_name(text)}")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except RecipeError:
        raise
    except json.JSONDecodeError as exc:
        raise RecipeError(f"неверный JSON: строка {exc.lineno}, столбец {exc.colno}: {exc.msg}") from exc
    except RecursionError:
        raise RecipeError("JSON слишком глубоко вложен") from None
    return validate(data)


def parse_file(path: str | Path) -> Recipe:
    """Прочитать и проверить рецепт из файла UTF-8. Только чтение, на диск ничего не пишется."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RecipeError(f"не удалось прочитать рецепт {path}: {exc}") from exc
    return parse(text)


def _no_duplicate_keys(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RecipeError(f"повторяющийся ключ JSON: {key!r}")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise RecipeError(f"недопустимое число JSON: {name} (нужно обычное конечное число)")


# --- стабильная запись -----------------------------------------------------------------------------

def to_text(recipe: Recipe) -> str:
    """Стабильная запись рецепта: ключи в фиксированном порядке, отступ 2, UTF-8. Для сравнения версий.

    Выражения не вычисляются: `to_text(parse(text))` даёт одну и ту же строку для одного и того же
    рецепта, поэтому различия версий читаются построчно. Перед записью рецепт проверяется: неверный
    (в том числе слишком глубокий) рецепт даёт `RecipeError`, а не `KeyError`/`TypeError`.
    """
    validate(recipe)
    data = _canonical(recipe)
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise RecipeError(f"рецепт нельзя записать как JSON: {exc}") from exc
    return text + "\n"


def _ordered(data: Mapping[str, Any], order: Iterable[str], where: str) -> dict[str, Any]:
    unknown = [key for key in data if key not in order]
    if unknown:
        raise RecipeError(f"{where}: неизвестные ключи {', '.join(map(str, unknown))}")
    return {key: data[key] for key in order if key in data}


def _canonical(recipe: Recipe) -> dict[str, Any]:
    out: dict[str, Any] = {"schema": recipe["schema"]}
    if "name" in recipe:
        out["name"] = recipe["name"]

    params = recipe.get("params", {})
    out["params"] = {name: params[name] for name in sorted(params, key=str)}

    out["ops"] = [_canonical_op(op, index) for index, op in enumerate(recipe["ops"], 1)]

    if "props" in recipe:
        props = recipe["props"]
        ordered_props = _ordered(props, _PROPS_ORDER, "props")
        if "material" in props:
            ordered_props["material"] = _ordered(props["material"], ("name", "density_g_cm3"),
                                                 "props.material")
        out["props"] = ordered_props
    if "expect" in recipe:
        out["expect"] = _ordered(recipe["expect"], _EXPECT_ORDER, "expect")
    return out


def _canonical_op(op: Any, index: int) -> dict[str, Any]:
    where = f"операция {index}"
    op = _require_object(op, where)
    kind = op.get("op")
    if not isinstance(kind, str) or kind not in _OP_ORDER:
        raise RecipeError(f"{where}: неизвестная операция {kind!r}")
    ordered = _ordered(op, _OP_ORDER[kind], f"{where} ({kind})")
    if kind == "sketch":
        ordered["shapes"] = [_canonical_shape(shape, f"{where}, фигура {shape_index}")
                             for shape_index, shape in enumerate(ordered["shapes"], 1)]
    if kind in ("fillet", "chamfer"):
        ordered["edges"] = _ordered(ordered["edges"], SELECTOR_KEYS, f"{where} ({kind}): edges")
    return ordered


def _canonical_shape(shape: Any, where: str) -> dict[str, Any]:
    shape = _require_object(shape, where)
    if len(shape) != 1:
        raise RecipeError(f"{where}: ожидается ровно один ключ фигуры ({', '.join(SHAPES)})")
    kind, body = next(iter(shape.items()))
    if not isinstance(kind, str) or kind not in _SHAPE_ORDER:
        raise RecipeError(f"{where}: неизвестная фигура {kind!r}")
    return {kind: _ordered(_require_object(body, f"{where} ({kind})"), _SHAPE_ORDER[kind],
                           f"{where} ({kind})")}


# --- построение (живёт в recipe_build: нужен КОМПАС) ----------------------------------------------

def __getattr__(name: str):
    """`build` реэкспортируется из `mkga.core.recipe_build` лениво, чтобы проверка рецепта не тянула COM."""
    if name == "build":
        from .recipe_build import build
        globals()["build"] = build
        return build
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
