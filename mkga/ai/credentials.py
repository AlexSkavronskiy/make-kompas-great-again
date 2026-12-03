"""Ключи API провайдеров ИИ: только Диспетчер учётных данных Windows.

Запись имеет имя ``MKGA/<имя провайдера>`` (например, ``MKGA/DeepSeek``), тип ``CRED_TYPE_GENERIC``,
хранение ``CRED_PERSIST_LOCAL_MACHINE`` (доступна только этому пользователю Windows), открытое поле
``UserName`` = ``MKGA``, секрет — ключ в кодировке UTF-8.

Ключ никогда не попадает в ``providers.json``, журналы, ``repr()``, файлы переписки и тексты ошибок:
:class:`KeyStoreError` собирается так, что секрет в сообщение не подставляется, а если сломанное
хранилище само подставило ключ в текст ошибки — он заменяется на :data:`MASK`.

Хранилища:

* :class:`WindowsKeyStore` — обычная работа в Windows (``advapi32`` через ``ctypes``);
* :class:`MemoryKeyStore` — не Windows (CI, Linux) и тесты окон: ключи живут только в памяти процесса;
* :func:`default_store` — хранилище этого процесса, создаётся один раз.
"""

from __future__ import annotations

import os
import threading
import unicodedata

__all__ = [
    "KeyStoreError", "KeyStore", "WindowsKeyStore", "MemoryKeyStore", "default_store",
    "check_provider", "PREFIX", "USER_NAME", "MAX_NAME", "MAX_KEY_BYTES", "MASK",
]

#: Префикс имён записей в Диспетчере учётных данных.
PREFIX = "MKGA/"
#: Открытое имя пользователя в записи (не секрет, нужно только для порядка).
USER_NAME = "MKGA"
#: Ограничение Диспетчера учётных данных на размер секрета, байт.
MAX_KEY_BYTES = 2560
#: Ограничение на длину имени провайдера, символов.
MAX_NAME = 100
#: Чем заменяется ключ, если он всё-таки оказался в тексте ошибки.
MASK = "<ключ скрыт>"


class KeyStoreError(RuntimeError):
    """Не удалось прочитать, сохранить или удалить ключ (текст понятен пользователю и не содержит ключ)."""


def check_provider(provider: object) -> str:
    """Проверить имя провайдера; вернуть его без пробелов по краям.

    Имя должно быть непустой строкой не длиннее :data:`MAX_NAME` символов без управляющих символов,
    иначе :class:`ValueError`.
    """
    if not isinstance(provider, str):
        raise ValueError("Имя провайдера должно быть строкой")
    name = provider.strip()
    if not name:
        raise ValueError("Имя провайдера не может быть пустым")
    if len(name) > MAX_NAME:
        raise ValueError(f"Имя провайдера длиннее {MAX_NAME} символов")
    for char in name:
        if unicodedata.category(char) == "Cc":
            raise ValueError("Имя провайдера не должно содержать управляющих символов")
    return name


def _mask(text: str, secret: str | None) -> str:
    """Убрать секрет из текста (и его escape-вариант), если он туда случайно попал."""
    if secret:
        text = text.replace(secret, MASK)
        escaped = secret.encode("unicode_escape").decode("ascii", "replace")
        if escaped and escaped != secret:
            text = text.replace(escaped, MASK)
    return text


