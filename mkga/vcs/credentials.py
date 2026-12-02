"""Учётные записи GitHub и GitLab для мода «GitCAD» (задача A11).

Токен доступа хранится **только в Диспетчере учётных данных Windows** (Credential Manager, `CredWriteW` /
`CredReadW` / `CredEnumerateW` / `CredDeleteW` через `ctypes`), запись с именем `MKGA:vcs:<хост>:<логин>`.
Токен не пишется в файлы, журналы, `.git/config`, адрес remote и командную строку git: git получает его через
помощника `mkga vcs credential get` (`mkga/vcs/cli.py`), который читает эту запись и отвечает git в stdout.

Что лежит в записи:

- секрет (`CredentialBlob`, UTF-8 JSON): `{"token": ..., "refresh_token": ..., "expires_at": ...}`; у GitLab
  токен входа через браузер живёт 2 часа и обновляется по `refresh_token`;
- открытые поля (`Comment`, JSON): вид сервиса (`github`/`gitlab`), адрес сайта, логин и способ входа.

Хранилища: `WindowsCredentialStore` (обычная работа), `MemoryCredentialStore` (не Windows: в памяти процесса) и
`FileCredentialStore` только для тестов: включается переменной `MKGA_TEST_CREDENTIALS_FILE` (тогда помощник,
запущенный git-ом отдельным процессом, видит те же записи, а Диспетчер учётных данных разработчика не трогается).
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

#: Префикс имён записей в Диспетчере учётных данных.
PREFIX = "MKGA:vcs:"
#: Переменная окружения тестов: файл с записями вместо Диспетчера учётных данных (никогда в обычной работе).
TEST_FILE_ENV = "MKGA_TEST_CREDENTIALS_FILE"
GITHUB, GITLAB = "github", "gitlab"


class CredentialError(RuntimeError):
    """Не удалось прочитать или сохранить учётную запись (текст понятен пользователю)."""


@dataclass
class Account:
    """Открытая часть учётной записи (без токена): её можно показывать и писать в журнал."""
    kind: str            # github | gitlab
    host: str            # github.com, gitlab.com, git.company.ru (с портом, если он не стандартный)
    login: str
    web_url: str         # https://github.com, https://gitlab.com, https://git.company.ru
    method: str = "token"    # token | device
    active: bool = field(default=False, compare=False)   # этот вход git и окно берут для сайта по умолчанию

    @property
    def title(self) -> str:
        service = "GitHub" if self.kind == GITHUB else "GitLab"
        return f"{service} ({self.host}): {self.login}"


@dataclass
class Secret:
    """Секрет учётной записи. `__repr__` скрывает токен: случайный print не покажет его."""
    token: str
    refresh_token: str | None = None
    expires_at: float | None = None     # время Unix, None: не истекает

    def __repr__(self) -> str:
        return f"Secret(token=<скрыт>, refresh={'есть' if self.refresh_token else 'нет'}, expires_at={self.expires_at})"

    def expired(self, margin: float = 60) -> bool:
        return self.expires_at is not None and time.time() + margin >= self.expires_at


def target_name(host: str, login: str) -> str:
    return f"{PREFIX}{host.lower()}:{login}"


def _check(account: Account, secret: Secret) -> None:
    if account.kind not in (GITHUB, GITLAB):
        raise CredentialError(f"неизвестный вид сервиса: {account.kind!r}")
    if not account.host or not account.login or ":" in account.login:
        raise CredentialError("у учётной записи должны быть хост и логин")
    if not secret.token or any(ch in secret.token for ch in "\r\n\0"):
        raise CredentialError("пустой или неверный токен")


def _secret_json(secret: Secret) -> str:
    return json.dumps({"token": secret.token, "refresh_token": secret.refresh_token,
                       "expires_at": secret.expires_at}, ensure_ascii=False)


def _secret_from(text: str) -> Secret:
    data = json.loads(text)
    return Secret(token=str(data["token"]), refresh_token=data.get("refresh_token") or None,
                  expires_at=data.get("expires_at"))


def _account_from(comment: str, host: str, login: str) -> Account:
    try:
        data = json.loads(comment or "{}")
    except ValueError:
        data = {}
    kind = data.get("kind") or (GITHUB if host == "github.com" else GITLAB)
    return Account(kind=kind, host=host, login=login, web_url=data.get("web_url") or f"https://{host}",
                   method=data.get("method") or "token", active=bool(data.get("active")))


def _comment(account: Account) -> str:
    data = asdict(account)
    data.pop("host"), data.pop("login")
    return json.dumps(data, ensure_ascii=False)


class CredentialStore:
    """Общий контракт хранилищ: сохранить, найти по хосту, перечислить, удалить."""

    def _write(self, target: str, login: str, comment: str, blob: str) -> None:
        raise NotImplementedError

    def _read_all(self) -> list[tuple[str, str, str, str]]:
        """[(имя записи, логин, comment, blob)] только записей MKGA:vcs."""
        raise NotImplementedError

    def _delete(self, target: str) -> bool:
        raise NotImplementedError

    # --- общее ------------------------------------------------------------------------
    def save(self, account: Account, secret: Secret, *, make_active: bool = True) -> None:
        """Сохранить или заменить учётную запись хоста и логина; новый вход становится основным для сайта."""
        _check(account, secret)
        self._write(target_name(account.host, account.login), account.login, _comment(account), _secret_json(secret))
        if make_active:
            self.set_active(account.host, account.login)

    def set_active(self, host: str, login: str) -> None:
        """Быстрая смена аккаунта: этот логин становится основным для сайта (его берут git и окно)."""
        host = host.lower()
        for target, user, comment, blob in self._read_all():
            if target[len(PREFIX):].rsplit(":", 1)[0] != host:
                continue
            account = _account_from(comment, host, user)
            want = user == login
            if account.active != want:
                account.active = want
                self._write(target, user, _comment(account), blob)

    def accounts(self) -> list[Account]:
        """Все учётные записи MKGA (без токенов), по хосту и логину."""
        out = []
        for target, login, comment, _blob in self._read_all():
            host = target[len(PREFIX):].rsplit(":", 1)[0]
            out.append(_account_from(comment, host, login))
        return sorted(out, key=lambda a: (a.host, a.login))

    def load(self, host: str, login: str | None = None) -> tuple[Account, Secret] | None:
        """Учётная запись хоста (и логина, если задан) с секретом или None."""
        host = host.lower()
        found = []
        for target, user, comment, blob in self._read_all():
            t_host = target[len(PREFIX):].rsplit(":", 1)[0]
            if t_host != host or (login and user != login):
                continue
            try:
                found.append((_account_from(comment, t_host, user), _secret_from(blob)))
            except (ValueError, KeyError, TypeError):
                raise CredentialError(f"запись {target} в Диспетчере учётных данных повреждена: войдите заново") \
                    from None
        if not found:
            return None
        found.sort(key=lambda pair: (not pair[0].active, pair[0].login))     # основной вход первым
        return found[0]

    def delete(self, host: str, login: str) -> bool:
        """Удалить запись («Выйти»). True, если она была."""
        return self._delete(target_name(host, login))


class MemoryCredentialStore(CredentialStore):
    """В памяти процесса (не Windows и тесты окон)."""

    def __init__(self):
        self._items: dict[str, tuple[str, str, str]] = {}
        self._lock = threading.Lock()

    def _write(self, target, login, comment, blob):
        with self._lock:
            self._items[target] = (login, comment, blob)

    def _read_all(self):
        with self._lock:
            return [(t, *v) for t, v in self._items.items()]

    def _delete(self, target):
        with self._lock:
            return self._items.pop(target, None) is not None


class FileCredentialStore(CredentialStore):
    """ТОЛЬКО ДЛЯ ТЕСТОВ: записи в JSON-файле (помощник git в отдельном процессе видит их). Токены открытым текстом."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, target, login, comment, blob):
        data = self._load()
        data[target] = [login, comment, blob]
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def _read_all(self):
        return [(t, *v) for t, v in self._load().items() if t.startswith(PREFIX)]

    def _delete(self, target):
        data = self._load()
        if data.pop(target, None) is None:
            return False
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return True


