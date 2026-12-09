"""Общий COM-поток процесса для вкладок хаба (задача T10).

КОМПАС и его COM-объекты привязаны к потоку, где созданы, поэтому все моды хаба работают с ними
строго через один поток: `SharedComThread`. Задача ставится в очередь `submit()` и возвращает
`concurrent.futures.Future`; блокирующий вариант для коротких вызовов это `call()`.

Для мода, который живёт в потоке Tk, есть `ComProxy`: он выглядит как объект КОМПАСа, но каждое
обращение к атрибуту и каждый вызов метода выполняется в общем COM-потоке. Подключение к КОМПАСу
создаётся лениво на этом потоке и переиспользуется (`SharedComThread.kompas()`).

`Watchdog` следит за живостью главного потока: окно хаба периодически зовёт `ping()` через
`root.after()`, а сторожевой поток при молчании дольше порога сообщает, какой владелец (`owner`)
держит COM-поток. `owner` это идентификатор вкладки: по нему закрытая вкладка отменяет свои
ещё не начатые задачи (`cancel_owner`), а сторож называет мод, который держит поток.
"""

from __future__ import annotations

import datetime as _datetime
import decimal as _decimal
import enum as _enum
import threading
import time
import uuid as _uuid
from collections import deque
from concurrent import futures
from concurrent.futures import Future
from typing import Any, Callable, Iterator

from .core.kompas import com_thread as _com_apartment

# Значение, которое не может вернуть фабрика: отличаем «ещё не создано» от законного None.
_MISSING = object()

# Данные, которые безопасно вернуть из COM-потока как есть. Всё остальное считаем COM-объектом
# и оборачиваем в ComProxy (см. ограничения в его docstring).
_PLAIN_TYPES = (
    type(None), bool, int, float, complex, str, bytes, bytearray,
    _datetime.date, _datetime.time, _datetime.timedelta, _decimal.Decimal,
    _uuid.UUID, _enum.Enum,
)

_shared_lock = threading.Lock()
_shared_thread: "SharedComThread | None" = None