class KeyStore:
    """Общий контракт хранилища ключей.

    Наследники реализуют три операции низкого уровня: :meth:`_read`, :meth:`_write`, :meth:`_delete`.
    Имя провайдера проверяется во всех открытых методах (см. :func:`check_provider`), пустой ключ в
    :meth:`set` удаляет запись. Тексты ошибок никогда не содержат ключ.
    """

    #: Предел размера ключа в байтах UTF-8 (ограничение Диспетчера учётных данных Windows).
    MAX_BLOB = MAX_KEY_BYTES

    def __init__(self, prefix: str = PREFIX) -> None:
        self.prefix = prefix

    # --- низкий уровень: переопределяют наследники -------------------------------------
    def _read(self, target: str) -> bytes | None:
        """Секрет записи `target` в UTF-8 или None, если записи нет."""
        raise NotImplementedError

    def _write(self, target: str, data: bytes) -> None:
        """Записать секрет `data` (UTF-8) в запись `target`."""
        raise NotImplementedError

    def _delete(self, target: str) -> bool:
        """Удалить запись `target`; True, если она была."""
        raise NotImplementedError

    # --- служебное ----------------------------------------------------------------------
    def _target(self, provider: str) -> str:
        """Полное имя записи в хранилище: ``MKGA/<провайдер>``."""
        return f"{self.prefix}{provider}"

    def _run(self, action: str, secret: str | None, func, *args):
        """Вызвать операцию низкого уровня, превратив любую ошибку в KeyStoreError без секрета."""
        try:
            return func(*args)
        except KeyStoreError as exc:
            text = _mask(str(exc), secret).strip() or f"Не удалось {action}"
            raise KeyStoreError(text) from None
        except Exception as exc:  # noqa: BLE001 - наружу отдаём понятную ошибку без секрета
            detail = str(exc).strip()
            text = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
            raise KeyStoreError(_mask(f"Не удалось {action}: {text}", secret)) from None

    # --- открытый контракт --------------------------------------------------------------
    def get(self, provider: str) -> str | None:
        """Ключ провайдера или None, если он не сохранён."""
        name = check_provider(provider)
        target = self._target(name)
        data = self._run(f"прочитать ключ «{name}»", None, self._read, target)
        if data is None:
            return None
        try:
            return bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            raise KeyStoreError(
                f"Запись «{target}» повреждена: ключ не является текстом UTF-8") from None

    def set(self, provider: str, key: str) -> None:
        """Сохранить ключ провайдера. Пустая строка удаляет запись."""
        name = check_provider(provider)
        if not isinstance(key, str):
            raise ValueError("Ключ должен быть строкой")
        if not key:
            self.delete(name)
            return
        data = key.encode("utf-8")
        if len(data) > self.MAX_BLOB:
            raise KeyStoreError(
                f"Ключ не помещается в хранилище: {len(data)} байт при пределе {self.MAX_BLOB}")
        self._run(f"сохранить ключ «{name}»", key, self._write, self._target(name), data)

    def delete(self, provider: str) -> bool:
        """Удалить ключ провайдера; True, если запись была."""
        name = check_provider(provider)
        return bool(self._run(f"удалить ключ «{name}»", None, self._delete, self._target(name)))

    def has(self, provider: str) -> bool:
        """Сохранён ли ключ провайдера."""
        return self.get(provider) is not None

    def __repr__(self) -> str:
        return f"{type(self).__name__}(prefix={self.prefix!r})"


class MemoryKeyStore(KeyStore):
    """Ключи в памяти процесса (не Windows и тесты окон). Потокобезопасно, ``repr`` ключи не показывает."""

    def __init__(self, prefix: str = PREFIX) -> None:
        super().__init__(prefix)
        self._items: dict[str, str] = {}
        self._lock = threading.Lock()

    def _read(self, target: str) -> bytes | None:
        with self._lock:
            value = self._items.get(target)
        return None if value is None else value.encode("utf-8")

    def _write(self, target: str, data: bytes) -> None:
        value = bytes(data).decode("utf-8")
        with self._lock:
            self._items[target] = value

    def _delete(self, target: str) -> bool:
        with self._lock:
            return self._items.pop(target, None) is not None

    def clear(self) -> None:
        """Забыть все ключи (для тестов)."""
        with self._lock:
            self._items.clear()

    def __repr__(self) -> str:
        # len() словаря атомарен, блокировка здесь не нужна
        return f"MemoryKeyStore(prefix={self.prefix!r}, записей: {len(self._items)})"


