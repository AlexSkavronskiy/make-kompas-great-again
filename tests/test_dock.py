"""Тесты mkga.ui.dock: чистая арифметика раскладки и поддельный Win32.

Работают на любой ОС: настоящий user32 не вызывается, модуль dock импортируется
на Linux (ctypes.WinDLL создаётся только внутри Win32.__init__/tk_hwnd).
"""

import os
import unittest

from mkga.ui.dock import (
    AGENT_MIN_WIDTH,
    KOMPAS_MIN_WIDTH,
    KOMPAS_NOT_FOUND,
    Rect,
    expand,
    frame_margins,
    place_beside_kompas,
    split_rects,
    tk_hwnd,
)

FULL_HD = Rect(0, 0, 1920, 1040)


class RectTest(unittest.TestCase):
    def test_width_height(self):
        rect = Rect(-10, 20, 30, 120)
        self.assertEqual(rect.width, 40)
        self.assertEqual(rect.height, 100)

    def test_value_equality(self):
        self.assertEqual(Rect(1, 2, 3, 4), Rect(1, 2, 3, 4))
        self.assertNotEqual(Rect(1, 2, 3, 4), Rect(1, 2, 3, 5))


class SplitRectsTest(unittest.TestCase):
    def assert_split(self, work, kompas, agent, side="right"):
        """Проверить инварианты раскладки: внутри work, вплотную, без перекрытия."""
        self.assertEqual(kompas.top, work.top)
        self.assertEqual(kompas.bottom, work.bottom)
        self.assertEqual(agent.top, work.top)
        self.assertEqual(agent.bottom, work.bottom)
        self.assertEqual(kompas.width + agent.width, work.width)
        self.assertGreaterEqual(kompas.width, 0)
        self.assertGreaterEqual(agent.width, 0)
        if side == "left":
            self.assertEqual(agent.left, work.left)
            self.assertEqual(kompas.right, work.right)
            self.assertEqual(agent.right, kompas.left)
        else:
            self.assertEqual(kompas.left, work.left)
            self.assertEqual(agent.right, work.right)
            self.assertEqual(kompas.right, agent.left)

    def test_full_hd_agent_right(self):
        kompas, agent = split_rects(FULL_HD, 460)
        self.assertEqual(kompas, Rect(0, 0, 1460, 1040))
        self.assertEqual(agent, Rect(1460, 0, 1920, 1040))
        self.assertEqual(agent.width, 460)
        self.assertEqual(kompas.width, 1460)
        self.assert_split(FULL_HD, kompas, agent, "right")

    def test_full_hd_agent_left(self):
        kompas, agent = split_rects(FULL_HD, 460, side="left")
        self.assertEqual(agent, Rect(0, 0, 460, 1040))
        self.assertEqual(kompas, Rect(460, 0, 1920, 1040))
        self.assert_split(FULL_HD, kompas, agent, "left")

    def test_narrow_1024_work_area(self):
        work = Rect(0, 0, 1024, 728)
        kompas, agent = split_rects(work, 460)
        # 1024 >= 640 + 320, значит работает обычное ограничение
        self.assertEqual(kompas.width, KOMPAS_MIN_WIDTH)
        self.assertEqual(agent.width, 1024 - KOMPAS_MIN_WIDTH)
        self.assert_split(work, kompas, agent, "right")

    def test_agent_width_too_big_is_clamped(self):
        kompas, agent = split_rects(FULL_HD, 5000)
        self.assertEqual(kompas.width, KOMPAS_MIN_WIDTH)
        self.assertEqual(agent.width, 1920 - KOMPAS_MIN_WIDTH)
        self.assert_split(FULL_HD, kompas, agent, "right")

    def test_agent_width_too_small_is_clamped(self):
        kompas, agent = split_rects(FULL_HD, 100)
        self.assertEqual(agent.width, AGENT_MIN_WIDTH)
        self.assertEqual(kompas.width, 1920 - AGENT_MIN_WIDTH)
        self.assert_split(FULL_HD, kompas, agent, "right")

    def test_agent_width_zero(self):
        _, agent = split_rects(FULL_HD, 0)
        self.assertEqual(agent.width, AGENT_MIN_WIDTH)

    def test_very_narrow_work_area(self):
        # Рабочая область уже min_kompas + 320: агенту треть, но не меньше 320
        work = Rect(0, 0, 800, 600)
        kompas, agent = split_rects(work, 460)
        self.assertEqual(agent.width, max(AGENT_MIN_WIDTH, 800 // 3))
        self.assertEqual(agent.width, 320)
        self.assertEqual(kompas.width, 480)
        self.assert_split(work, kompas, agent, "right")

    def test_degenerate_work_area_has_no_negative_widths(self):
        work = Rect(0, 0, 200, 200)
        kompas, agent = split_rects(work, 460)
        self.assertGreaterEqual(kompas.width, 0)
        self.assertGreaterEqual(agent.width, 0)
        self.assert_split(work, kompas, agent, "right")

    def test_second_monitor_negative_coords(self):
        work = Rect(-1920, 0, 0, 1040)
        kompas, agent = split_rects(work, 460)
        self.assertEqual(kompas, Rect(-1920, 0, -460, 1040))
        self.assertEqual(agent, Rect(-460, 0, 0, 1040))
        self.assert_split(work, kompas, agent, "right")

    def test_second_monitor_negative_coords_left(self):
        work = Rect(-1920, 0, 0, 1040)
        kompas, agent = split_rects(work, 460, side="left")
        self.assertEqual(agent, Rect(-1920, 0, -1460, 1040))
        self.assertEqual(kompas, Rect(-1460, 0, 0, 1040))
        self.assert_split(work, kompas, agent, "left")

    def test_custom_min_kompas(self):
        kompas, _ = split_rects(FULL_HD, 460, min_kompas=1600)
        self.assertEqual(kompas.width, 1600)

    def test_grid(self):
        works = [
            FULL_HD,
            Rect(0, 0, 1024, 728),
            Rect(-1920, 0, 0, 1040),
            Rect(0, 0, 800, 600),
            Rect(100, 50, 1380, 950),
        ]
        widths = [0, 100, 320, 460, 900, 5000]
        for work in works:
            for width in widths:
                for side in ("left", "right"):
                    with self.subTest(work=work, width=width, side=side):
                        kompas, agent = split_rects(work, width, side=side)
                        self.assert_split(work, kompas, agent, side)
                        if work.width >= KOMPAS_MIN_WIDTH + AGENT_MIN_WIDTH:
                            self.assertGreaterEqual(kompas.width, KOMPAS_MIN_WIDTH)
                        if work.width >= AGENT_MIN_WIDTH:
                            self.assertGreaterEqual(agent.width, AGENT_MIN_WIDTH)


class FrameMarginsTest(unittest.TestCase):
    def test_typical_windows11_margins(self):
        # Видимая рамка меньше окна на невидимые поля изменения размера
        frame = Rect(100, 100, 1100, 800)
        window = Rect(93, 100, 1107, 807)
        self.assertEqual(frame_margins(window, frame), (7, 0, 7, 7))

    def test_margins_not_negative(self):
        # DWM вернул рамку больше окна — поля считаются нулевыми
        window = Rect(10, 10, 90, 90)
        frame = Rect(0, 0, 100, 100)
        self.assertEqual(frame_margins(window, frame), (0, 0, 0, 0))

    def test_zero_margins(self):
        frame = Rect(0, 0, 800, 600)
        self.assertEqual(frame_margins(frame, frame), (0, 0, 0, 0))

    def test_expand_target(self):
        self.assertEqual(expand(Rect(0, 0, 1460, 1040), (7, 0, 7, 7)), Rect(-7, 0, 1467, 1047))

    def test_expand_zero_margins(self):
        target = Rect(-100, -50, 200, 300)
        self.assertEqual(expand(target, (0, 0, 0, 0)), target)

    def test_round_trip(self):
        target = Rect(0, 0, 1460, 1040)
        margins = (7, 0, 7, 7)
        window = expand(target, margins)
        self.assertEqual(frame_margins(window, target), margins)
        # повторное «сжатие» возвращает исходную видимую рамку
        self.assertEqual(expand(target, (0, 0, 0, 0)), target)


KOMPAS = 100
AGENT = 200
DEFAULT_WINDOW = Rect(0, 0, 1000, 700)
DEFAULT_FRAME = Rect(7, 0, 993, 693)  # поля (7, 0, 7, 7)


class FakeWin32:
    """Поддельный Win32: записывает вызовы, реальные окна не трогает."""

    def __init__(
        self,
        kompas=KOMPAS,
        work=Rect(0, 0, 1920, 1040),
        minimized=False,
        maximized=False,
        windows=None,
        frames=None,
        fail_on=(),
    ):
        self.calls = []
        self.kompas = kompas
        self.work = work
        self.minimized = minimized
        self.maximized = maximized
        self.windows = dict(windows or {})
        self.frames = dict(frames or {})
        self.fail_on = set(fail_on)

    def _record(self, name, *args):
        self.calls.append((name,) + args)
        if name in self.fail_on:
            raise OSError(f"сбой {name}")

    def find_kompas(self):
        self._record("find_kompas")
        return self.kompas

    def window_rect(self, hwnd):
        self._record("window_rect", hwnd)
        return self.windows.get(hwnd, DEFAULT_WINDOW)

    def frame_rect(self, hwnd):
        self._record("frame_rect", hwnd)
        return self.frames.get(hwnd, DEFAULT_FRAME)

    def monitor_work_area(self, hwnd):
        self._record("monitor_work_area", hwnd)
        return self.work

    def is_minimized(self, hwnd):
        self._record("is_minimized", hwnd)
        return self.minimized

    def is_maximized(self, hwnd):
        self._record("is_maximized", hwnd)
        return self.maximized

    def restore(self, hwnd):
        self._record("restore", hwnd)

    def move(self, hwnd, rect):
        self._record("move", hwnd, rect)

    # --- помощники для проверок ---

    def names(self):
        return [call[0] for call in self.calls]

    def moves(self):
        return {call[1]: call[2] for call in self.calls if call[0] == "move"}


class PlaceBesideKompasTest(unittest.TestCase):
    def test_kompas_not_found(self):
        api = FakeWin32(kompas=None)
        message = place_beside_kompas(AGENT, 460, api=api)
        self.assertEqual(message, KOMPAS_NOT_FOUND)
        self.assertIn("КОМПАС", message)
        self.assertEqual(api.moves(), {})

    def test_maximized_kompas_restored_before_move(self):
        api = FakeWin32(maximized=True)
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        names = api.names()
        self.assertIn("restore", names)
        self.assertIn(("restore", KOMPAS), api.calls)
        self.assertLess(names.index("restore"), names.index("move"))

    def test_minimized_kompas_restored(self):
        api = FakeWin32(minimized=True)
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        self.assertIn(("restore", KOMPAS), api.calls)

    def test_normal_kompas_not_restored(self):
        api = FakeWin32()
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        self.assertNotIn("restore", api.names())

    def test_both_windows_moved_to_expanded_rects(self):
        api = FakeWin32()
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        moves = api.moves()
        self.assertEqual(len(moves), 2)
        # КОМПАС: цель (0, 0, 1460, 1040) + поля (7, 0, 7, 7)
        self.assertEqual(moves[KOMPAS], Rect(-7, 0, 1467, 1047))
        # агент: цель (1460, 0, 1920, 1040) + те же поля
        self.assertEqual(moves[AGENT], Rect(1453, 0, 1927, 1047))

    def test_side_left(self):
        api = FakeWin32()
        self.assertIsNone(place_beside_kompas(AGENT, 460, side="left", api=api))
        moves = api.moves()
        self.assertEqual(moves[KOMPAS], Rect(453, 0, 1927, 1047))
        self.assertEqual(moves[AGENT], Rect(-7, 0, 467, 1047))

    def test_each_window_has_own_margins(self):
        api = FakeWin32(
            windows={KOMPAS: Rect(0, 0, 1000, 700), AGENT: Rect(1460, 0, 1920, 1040)},
            frames={KOMPAS: Rect(7, 0, 993, 693), AGENT: Rect(1460, 0, 1920, 1040)},
        )
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        moves = api.moves()
        self.assertEqual(moves[KOMPAS], Rect(-7, 0, 1467, 1047))
        self.assertEqual(moves[AGENT], Rect(1460, 0, 1920, 1040))  # полей нет

    def test_second_monitor(self):
        api = FakeWin32(work=Rect(-1920, 0, 0, 1040))
        self.assertIsNone(place_beside_kompas(AGENT, 460, api=api))
        moves = api.moves()
        self.assertEqual(moves[KOMPAS], Rect(-1927, 0, -453, 1047))
        self.assertEqual(moves[AGENT], Rect(-467, 0, 7, 1047))

    def test_agent_hwnd_unknown(self):
        api = FakeWin32()
        message = place_beside_kompas(0, 460, api=api)
        self.assertIsInstance(message, str)
        self.assertIn("агент", message.lower())
        self.assertEqual(api.moves(), {})

    def test_oserror_from_find_kompas_returns_text(self):
        api = FakeWin32(fail_on={"find_kompas"})
        message = place_beside_kompas(AGENT, 460, api=api)
        self.assertIsInstance(message, str)
        self.assertIn("Не удалось", message)

    def test_oserror_from_move_returns_text(self):
        api = FakeWin32(fail_on={"move"})
        message = place_beside_kompas(AGENT, 460, api=api)
        self.assertIsInstance(message, str)
        self.assertIn("Не удалось", message)

    def test_oserror_from_work_area_returns_text(self):
        api = FakeWin32(fail_on={"monitor_work_area"})
        message = place_beside_kompas(AGENT, 460, api=api)
        self.assertIsInstance(message, str)
        self.assertEqual(api.moves(), {})

    @unittest.skipIf(os.name == "nt", "на Windows создаётся настоящий Win32")
    def test_not_windows_message(self):
        message = place_beside_kompas(AGENT, 460)
        self.assertIsInstance(message, str)
        self.assertIn("Windows", message)


@unittest.skipIf(os.name == "nt", "проверяется только вне Windows")
class TkHwndTest(unittest.TestCase):
    def test_raises_outside_windows(self):
        with self.assertRaises(OSError):
            tk_hwnd(object())


if __name__ == "__main__":
    unittest.main()
