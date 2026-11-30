"""Вычислитель выражений рецепта (mkga/core/expr.py): арифметика, параметры, отказы.

Тесты без КОМПАСа: проверяется только разбор и вычисление строк-выражений. Главное здесь —
не «считает ли», а «не даёт ли выполнить что-то ещё»: рецепт может написать ИИ.
"""

import math
import unittest

from mkga.core.expr import (
    FUNCTIONS,
    MAX_EXPRESSION_LEN,
    RecipeError,
    number,
)


class NumberTests(unittest.TestCase):
    def test_plain_numbers_become_finite_floats(self):
        self.assertEqual(number(5, {}), 5.0)
        self.assertEqual(number(-2.5, {}), -2.5)
        self.assertEqual(number("7", {}), 7.0)
        self.assertIsInstance(number(5, {}), float)

    def test_json_number_types_only(self):
        for bad in (True, False, None, [1], {"a": 1}, (1,), b"1"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_nan_and_infinity_are_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})
        with self.assertRaises(RecipeError):
            number("1e400", {})      # литерал разбирается в бесконечность

    def test_error_is_value_error(self):
        self.assertTrue(issubclass(RecipeError, ValueError))

    def test_params_must_be_a_mapping(self):
        for bad in ([], [("D", 1)], "D=1", 5):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(1, bad)

    def test_number_does_not_change_params(self):
        params = {"D": 20}
        number("D/2", params)
        self.assertEqual(params, {"D": 20})


class ArithmeticTests(unittest.TestCase):
    def test_precedence_and_parentheses(self):
        self.assertEqual(number("2+3*4", {}), 14.0)
        self.assertEqual(number("(2+3)*4", {}), 20.0)
        self.assertEqual(number("-2**2", {}), -4.0)     # унарный минус ниже степени, как в Python
        self.assertEqual(number("2**3**2", {}), 512.0)  # степень считается справа налево
        self.assertEqual(number("-(1+1)", {}), -2.0)
        self.assertEqual(number("+5", {}), 5.0)

    def test_division(self):
        self.assertEqual(number("1/4", {}), 0.25)
        self.assertEqual(number("7/2", {}), 3.5)
        self.assertAlmostEqual(number("0.1+0.2", {}), 0.3, places=12)

    def test_pi(self):
        self.assertAlmostEqual(number("pi", {}), math.pi, places=12)
        self.assertAlmostEqual(number("2*pi", {}), 2 * math.pi, places=12)
        self.assertAlmostEqual(number("pi/2", {}), math.pi / 2, places=12)

    def test_whitespace_around_expression_is_ignored(self):
        self.assertEqual(number("  1 + 2  ", {}), 3.0)


class ParamTests(unittest.TestCase):
    def test_params_are_substituted(self):
        self.assertEqual(number("D/2", {"D": 20}), 10.0)
        self.assertEqual(number("W*H", {"W": 3, "H": 4}), 12.0)
        self.assertEqual(number("max(D, d)", {"D": 20, "d": 6}), 20.0)

    def test_param_can_be_an_expression(self):
        params = {"D": 20, "d": "D/2"}
        self.assertEqual(number("d", params), 10.0)
        self.assertEqual(number("d*2", params), 20.0)
        self.assertEqual(number("a", {"a": "b+1", "b": 2}), 3.0)

    def test_unknown_name_is_rejected(self):
        with self.assertRaises(RecipeError) as ctx:
            number("Q/2", {"D": 20})
        self.assertIn("Q", str(ctx.exception))
        with self.assertRaises(RecipeError):
            number("__builtins__", {})
        with self.assertRaises(RecipeError):
            number("len", {})

    def test_param_referring_to_itself_is_rejected(self):
        for params in ({"a": "a+1"}, {"a": "b", "b": "a"}, {"a": "b", "b": "c", "c": "a"}):
            with self.subTest(params=params), self.assertRaises(RecipeError):
                number("a", params)

    def test_repeated_param_references_are_not_reevaluated(self):
        params = {"a0": 1}
        for index in range(1, 31):
            params[f"a{index}"] = f"a{index - 1}+a{index - 1}"
        self.assertEqual(number("a30", params), float(2 ** 30))

    def test_bad_param_values_are_rejected(self):
        for bad in (True, None, [1], float("nan"), float("inf"), 10**400):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number("x", {"x": bad})

    def test_pi_cannot_be_overridden_by_param(self):
        self.assertAlmostEqual(number("pi", {"pi": 3}), math.pi, places=12)