class WindowsKeyStore(KeyStore):
    """Диспетчер учётных данных Windows (``advapi32`` через ``ctypes``).

    Префикс имени задаётся в конструкторе, чтобы тесты могли писать в собственные записи
    (``MKGA-test-<uuid>/...``) и не трогать настоящие ключи.
    """

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    def __init__(self, prefix: str = PREFIX) -> None:
        super().__init__(prefix)
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                        ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                        ("UserName", wintypes.LPWSTR)]

        self._ctypes = ctypes
        self._CRED = CREDENTIALW
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        p_cred = ctypes.POINTER(CREDENTIALW)

        self._write_fn = adv.CredWriteW
        self._write_fn.argtypes = [p_cred, wintypes.DWORD]
        self._write_fn.restype = wintypes.BOOL

        self._read_fn = adv.CredReadW
        self._read_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.POINTER(p_cred)]
        self._read_fn.restype = wintypes.BOOL

        self._delete_fn = adv.CredDeleteW
        self._delete_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._delete_fn.restype = wintypes.BOOL

        self._free = adv.CredFree
        self._free.argtypes = [ctypes.c_void_p]
        self._free.restype = None

    # --- служебное ----------------------------------------------------------------------
    def _error(self, what: str, code: int | None = None) -> KeyStoreError:
        """Ошибка Диспетчера учётных данных; в тексте только действие и код, без ключа."""
        if code is None:
            code = self._ctypes.get_last_error()
        return KeyStoreError(f"Диспетчер учётных данных Windows: не удалось {what} (код {code})")

    # --- операции низкого уровня ---------------------------------------------------------
    def _read(self, target: str) -> bytes | None:
        ctypes = self._ctypes
        cred = ctypes.POINTER(self._CRED)()
        if not self._read_fn(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(cred)):
            code = ctypes.get_last_error()
            if code == self.ERROR_NOT_FOUND:
                return None
            raise self._error("прочитать ключ", code)
        try:
            item = cred.contents
            size = int(item.CredentialBlobSize)
            if size <= 0 or not item.CredentialBlob:
                return b""
            return ctypes.string_at(item.CredentialBlob, size)
        finally:
            self._free(cred)

    def _write(self, target: str, data: bytes) -> None:
        ctypes = self._ctypes
        data = bytes(data)
        if len(data) > self.MAX_BLOB:
            # защита на случай вызова в обход KeyStore.set; ключ в текст не попадает
            raise KeyStoreError(
                f"Ключ не помещается в Диспетчер учётных данных Windows: "
                f"{len(data)} байт при пределе {self.MAX_BLOB}")
        buffer = (ctypes.c_ubyte * max(len(data), 1)).from_buffer_copy(data or b"\x00")
        cred = self._CRED()
        cred.Flags = 0
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = None
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.AttributeCount = 0
        cred.Attributes = None
        cred.TargetAlias = None
        cred.UserName = USER_NAME
        if not self._write_fn(ctypes.byref(cred), 0):
            raise self._error("сохранить ключ")

    def _delete(self, target: str) -> bool:
        if self._delete_fn(target, self.CRED_TYPE_GENERIC, 0):
            return True
        code = self._ctypes.get_last_error()
        if code == self.ERROR_NOT_FOUND:
            return False
        raise self._error("удалить ключ", code)


_DEFAULT: KeyStore | None = None
_DEFAULT_LOCK = threading.Lock()


def default_store() -> KeyStore:
    """Хранилище этого процесса: Диспетчер учётных данных в Windows, иначе память.

    Создаётся один раз (синглтон): окно чата и провайдеры видят одни и те же ключи.
    """
    global _DEFAULT
    if _DEFAULT is None:
        with _DEFAULT_LOCK:
            if _DEFAULT is None:
                _DEFAULT = WindowsKeyStore() if os.name == "nt" else MemoryKeyStore()
    return _DEFAULT