class SharedComThread:
    """Один поток с COM на процесс и очередь задач всех вкладок.

    `owner` задачи это имя вкладки (например, id мода или id вкладки). Он нужен для
    `cancel_owner()` и для сторожа: `busy_owner()` возвращает владельца выполняемой задачи.

    `kompas_factory` (короткий синоним `factory`) подменяет `mkga.core.kompas.connect`
    (тесты, фейковый КОМПАС). Подключение
    выполняется один раз на COM-потоке при первом `kompas()` и дальше переиспользуется.
    """

    def __init__(self, kompas_factory: Callable[[], Any] | None = None, *,
                 name: str = "mkga-com", factory: Callable[[], Any] | None = None) -> None:
        if factory is not None:
            if kompas_factory is not None:
                raise TypeError("задайте что-то одно: kompas_factory или factory")
            kompas_factory = factory
        self._kompas_factory = kompas_factory
        self._kompas: Any = _MISSING
        self._cond = threading.Condition()
        self._tasks: deque[tuple[Future, Callable[[], Any], str]] = deque()
        self._closed = False
        self._running_owner: str | None = None
        self._thread = threading.Thread(target=self._loop, name=name, daemon=True)
        self._thread.start()

    # --- постановка задач -----------------------------------------------------------------
    def submit(self, fn: Callable[[], Any], *, owner: str) -> Future:
        """Поставить `fn()` в COM-поток. Возвращает Future; `owner` это вкладка-владелец."""
        if not callable(fn):
            raise TypeError("fn должен быть вызываемым")
        future: Future = Future()
        with self._cond:
            if self._closed:
                raise RuntimeError("общий COM-поток остановлен")
            self._tasks.append((future, fn, owner))
            self._cond.notify()
        return future

    def call(self, fn: Callable[[], Any], owner: str, timeout: float | None = None) -> Any:
        """Выполнить `fn()` в COM-потоке и дождаться результата.

        Если вызов уже идёт на COM-потоке (например, одна операция вызывает другую), `fn()`
        выполняется сразу: это защита от взаимоблокировки. `timeout` ограничивает только ожидание
        из чужого потока; при истечении задача отменяется, если ещё не началась.
        """
        if self.is_com_thread():
            return fn()
        future = self.submit(fn, owner=owner)
        try:
            return future.result(timeout)
        except futures.TimeoutError:
            future.cancel()  # уже выполняемую задачу COM отменить нельзя
            raise

    def cancel_owner(self, owner: str) -> int:
        """Отменить ещё НЕ начатые задачи вкладки `owner`. Возвращает их число.

        Выполняемая задача не прерывается: COM-вызов КОМПАСа безопасно отменить нельзя.
        """
        with self._cond:
            kept: deque[tuple[Future, Callable[[], Any], str]] = deque()
            cancelled: list[Future] = []
            for task in self._tasks:
                future, _fn, task_owner = task
                if task_owner == owner:
                    cancelled.append(future)
                else:
                    kept.append(task)
            self._tasks = kept
        # Future.cancel() вызывает callbacks: делаем это вне блокировки очереди.
        return sum(1 for future in cancelled if future.cancel())

    def busy_owner(self) -> str | None:
        """Владелец выполняемой сейчас задачи или None, если COM-поток свободен."""
        with self._cond:
            return self._running_owner

    def is_com_thread(self) -> bool:
        """True, если вызов идёт в этом COM-потоке (здесь можно трогать COM-объекты напрямую)."""
        return threading.current_thread() is self._thread

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    # --- подключение к КОМПАСу на COM-потоке -----------------------------------------------
    def kompas(self) -> Any:
        """Подключение к КОМПАСу, созданное и живущее на COM-потоке.

        Вызывать можно только из задачи этого потока (`submit`/`call`, фабрика `ComProxy`).
        Из потока Tk напрямую нельзя: используйте `ComProxy`, иначе COM-объект окажется не в том
        потоке. Повторные вызовы возвращают то же подключение.
        """
        if not self.is_com_thread():
            raise RuntimeError("kompas() общего COM-потока доступен только на самом COM-потоке; "
                               "из другого потока используйте ComProxy")
        if self._kompas is _MISSING:
            factory = self._kompas_factory
            if factory is None:
                from .core.kompas import connect
                factory = connect
            self._kompas = factory()
        return self._kompas

    # --- завершение ------------------------------------------------------------------------
    def shutdown(self, timeout: float = 5.0) -> None:
        """Перестать принимать задачи, дождаться уже поставленных и остановить поток.

        Повторный вызов безопасен. Из самого COM-потока не ждёт: иначе задача ждала бы сама себя.
        """
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        if not self.is_com_thread():
            self._thread.join(timeout)

    # --- внутреннее ------------------------------------------------------------------------
    def _next_task(self) -> tuple[Future, Callable[[], Any], str] | None:
        with self._cond:
            while not self._tasks and not self._closed:
                self._cond.wait()
            if not self._tasks:
                return None  # закрыт и очередь разобрана
            return self._tasks.popleft()

    def _set_running_owner(self, owner: str | None) -> None:
        with self._cond:
            self._running_owner = owner

    def _loop(self) -> None:
        with _com_apartment():
            while True:
                task = self._next_task()
                if task is None:
                    return
                future, fn, owner = task
                if not future.set_running_or_notify_cancel():
                    continue  # задачу отменили, пока она стояла в очереди
                self._set_running_owner(owner)
                try:
                    result = fn()
                except BaseException as e:  # noqa: BLE001 - ошибка задачи не должна ронять поток
                    self._set_running_owner(None)
                    future.set_exception(e)
                else:
                    # Сначала снимаем владельца: как только Future готов, поток уже не должен
                    # выглядеть занятым для busy_owner().
                    self._set_running_owner(None)
                    future.set_result(result)


