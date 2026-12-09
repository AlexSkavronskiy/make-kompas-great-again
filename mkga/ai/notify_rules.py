"""Правила уведомлений ИИ-агента (A21): когда уведомлять и что написать.

Здесь нет Tk и Win32, поэтому логика одинаково работает на любой ОС и целиком
проверяется тестами. Показ уведомления (мигание, значок, звук) живёт в
``mkga.ui.notify``. Настройки хранятся в ``ctx.settings`` под ключом ``notify``.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "EVENT_PERMISSION",
    "EVENT_QUESTION",
    "EVENT_FINISHED",
    "EVENT_ERROR",
    "NotifySettings",
    "should_notify",
    "looks_like_question",
    "message_for",
]

EVENT_PERMISSION = "permission"
EVENT_QUESTION = "question"
EVENT_FINISHED = "finished"
EVENT_ERROR = "error"

#: ключ настройки -> вид события
_EVENT_SETTING = {
    EVENT_PERMISSION: "permissions",
    EVENT_QUESTION: "questions",
    EVENT_FINISHED: "finished",
    EVENT_ERROR: "errors",
}

#: концы фраз, после которых агент явно ждёт ответа человека (без знака вопроса)
_ASKING_PHRASES = (
    # русский
    "уточните",
    "уточни",
    "подскажите",
    "подскажи",
    "как думаете",
    "как думаешь",
    "что думаете",
    "что думаешь",
    "что скажете",
    "что скажешь",
    "как поступить",
    "как поступим",
    "как лучше",
    "что выбрать",
    "что выберем",
    "какой вариант",
    "какой выбрать",
    "какой предпочитаете",
    "что предпочитаете",
    "дайте знать",
    "дай знать",
    "жду ответа",
    "жду вашего ответа",
    "жду вашего решения",
    "ждду ответа",
    "подтвердите",
    "подтверди",
    "согласны ли вы",
    "правильно ли я понимаю",
    "верно ли я понимаю",
    "можно ли",
    "нужно ли",
    "стоит ли",
    "продолжить",
    "продолжать",
    "выберите",
    "напишите",
    "сообщите",
    "ваше мнение",
    # английский
    "what do you think",
    "what do you prefer",
    "which do you prefer",
    "which would you prefer",
    "would you prefer",
    "which option",
    "which one",
    "which size",
    "what size",
    "let me know",
    "could you clarify",
    "can you clarify",
    "please clarify",
    "please confirm",
    "can you confirm",
    "could you confirm",
    "would you like",
    "would you like me to",
    "do you want",
    "should i",
    "shall i",
    "is that okay",
    "is that ok",
    "does that work",
    "any preference",
    "your preference",
)

#: фразы, с которых обычно начинается вопрос без знака «?» (просьба/уточнение)
_ASKING_STARTS = (
    # русский
    "уточните",
    "уточни",
    "подскажите",
    "подскажи",
    "подтвердите",
    "подтверди",
    "можно ли",
    "нужно ли",
    "нужен ли",
    "нужна ли",
    "стоит ли",
    "согласны ли",
    "правильно ли",
    "верно ли",
    "как думаете",
    "как думаешь",
    "что думаете",
    "что думаешь",
    "что скажете",
    "что скажешь",
    "как поступить",
    "как поступим",
    "как лучше",
    "что выбрать",
    "что выберем",
    "какой вариант",
    "какой размер",
    "какой диаметр",
    "сколько",
    "когда",
    "зачем",
    "почему",
    "хотите ли",
    "будете ли",
    # английский
    "could you clarify",
    "can you clarify",
    "please clarify",
    "could you confirm",
    "can you confirm",
    "please confirm",
    "would you like",
    "do you want",
    "should i",
    "shall i",
    "which one",
    "which option",
    "which size",
    "what size",
    "what do you think",
    "what do you prefer",
    "how should i",
    "is that okay",
    "is that ok",
    "does that work",
    "any preference",
)

#: символы, которыми markdown/разметка закрывается после знака вопроса
_TAIL_CHARS = " \t\r\n*_`~\"'»”’)]}>"


@dataclass
class NotifySettings:
    """Что уведомлять и нужен ли звук. По умолчанию всё включено, звук выключен."""

    permissions: bool = True
    questions: bool = True
    finished: bool = True
    errors: bool = True
    sound: bool = False

    def to_dict(self) -> dict:
        return {
            "permissions": bool(self.permissions),
            "questions": bool(self.questions),
            "finished": bool(self.finished),
            "errors": bool(self.errors),
            "sound": bool(self.sound),
        }

    @classmethod
    def from_dict(cls, data) -> "NotifySettings":
        """Настройки из ``ctx.settings.get("notify")``.

        Повреждённые или чужие значения не должны ронять окно: не словарь и
        не булевы поля заменяются значениями по умолчанию.
        """
        if not isinstance(data, dict):
            return cls()

        def flag(name: str, default: bool) -> bool:
            value = data.get(name, default)
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            if isinstance(value, str):
                low = value.strip().lower()
                if low in ("1", "true", "yes", "on", "да"):
                    return True
                if low in ("0", "false", "no", "off", "нет"):
                    return False
            return default

        return cls(
            permissions=flag("permissions", True),
            questions=flag("questions", True),
            finished=flag("finished", True),
            errors=flag("errors", True),
            sound=flag("sound", False),
        )


def should_notify(event_kind, settings, window_active: bool) -> bool:
    """True, если по настройкам о событии ``event_kind`` надо сообщить.

    При активном окне не уведомляем никогда: человек и так видит ответ.
    """
    if window_active:
        return False
    if settings is None:
        settings = NotifySettings()
    elif isinstance(settings, dict):
        settings = NotifySettings.from_dict(settings)
    field = _EVENT_SETTING.get(str(event_kind))
    if field is None:
        return False
    return bool(getattr(settings, field, False))


def _question_tail(text) -> str:
    """Конец ответа без хвостовой разметки: пробелы, ``*``, ``_``, код, кавычки."""
    tail = str(text or "").strip()
    while True:
        before = tail
        tail = tail.strip()
        if tail.endswith("```"):
            tail = tail[:-3]
            continue
        tail = tail.rstrip(_TAIL_CHARS)
        if tail == before:
            return tail


def _has_phrase_at_start(low: str, phrase: str) -> bool:
    if not low.startswith(phrase):
        return False
    end = len(phrase)
    return len(low) == end or not low[end].isalpha()


def _has_phrase_at_end(low: str, phrase: str) -> bool:
    if not low.endswith(phrase):
        return False
    start = len(low) - len(phrase)
    return start == 0 or not low[start - 1].isalpha()


def looks_like_question(text) -> bool:
    """Похоже ли, что в конце ответа агент задал вопрос и ждёт человека.

    Срабатывает на знак вопроса в конце (хвостовая разметка не мешает), на
    частые русские/английские обороты в конце («уточните, пожалуйста», «let me
    know») и на вопросительные начала вроде «Подтвердите размер» или «Could
    you clarify the size», даже если вопрос написан без ``?``.
    """
    tail = _question_tail(text)
    if not tail:
        return False
    if tail.endswith(("?", "？")):
        return True
    low = tail.lower().rstrip(" \t\r\n.!:;…")
    if any(_has_phrase_at_start(low, phrase) for phrase in _ASKING_STARTS):
        return True
    return any(_has_phrase_at_end(low, phrase) for phrase in _ASKING_PHRASES)


def message_for(event_kind, detail="") -> tuple[str, str]:
    """``(заголовок, текст)`` уведомления по-русски.

    Заголовок и текст вместе читаются как одна фраза, например:
    «ИИ-агент» + «просит разрешение: kompas_status».
    """
    detail = " ".join(str(detail or "").split())
    if event_kind == EVENT_PERMISSION:
        text = f"просит разрешение: {detail}" if detail else "просит разрешение"
        return "ИИ-агент", text
    if event_kind == EVENT_QUESTION:
        return "ИИ-агент", "задал вопрос"
    if event_kind == EVENT_FINISHED:
        return "ИИ-агент", "закончил"
    if event_kind == EVENT_ERROR:
        return "Ошибка ИИ-агента", detail or "неизвестная ошибка"
    return "ИИ-агент", detail