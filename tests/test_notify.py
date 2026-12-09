"""Тесты A21: правила уведомлений (без окна) и Notifier.

На не-Windows проверяется безопасный no-op; размеры ctypes-структур проверяются
только на Windows, где они соответствуют Win32 ABI.
"""

from __future__ import annotations

import ctypes
import sys
import unittest

from mkga.ai import notify_rules
from mkga.ai.notify_rules import (
    NotifySettings,
    looks_like_question,
    message_for,
    should_notify,
)
from mkga.ui import notify
from mkga.ui.notify import Notifier


class NotifySettingsTest(unittest.TestCase):
    def test_pure_logic_module(self):
        self.assertNotIn("tkinter", vars(notify_rules))
        self.assertNotIn("ctypes", vars(notify_rules))

    def test_defaults(self):
        settings = NotifySettings()
        self.assertTrue(settings.permissions)
        self.assertTrue(settings.questions)
        self.assertTrue(settings.finished)
        self.assertTrue(settings.errors)
        self.assertFalse(settings.sound)

    def test_roundtrip(self):
        settings = NotifySettings(permissions=False, questions=False, finished=False,
                                  errors=False, sound=True)
        self.assertEqual(NotifySettings.from_dict(settings.to_dict()), settings)

    def test_from_dict_none_or_broken(self):
        self.assertEqual(NotifySettings.from_dict(None), NotifySettings())
        self.assertEqual(NotifySettings.from_dict("да"), NotifySettings())
        self.assertEqual(NotifySettings.from_dict({"permissions": False}),
                         NotifySettings(permissions=False))
        # строка "false" не должна молча включать уведомления: значение по умолчанию
        self.assertEqual(NotifySettings.from_dict({"sound": "false"}), NotifySettings())

    def test_to_dict_json_compatible(self):
        import json
        data = NotifySettings().to_dict()
        self.assertEqual(set(data), {"permissions", "questions", "finished", "errors", "sound"})
        json.dumps(data)


class ShouldNotifyTest(unittest.TestCase):
    def test_inactive_window_uses_settings(self):
        settings = NotifySettings(permissions=False, questions=True, finished=False,
                                  errors=True, sound=True)
        self.assertFalse(should_notify("permission", settings, False))
        self.assertTrue(should_notify("question", settings, False))
        self.assertFalse(should_notify("finished", settings, False))
        self.assertTrue(should_notify("error", settings, False))

    def test_active_window_never_notifies(self):
        for kind in ("permission", "question", "finished", "error"):
            self.assertFalse(should_notify(kind, NotifySettings(), True))

    def test_unknown_kind(self):
        self.assertFalse(should_notify("tool", NotifySettings(), False))
        self.assertFalse(should_notify("", NotifySettings(), False))

    def test_accepts_dict_settings(self):
        self.assertTrue(should_notify("finished", {"finished": True}, False))
        self.assertFalse(should_notify("finished", {"finished": False}, False))


class LooksLikeQuestionTest(unittest.TestCase):
    def test_question_mark(self):
        self.assertTrue(looks_like_question("Какой диаметр нужен?"))
        self.assertTrue(looks_like_question("Какой диаметр нужен?   \n"))
        self.assertTrue(looks_like_question("What size do you need?"))
        self.assertTrue(looks_like_question("Какой размер？"))

    def test_trailing_markdown(self):
        self.assertTrue(looks_like_question("**Какой размер нужен?**"))
        self.assertTrue(looks_like_question("Какой размер нужен?\n```"))
        self.assertTrue(looks_like_question("Какой размер нужен? **"))
        self.assertTrue(looks_like_question("«Какой размер нужен?»"))
        self.assertTrue(looks_like_question("*Which one?*"))

    def test_russian_asking_phrases(self):
        for text in (
            "Уточните, пожалуйста",
            "Какой размер выбрать, подскажите",
            "Какой вариант лучше, как думаете",
            "Жду вашего ответа",
            "Подтвердите размер",
            "Можно ли оставить 20 мм",
            "Ваше мнение",
        ):
            with self.subTest(text=text):
                self.assertTrue(looks_like_question(text))

    def test_english_asking_phrases(self):
        for text in (
            "Please clarify",
            "Which one would you prefer",
            "Let me know",
            "Could you clarify the size",
            "Should I use 20 mm",
            "Does that work",
        ):
            with self.subTest(text=text):
                self.assertTrue(looks_like_question(text))

    def test_not_question(self):
        for text in (
            "",
            "   ",
            "Готово",
            "Деталь построена, объём 12 см³.",
            "Я уточнил размеры в каталоге.",
            "The part is ready.",
            "I will let you know when it is done",
        ):
            with self.subTest(text=text):
                self.assertFalse(looks_like_question(text))