class ComProxy:
    """Прозрачный доступ к объекту, живущему на COM-потоке, из любого другого потока.

    `obj_factory` вызывается один раз на COM-потоке и даёт настоящий объект. Дальше:

        k = ComProxy(com.kompas, owner="catalog")
        k.version                       # свойство читается на COM-потоке, вернёт кортеж
        k.new_document(constants.ksDocumentPart)
        doc = k.active_document         # COM-объект возвращается тоже как ComProxy
        doc.Name                        # следующий вызов уходит в тот же поток

    Синхронно: вызывающий поток ждёт завершения COM-вызова. Долгие операции из Tk нужно
    выполнять в рабочем потоке (`WindowBase.run_in_background`), а не через proxy в обработчике
    кнопки, иначе интерфейс будет ждать КОМПАС. `timeout` (секунды) можно задать на proxy.

    Ограничения:
      * обычные данные (числа, строки, кортежи, списки, словари, даты) возвращаются как есть;
        любой другой не-None объект, включая COM-метод, оборачивается в ComProxy: метод
        вызывается через `proxy.Method(...)`, а COM-объект открывается по атрибутам;
      * `is` и `==` между proxy не сравнивают сами COM-объекты: два обращения к одному объекту
        дают две обёртки. Для проверки «пусто» используется bool(proxy);
      * события COM, подписки и асинхронные вызовы не поддерживаются;
      * приватные имена (`_...`) принадлежат самой обёртке, а не COM-объекту;
      * аргумент-ComProxy подставляется в вызов как настоящий объект только если он живёт
        в том же COM-потоке.
    """

    def __init__(self, obj_factory: Callable[[], Any], owner: str = "mod", *,
                 thread: SharedComThread | None = None, timeout: float | None = None) -> None:
        if not callable(obj_factory):
            raise TypeError("obj_factory должен быть вызываемым")
        self._factory = obj_factory
        self._owner = owner
        self._thread = thread if thread is not None else get_com_thread()
        self._timeout = timeout
        self._obj: Any = _MISSING
        self._lock = threading.RLock()

    # --- доступ к объекту на COM-потоке ----------------------------------------------------
    def _get_obj(self) -> Any:
        if not self._thread.is_com_thread():
            raise RuntimeError("COM-объект доступен только на общем COM-потоке")
        if self._obj is _MISSING:
            with self._lock:
                if self._obj is _MISSING:
                    value = self._factory()
                    if isinstance(value, ComProxy):
                        if value._thread is not self._thread:
                            raise RuntimeError("фабрика вернула ComProxy другого COM-потока")
                        value = value._get_obj()
                    self._obj = value
        return self._obj

    def _call(self, fn: Callable[[], Any]) -> Any:
        return self._thread.call(fn, self._owner, self._timeout)

    def _call_wrapped(self, fn: Callable[[], Any]) -> Any:
        """Вызвать fn() на COM-потоке и обернуть результат там же: COM-указатель не передаётся в Tk."""
        return self._call(lambda: self._wrap(fn()))

    def _resolve(self, value: Any) -> Any:
        """Аргумент вызова: ComProxy заменяется настоящим объектом (на COM-потоке)."""
        if isinstance(value, ComProxy):
            if value._thread is self._thread:
                return value._get_obj()
            return value._thread.call(value._get_obj, value._owner, value._timeout)
        if isinstance(value, list):
            return [self._resolve(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._resolve(item) for item in value)
        if isinstance(value, dict):
            return {key: self._resolve(item) for key, item in value.items()}
        return value

    def _wrap(self, value: Any) -> Any:
        if isinstance(value, ComProxy):
            return value
        if isinstance(value, list):
            return [self._wrap(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._wrap(item) for item in value)
        if isinstance(value, dict):
            return {self._wrap(key): self._wrap(item) for key, item in value.items()}
        if isinstance(value, _PLAIN_TYPES):
            return value
        return ComProxy(lambda: value, owner=self._owner, thread=self._thread, timeout=self._timeout)

    # --- обычные атрибуты COM-объекта ------------------------------------------------------
    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._call_wrapped(lambda: getattr(self._get_obj(), name))

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self._call(lambda: setattr(self._get_obj(), name, self._resolve(value)))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Вызвать COM-метод: `proxy.SomeMethod(arg)` это ComProxy метода и его `__call__`."""
        def run() -> Any:
            target = self._get_obj()
            if not callable(target):
                raise TypeError(f"{target!r} не является методом")
            return target(
                *(self._resolve(arg) for arg in args),
                **{key: self._resolve(value) for key, value in kwargs.items()},
            )

        return self._call_wrapped(run)

    def __bool__(self) -> bool:
        return bool(self._call(lambda: bool(self._get_obj())))

    def __len__(self) -> int:
        return int(self._call(lambda: len(self._get_obj())))

    def __iter__(self) -> Iterator[Any]:
        return iter(self._call_wrapped(lambda: list(self._get_obj())))

    def __getitem__(self, index: Any) -> Any:
        return self._call_wrapped(lambda: self._get_obj()[index])

    def __str__(self) -> str:
        return str(self._call(lambda: str(self._get_obj())))

    def __repr__(self) -> str:
        return f"ComProxy(owner={self._owner!r})"


class Watchdog:
    """Сторож главного потока: `ping()` вызывается из `root.after()`, молчание означает зависание.

    Окно хаба делает так:

        watchdog = Watchdog(threshold=2.0, on_stall=lambda owner: win.log(owner or "интерфейс"))
        def tick():
            watchdog.ping()
            root.after(250, tick)
        tick()

    Первый `ping()` запускает фоновый поток. Если между ping проходит больше `threshold` секунд,
    `on_stall(owner)` вызывается ОДИН раз за эпизод, в фоновом потоке. `owner` это `busy_owner()`
    общего COM-потока (что сейчас выполняется) или None, если COM-поток свободен. После нового
    ping сторож снова вооружён. Виджеты Tk из `on_stall` трогать нельзя: передайте функцию, которая
    кладёт сообщение в очередь окна (`WindowBase.post` / `log`).
    """

    def __init__(self, threshold: float = 2.0, on_stall: Callable[[str | None], Any] | None = None, *,
                 busy_owner: Callable[[], str | None] | None = None) -> None:
        if threshold <= 0:
            raise ValueError("threshold должен быть больше нуля")
        self.threshold = float(threshold)
        self.on_stall = on_stall
        self._busy_owner = busy_owner if busy_owner is not None else _peek_busy_owner
        self._cond = threading.Condition()
        self._last_ping: float | None = None
        self._stalled = False
        self._stopped = False
        self._thread: threading.Thread | None = None

    @property
    def stalled(self) -> bool:
        """True, пока текущий эпизод молчания уже сообщён (до следующего `ping()`)."""
        with self._cond:
            return self._stalled

    def ping(self) -> None:
        """Отметить, что главный поток жив. Обычно вызывается из обработчика `after()`."""
        with self._cond:
            if self._stopped:
                return
            self._last_ping = time.monotonic()
            self._stalled = False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="mkga-ui-watchdog", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def stop(self, timeout: float = 1.0) -> None:
        """Остановить сторожевой поток (повторный вызов безопасен)."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self) -> None:
        interval = max(0.02, min(0.25, self.threshold / 4))
        while True:
            with self._cond:
                if self._stopped:
                    return
                last = self._last_ping
                now = time.monotonic()
                if last is None:
                    self._cond.wait(interval)
                    continue
                remaining = self.threshold - (now - last)
                if remaining > 0:
                    self._cond.wait(min(interval, remaining))
                    continue
                if self._stalled:
                    self._cond.wait(interval)
                    continue
                self._stalled = True
            try:
                owner = self._busy_owner()
            except Exception:  # noqa: BLE001 - сторож не должен умереть от источника владельца
                owner = None
            if self.on_stall is not None:
                try:
                    self.on_stall(owner)
                except Exception:  # noqa: BLE001 - ошибка обработчика не глушит сторож
                    pass


def _peek_busy_owner() -> str | None:
    """Владелец общей COM-задачи, не создавая COM-поток, если его ещё нет."""
    with _shared_lock:
        thread = _shared_thread
    return thread.busy_owner() if thread is not None else None


def get_com_thread() -> SharedComThread:
    """Общий COM-поток процесса: создать при первом обращении, дальше возвращать тот же.

    После полного `shutdown()` следующий вызов создаст новый поток. Если старый ещё завершается
    (зависшая COM-задача), возвращается он же: два COM-потока в одном процессе не создаются.
    """
    global _shared_thread
    with _shared_lock:
        if _shared_thread is None:
            _shared_thread = SharedComThread()
        elif _shared_thread.closed and not _shared_thread.is_alive():
            _shared_thread = SharedComThread()
        return _shared_thread


__all__ = ["ComProxy", "SharedComThread", "Watchdog", "get_com_thread"]