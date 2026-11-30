"""Безопасный вычислитель числовых выражений рецепта детали (см. docs/AI_AND_VERSIONS.md, п. 4.1).

В рецепте вместо числа можно писать строку с арифметикой над параметрами: ``"D/2"``,
``"sqrt(2)*L"``, ``"sin(30)"``. Выражение разбирается ``ast.parse(mode="eval")`` и вычисляется
обходом белого списка узлов: никакого ``eval``/``exec``, никаких builtins, никаких атрибутов.
Рецепт может написать ИИ, поэтому выражение не видит ничего, кроме ``params`` и константы ``pi``,
и не может вызвать ничего, кроме перечисленных ниже функций.

    >>> number("D/2", {"D": 20})
    10.0
    >>> number(5, {})
    5.0
    >>> number("sqrt(16)+round(2.6)", {})
    7.0

Единицы: мм и градусы (тригонометрия принимает и возвращает градусы). Результат всегда конечное
число ``float``. Предел |значение| <= 10000 мм проверяет вызывающий (mkga.core.recipe): объём
и площадь законно бывают больше, а длина, радиус и глубина — нет.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Mapping
from typing import Any

#: Предельная длина строки выражения в символах (проверяется до обрезки пробелов по краям).
MAX_EXPRESSION_LEN = 200

#: Имена функций, доступных в выражении (все остальные вызовы запрещены).
FUNCTIONS: tuple[str, ...] = (
    "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "min", "max", "abs", "round",
)

#: Имя константы, доступной в выражении помимо параметров.
PI_NAME = "pi"

#: Разрешённые бинарные операции, кроме деления и степени (у них своя обработка).
_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}


class RecipeError(ValueError):
    """Рецепт неверен: выражение не разбирается, выходит за пределы дозволенного или не вычисляется."""


def number(value: Any, params: Mapping[str, Any] | None = None) -> float:
    """Число из поля рецепта: готовое число или строка-выражение над ``params``.

    Принимает int/float (не bool) либо строку с арифметикой. Возвращает конечное число ``float``
    или бросает :class:`RecipeError` с понятным текстом. Значения ``params`` тоже проверяются:
    они могут быть числами или выражениями, ссылающимися на другие параметры (циклы запрещены).
    """
    if params is None:
        params = {}
    elif not isinstance(params, Mapping):
        raise RecipeError(f"параметры рецепта должны быть словарём, получено {type(params).__name__}")
    if isinstance(value, str):
        return _Evaluator(params).evaluate(value)
    return _as_number(value, "значение")


class _Evaluator:
    """Обход AST с общими на один вызов ``number`` параметрами и кэшем уже вычисленных имён."""

    def __init__(self, params: Mapping[str, Any]) -> None:
        self.params = params
        self.cache: dict[str, float] = {}

    def evaluate(self, text: str) -> float:
        return self._text(text, ())

    def _text(self, text: str, stack: tuple[str, ...]) -> float:
        if len(text) > MAX_EXPRESSION_LEN:
            raise RecipeError(
                f"выражение длиннее {MAX_EXPRESSION_LEN} символов ({len(text)}): {text[:40]}…"
            )
        expr = text.strip()
        if not expr:
            raise RecipeError("пустое выражение: ожидалось число")
        try:
            tree = ast.parse(expr, mode="eval")
        except (SyntaxError, ValueError):
            raise RecipeError(f"выражение не разбирается: {expr}") from None
        return self._eval(tree.body, stack)

    def _eval(self, node: ast.AST, stack: tuple[str, ...]) -> float:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise RecipeError(
                    f"в выражении допустимы только числа, получено {type(node.value).__name__}"
                )
            return _as_number(node.value, "число")
        if isinstance(node, ast.Name):
            return self._name(node.id, stack)
        if isinstance(node, ast.BinOp):
            left = self._eval(node.left, stack)
            return _binop(node.op, left, self._eval(node.right, stack))
        if isinstance(node, ast.UnaryOp):
            operand = self._eval(node.operand, stack)
            if isinstance(node.op, ast.UAdd):
                return operand
            if isinstance(node.op, ast.USub):
                return _finite(-operand)
            raise RecipeError(f"унарная операция {type(node.op).__name__} не разрешена")
        if isinstance(node, ast.Call):
            return self._call(node, stack)
        raise RecipeError(
            f"{type(node).__name__} в выражении не разрешено: можно числа, параметры, "
            f"+ - * / **, pi и функции"
        )

    def _name(self, name: str, stack: tuple[str, ...]) -> float:
        if name == PI_NAME:
            return math.pi
        if name not in self.params:
            known = ", ".join(sorted(str(p) for p in self.params)) or "нет"
            raise RecipeError(
                f"неизвестное имя {name!r}: доступны только параметры рецепта ({known}) и {PI_NAME}"
            )
        if name in self.cache:
            return self.cache[name]
        if name in stack:
            chain = " -> ".join(stack + (name,))
            raise RecipeError(f"параметр {name!r} ссылается сам на себя: {chain}")
        value = self.params[name]
        if isinstance(value, str):
            result = self._text(value, stack + (name,))
        else:
            result = _as_number(value, f"параметр {name!r}")
        self.cache[name] = result
        return result

    def _call(self, node: ast.Call, stack: tuple[str, ...]) -> float:
        if not isinstance(node.func, ast.Name):
            raise RecipeError("вызов разрешён только по имени функции, без атрибутов и доступа к объектам")
        name = node.func.id
        func = _FUNCS.get(name)
        if func is None:
            raise RecipeError(f"неизвестная функция {name!r}; разрешены: {', '.join(FUNCTIONS)}")
        if node.keywords:
            raise RecipeError(f"вызов {name}(...) с именованными аргументами не разрешён")
        args = [self._eval(arg, stack) for arg in node.args]
        try:
            return _finite(func(*args))
        except RecipeError:
            raise
        except TypeError:
            raise RecipeError(f"функция {name}(...) получила неверное число аргументов") from None
        except (ValueError, OverflowError, ZeroDivisionError):
            raise RecipeError(f"функция {name}(...) не вычисляется при таких аргументах") from None


def _binop(op: ast.operator, left: float, right: float) -> float:
    if isinstance(op, ast.Pow):
        return _pow(left, right)
    if isinstance(op, ast.Div):
        if right == 0:
            raise RecipeError("деление на ноль")
        return _finite(left / right)
    func = _BINARY.get(type(op))
    if func is None:
        raise RecipeError(f"операция {type(op).__name__} не разрешена: можно только + - * / **")
    return _finite(func(left, right))


def _pow(base: float, exponent: float) -> float:
    # Основание и показатель — float, поэтому переполнение ловит арифметика, а не произвольный предел.
    try:
        result = base ** exponent
    except (OverflowError, ZeroDivisionError):
        raise RecipeError("степень не вычисляется: переполнение или ноль в отрицательной степени") from None
    if isinstance(result, complex):
        raise RecipeError("степень даёт комплексное число: отрицательное основание с дробным показателем")
    return _finite(result)


# --- приведение к конечному числу ------------------------------------------


def _as_number(value: Any, where: str) -> float:
    if isinstance(value, bool):
        raise RecipeError(f"{where}: ожидалось число, получено логическое значение")
    if not isinstance(value, (int, float)):
        raise RecipeError(
            f"{where}: ожидалось число или строка-выражение, получено {type(value).__name__}"
        )
    return _finite(value, where)


def _finite(value: Any, where: str = "результат выражения") -> float:
    try:
        result = float(value)
    except (OverflowError, ValueError, TypeError):
        raise RecipeError(f"{where}: число слишком велико") from None
    if not math.isfinite(result):
        raise RecipeError(f"{where}: число должно быть конечным (не NaN и не бесконечность)")
    return result


# --- функции выражений (углы в градусах) -----------------------------------


def _sqrt(x: float) -> float:
    if x < 0:
        raise RecipeError(f"sqrt: отрицательный аргумент {x:g}")
    return math.sqrt(x)


def _sin(x: float) -> float:
    return math.sin(math.radians(x))


def _cos(x: float) -> float:
    return math.cos(math.radians(x))


def _tan(x: float) -> float:
    return math.tan(math.radians(x))


def _check_unit_interval(name: str, x: float) -> None:
    if not -1.0 <= x <= 1.0:
        raise RecipeError(f"{name}: аргумент {x:g} вне отрезка [-1, 1]")


def _asin(x: float) -> float:
    _check_unit_interval("asin", x)
    return math.degrees(math.asin(x))


def _acos(x: float) -> float:
    _check_unit_interval("acos", x)
    return math.degrees(math.acos(x))


def _atan(x: float) -> float:
    return math.degrees(math.atan(x))


def _round(x: float, digits: float | None = None) -> float:
    if digits is None:
        return float(round(x))
    if not digits.is_integer():
        raise RecipeError(f"round: число знаков должно быть целым, получено {digits:g}")
    return float(round(x, int(digits)))


_FUNCS = {
    "sqrt": _sqrt,
    "sin": _sin,
    "cos": _cos,
    "tan": _tan,
    "asin": _asin,
    "acos": _acos,
    "atan": _atan,
    "min": min,
    "max": max,
    "abs": abs,
    "round": _round,
}