class WindowsCredentialStore(CredentialStore):
    """Диспетчер учётных данных Windows (тип GENERIC, хранение LOCAL_MACHINE: только этот пользователь Windows)."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168
    MAX_BLOB = 5 * 512

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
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
        self._enum_fn = adv.CredEnumerateW
        self._enum_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                  ctypes.POINTER(ctypes.POINTER(p_cred))]
        self._enum_fn.restype = wintypes.BOOL
        self._delete_fn = adv.CredDeleteW
        self._delete_fn.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._delete_fn.restype = wintypes.BOOL
        self._free = adv.CredFree
        self._free.argtypes = [ctypes.c_void_p]
        self._free.restype = None

    def _error(self, what: str) -> CredentialError:
        code = self._ctypes.get_last_error()
        return CredentialError(f"Диспетчер учётных данных Windows: не удалось {what} (код {code})")

    def _write(self, target, login, comment, blob):
        ctypes = self._ctypes
        data = blob.encode("utf-8")
        if len(data) > self.MAX_BLOB:
            raise CredentialError("токен слишком длинный для Диспетчера учётных данных Windows")
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        cred = self._CRED()
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = comment
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = login
        if not self._write_fn(ctypes.byref(cred), 0):
            raise self._error("сохранить токен")

    def _read_all(self):
        ctypes = self._ctypes
        from ctypes import wintypes
        count = wintypes.DWORD(0)
        arr = ctypes.POINTER(ctypes.POINTER(self._CRED))()
        if not self._enum_fn(PREFIX + "*", 0, ctypes.byref(count), ctypes.byref(arr)):
            if ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return []
            raise self._error("прочитать учётные записи")
        try:
            out = []
            for i in range(count.value):
                c = arr[i].contents
                if not c.TargetName or not c.TargetName.startswith(PREFIX):
                    continue
                blob = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-8", "replace")
                out.append((c.TargetName, c.UserName or "", c.Comment or "", blob))
            return out
        finally:
            self._free(arr)

    def _delete(self, target):
        if self._delete_fn(target, self.CRED_TYPE_GENERIC, 0):
            return True
        if self._ctypes.get_last_error() == self.ERROR_NOT_FOUND:
            return False
        raise self._error("удалить токен")


_DEFAULT: CredentialStore | None = None


def default_store() -> CredentialStore:
    """Хранилище этого процесса: файл тестов (`MKGA_TEST_CREDENTIALS_FILE`), Windows или память."""
    global _DEFAULT
    test_file = os.environ.get(TEST_FILE_ENV)
    if test_file:
        return FileCredentialStore(test_file)
    if _DEFAULT is None:
        _DEFAULT = WindowsCredentialStore() if os.name == "nt" else MemoryCredentialStore()
    return _DEFAULT