class MessageForTest(unittest.TestCase):
    def test_permission(self):
        title, text = message_for("permission", "kompas_status")
        self.assertEqual(title, "ИИ-агент")
        self.assertEqual(text, "просит разрешение: kompas_status")
        self.assertIn("kompas_status", f"{title} {text}")

    def test_permission_without_detail(self):
        title, text = message_for("permission", "")
        self.assertEqual(text, "просит разрешение")

    def test_question(self):
        self.assertEqual(message_for("question", "любой текст"),
                         ("ИИ-агент", "задал вопрос"))

    def test_finished(self):
        self.assertEqual(message_for("finished", ""),
                         ("ИИ-агент", "закончил"))

    def test_error(self):
        title, text = message_for("error", "Нет связи с КОМПАС")
        self.assertEqual(title, "Ошибка ИИ-агента")
        self.assertIn("Нет связи", text)
        self.assertEqual(message_for("error", ""), ("Ошибка ИИ-агента", "неизвестная ошибка"))


class _FakeRoot:
    """Минимальная подделка Tk-окна для is_active на не-Windows."""

    def __init__(self, focused=True, state="normal"):
        self._focused = focused
        self._state = state
        self.bound = []

    def focus_displayof(self):
        return object() if self._focused else None

    def wm_state(self):
        return self._state

    def bind(self, *args, **kwargs):
        self.bound.append((args, kwargs))


@unittest.skipIf(sys.platform == "win32", "проверяется поведение вне Windows")
class NotifierNonWindowsTest(unittest.TestCase):
    def test_safe_noop_without_root(self):
        notifier = Notifier(None)
        notifier.notify("Заголовок", "Текст", lambda: None)
        notifier.clear()
        notifier.close()
        self.assertEqual(notifier.last_notification, ("Заголовок", "Текст"))

    def test_module_test_hook(self):
        calls = []
        old = notify.TEST_HOOK
        notify.TEST_HOOK = lambda *args: calls.append(args)
        try:
            callback = lambda: None
            Notifier(None).notify("T", "X", callback)
        finally:
            notify.TEST_HOOK = old
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:2], ("T", "X"))

    def test_class_and_instance_hooks(self):
        calls = []
        old = Notifier.test_hook
        Notifier.test_hook = lambda title, text: calls.append(("class", title, text))
        try:
            Notifier(None).notify("T1", "X1")
        finally:
            Notifier.test_hook = old
        Notifier(None, on_notify=lambda title, text: calls.append(("instance", title, text))).notify("T2", "X2")
        self.assertEqual(calls, [("class", "T1", "X1"), ("instance", "T2", "X2")])

    def test_is_active(self):
        self.assertTrue(Notifier(_FakeRoot(focused=True)).is_active())
        self.assertFalse(Notifier(_FakeRoot(focused=False)).is_active())
        self.assertFalse(Notifier(_FakeRoot(focused=True, state="iconic")).is_active())
        self.assertFalse(Notifier(None).is_active())


@unittest.skipUnless(sys.platform == "win32", "размеры Win32-структур проверяются на Windows")
class Win32StructuresTest(unittest.TestCase):
    def test_sizes_match_abi(self):
        bits = ctypes.sizeof(ctypes.c_void_p) * 8
        expected_nid = 976 if bits == 64 else 956
        expected_flash = 32 if bits == 64 else 20   # 4 + 8 (HWND) + 4 + 4 + 4, выравнивание по 8
        expected_msg = 48 if bits == 64 else 28
        self.assertEqual(ctypes.sizeof(notify.NOTIFYICONDATAW), expected_nid)
        self.assertEqual(ctypes.sizeof(notify.FLASHWINFO), expected_flash)
        self.assertEqual(ctypes.sizeof(notify.MSG), expected_msg)
        self.assertEqual(ctypes.sizeof(notify.LRESULT), ctypes.sizeof(ctypes.c_ssize_t))


if __name__ == "__main__":
    unittest.main()