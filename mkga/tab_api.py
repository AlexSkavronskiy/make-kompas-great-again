"""Контракт «мод во вкладке хаба» (T10, шаг 3). Файл задаёт только типы, логику дают runner и окно хаба.

Мод может открыться вкладкой в процессе хаба, если в его entry-файле есть функция

    def build_tab(ctx: ModContext, parent: tk.Misc) -> TabMod | tk.Misc

`parent` это рамка вкладки (ttk.Frame), мод строит интерфейс внутри неё и НЕ вызывает mainloop.
Можно вернуть сам виджет (тогда state/restore пустые, закрытие без вопросов) или объект `TabMod`.
Если `build_tab` нет или в манифесте `"process": "separate"`, хаб запускает мод отдельным процессом,
как раньше (`mkga.launcher.start_mod`), и вкладка не создаётся.

Вкладка сообщает о себе через `ctx.tab` (`TabHandle`); у мода, запущенного своим окном, `ctx.tab` равен None.
COM: в процессе хаба `ctx.kompas()` отдаёт прокси на общий поток COM (`mkga.com_thread`), мод пишет как обычно.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable


class TabHandle(Protocol):
    """Что вкладка даёт моду (`ctx.tab`)."""

    def set_title(self, title: str) -> None:
        """Заголовок вкладки, например «Каталог: DIN 912». Пустая строка: имя мода."""

    def set_dirty(self, dirty: bool) -> None:
        """Пометка «есть несохранённое» (точка вместо крестика)."""

    def on_close(self, callback: Callable[[], bool]) -> None:
        """Мод подписывается на закрытие вкладки: callback() -> False отменяет закрытие (например, «прервать операцию?»)."""


@runtime_checkable
class TabMod(Protocol):
    """Что `build_tab` может вернуть вместо голого виджета."""

    widget: Any                       # корневой виджет мода внутри рамки вкладки

    def state(self) -> dict:
        """JSON-совместимое состояние для восстановления вкладки после перезапуска хаба (может быть пустым)."""

    def restore(self, state: dict) -> None:
        """Применить состояние из `state()`; незнакомые ключи пропускать молча."""

    def close(self) -> bool:
        """Вкладку закрывают: освободить ресурсы. False: мод просит не закрывать (операция идёт)."""


__all__ = ["TabHandle", "TabMod"]