class FunctionTests(unittest.TestCase):
    def test_sqrt_and_abs_and_round(self):
        self.assertEqual(number("sqrt(16)", {}), 4.0)
        self.assertEqual(number("abs(-5)", {}), 5.0)
        self.assertEqual(number("abs(5)", {}), 5.0)
        self.assertEqual(number("round(2.6)", {}), 3.0)
        self.assertEqual(number("round(-2.6)", {}), -3.0)
        self.assertEqual(number("round(1.2345, 2)", {}), 1.23)

    def test_min_and_max(self):
        self.assertEqual(number("min(3, 1, 2)", {}), 1.0)
        self.assertEqual(number("max(3, 1, 2)", {}), 3.0)
        for bad in ("min(1)", "max(1)"):  # как в Python: одному числу min/max нечего сравнивать
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_trigonometry_is_in_degrees(self):
        self.assertAlmostEqual(number("sin(30)", {}), 0.5, places=9)
        self.assertAlmostEqual(number("cos(60)", {}), 0.5, places=9)
        self.assertAlmostEqual(number("tan(45)", {}), 1.0, places=9)
        self.assertAlmostEqual(number("asin(0.5)", {}), 30.0, places=9)
        self.assertAlmostEqual(number("acos(0.5)", {}), 60.0, places=9)
        self.assertAlmostEqual(number("atan(1)", {}), 45.0, places=9)

    def test_calls_can_be_nested(self):
        self.assertEqual(number("max(1, sqrt(9))", {}), 3.0)
        self.assertEqual(number("round(sqrt(2), 3)", {}), 1.414)

    def test_all_declared_functions_are_available(self):
        self.assertEqual(len(FUNCTIONS), 11)
        self.assertEqual(set(FUNCTIONS), {"sqrt", "sin", "cos", "tan", "asin", "acos", "atan",
                                          "min", "max", "abs", "round"})

    def test_unknown_function_is_rejected(self):
        with self.assertRaises(RecipeError) as ctx:
            number("foo(1)", {})
        self.assertIn("foo", str(ctx.exception))
        for bad in ("open('x')", "eval('1+1')", "exec('x=1')", "__import__('os')"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_param_cannot_be_called_as_function(self):
        with self.assertRaises(RecipeError):
            number("D(1)", {"D": 2})

    def test_keyword_arguments_are_rejected(self):
        with self.assertRaises(RecipeError):
            number("round(1.5, digits=1)", {})
        with self.assertRaises(RecipeError):
            number("min(x=1)", {})

    def test_wrong_argument_count_is_rejected(self):
        for bad in ("sqrt()", "sqrt(1, 2)", "round()", "min()", "max()"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_domain_errors_are_rejected(self):
        for bad in ("sqrt(-1)", "asin(2)", "acos(-2)", "asin(-1.5)"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_round_digits_must_be_integer(self):
        with self.assertRaises(RecipeError):
            number("round(1.5, 1.5)", {})
        # Большое число знаков не запрещено: float всё равно хранит ограниченную точность.
        self.assertEqual(number("round(1.2345, 100)", {}), 1.2345)
        self.assertEqual(number("round(12345, -2)", {}), 12300.0)


class SafetyTests(unittest.TestCase):
    def test_attributes_and_subscripts_are_rejected(self):
        for bad in ("pi.real", "D[0]", "D.real", "pi.__class__"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {"D": 1})

    def test_calls_by_attribute_are_rejected(self):
        for bad in ("os.system('x')", "__import__('os').system('x')", "(1).__abs__()"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_other_literals_are_rejected(self):
        for bad in ("'text'", '"text"', "True", "False", "None", "...", "1j", "b'1'"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_other_constructs_are_rejected(self):
        bad_expressions = (
            "[1, 2]", "(1, 2)", "{'a': 1}", "{1, 2}",
            "1 if 1 else 2", "lambda: 1", "(x for x in (1, 2))", "[x for x in (1, 2)]",
            "1 % 2", "1 // 2", "1 & 2", "1 | 2", "1 ^ 2", "1 << 2", "~1", "not 1",
            "1 < 2", "1 == 1", "1 and 2", "1 or 2",
        )
        for bad in bad_expressions:
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_division_by_zero_is_rejected(self):
        for bad in ("1/0", "1/(2-2)", "1/(D-D)"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {"D": 5})

    def test_big_or_complex_powers_are_rejected(self):
        for bad in ("9**9**9", "2**2000", "10**400", "0**-1", "(-8)**0.5"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_power_has_no_artificial_exponent_limit(self):
        self.assertEqual(number("1**1001", {}), 1.0)
        self.assertEqual(number("2**-1001", {}), 2.0 ** -1001)
        self.assertAlmostEqual(number("1.0001**1001", {}), 1.0001 ** 1001, places=12)

    def test_overflow_is_rejected(self):
        for bad in ("1e308*10", "1e308+1e308"):
            with self.subTest(bad=bad[:20]), self.assertRaises(RecipeError):
                number(bad, {})

    def test_syntax_errors_are_rejected(self):
        for bad in ("", "   ", "2+*3", "(", "1 2", "2+"):
            with self.subTest(bad=bad), self.assertRaises(RecipeError):
                number(bad, {})

    def test_expression_length_is_limited(self):
        exact = "11" + "+1" * 99          # ровно MAX_EXPRESSION_LEN символов
        self.assertEqual(len(exact), MAX_EXPRESSION_LEN)
        self.assertEqual(number(exact, {}), 110.0)
        too_long = "111" + "+1" * 99      # на символ больше
        self.assertEqual(len(too_long), MAX_EXPRESSION_LEN + 1)
        with self.assertRaises(RecipeError):
            number(too_long, {})
        # Длина проверяется до обрезки пробелов: длинная строка не проходит, даже если внутри "1".
        padded = " " * MAX_EXPRESSION_LEN + "1"
        with self.assertRaises(RecipeError):
            number(padded, {})

    def test_param_expression_length_is_limited_too(self):
        with self.assertRaises(RecipeError):
            number("a", {"a": "1" * (MAX_EXPRESSION_LEN + 1)})


if __name__ == "__main__":
    unittest.main()
