"""Один экземпляр хаба: локальный сервер команд и передача команды уже запущенному хабу (T10).

Хаб при старте поднимает `InstanceServer` на 127.0.0.1 (порт выбирает система) и записывает рядом с
пользовательскими данными `hub-instance.json`: pid, порт, секретный токен и время запуска. Повторный запуск
(например, пункт мода в меню КОМПАС) читает этот файл через `send_command` и передаёт команду первому хабу,
а не открывает второй. Если хаба нет или файл остался от завершившегося процесса, `acquire_or_forward`
запускает новый сервер.

Файл пишется атомарно (временный файл в той же папке и os.replace), удаляется при `close()` только если
в нём всё ещё наш токен: старый сервер не удаляет запись нового. Токен обязателен в каждой команде,
неверный токен молча игнорируется. Сеть только loopback, наружу ничего не отправляется.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Mapping

INFO_FILE_NAME = "hub-instance.json"
MAX_MESSAGE_SIZE = 64 * 1024
CONNECT_TIMEOUT = 2.0
IO_TIMEOUT = 5.0
_HOST = "127.0.0.1"
_ACCEPT_TIMEOUT = 0.5
_REPLY_LIMIT = 256
_ERROR_ACCESS_DENIED = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ACQUIRE_LOCK = threading.Lock()


class _MessageTooBig(Exception):
    """Строка команды длиннее MAX_MESSAGE_SIZE."""


def app_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Папка данных MKGA: MKGA_HOME, иначе %LOCALAPPDATA%\\MKGA (не Windows: ~/.local/share/MKGA)."""
    env = os.environ if env is None else env
    override = env.get("MKGA_HOME")
    if override:
        return Path(override)
    if os.name == "nt":
        base = Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA"


def instance_info_path(env: Mapping[str, str] | None = None) -> Path:
    """Файл с адресом и токеном запущенного хаба: `<папка данных>/hub-instance.json`."""
    return app_data_dir(env) / INFO_FILE_NAME


def _read_info(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _atomic_write_json(path: Path, data: dict) -> None:
    """Записать JSON целиком: читатель видит либо старую версию файла, либо новую."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _windows_pid_alive(pid: int) -> bool:
    """Проверка процесса через OpenProcess (только Windows): os.kill(pid, 0) там может завершить процесс."""
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        handle = open_process(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            close_handle(handle)
            return True
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    except (AttributeError, OSError):
        return False


def pid_alive(pid: object) -> bool:
    """Жив ли процесс с таким pid. Не Windows: os.kill(pid, 0), Windows: OpenProcess через ctypes."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_line(sock: socket.socket, limit: int) -> bytes | None:
    """Одна строка без '\\n'; None, если соединение закрыто без данных.

    Слишком длинная строка не копится в памяти: лишнее читается до конца строки и отбрасывается,
    затем вызывается _MessageTooBig. Так ответ успевает уйти до закрытия соединения.
    """
    data = bytearray()
    too_big = False
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            if too_big:
                raise _MessageTooBig
            return bytes(data) if data else None
        if too_big:
            if b"\n" in chunk:
                raise _MessageTooBig
            continue
        data.extend(chunk)
        pos = data.find(b"\n")
        if pos >= 0:
            if pos > limit:
                raise _MessageTooBig
            return bytes(data[:pos])
        if len(data) > limit:
            too_big = True
            data.clear()


class InstanceServer:
    """Сервер команд одного хаба: loopback, однострочный JSON, проверка токена."""

    def __init__(self, on_command: Callable[[dict], object] | None = None,
                 info_path: str | Path | None = None, *, timeout: float = IO_TIMEOUT):
        self.info_path = Path(info_path) if info_path is not None else instance_info_path()
        self.timeout = timeout
        self.pid = os.getpid()
        self.port = 0
        self.token = secrets.token_hex(16)
        self.started = time.time()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._handler_lock = threading.Lock()
        self._pending: list[dict] = []
        self._on_command = on_command
        self._thread: threading.Thread | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind((_HOST, 0))
            self._sock.listen(8)
            self._sock.settimeout(_ACCEPT_TIMEOUT)
        except BaseException:
            self._sock.close()
            raise
        self.port = int(self._sock.getsockname()[1])
        try:
            _atomic_write_json(self.info_path, self.info())
        except BaseException:
            self._sock.close()
            raise
        self._thread = threading.Thread(target=self._serve, name="mkga-hub-instance", daemon=True)
        self._thread.start()

    def info(self) -> dict:
        """Содержимое hub-instance.json для этого сервера."""
        return {"pid": self.pid, "port": self.port, "token": self.token, "started": self.started}

    @property
    def on_command(self) -> Callable[[dict], object] | None:
        with self._handler_lock:
            return self._on_command

    @on_command.setter
    def on_command(self, handler: Callable[[dict], object] | None) -> None:
        """Назначить обработчик и сразу передать ему команды, пришедшие до создания окна хаба."""
        with self._handler_lock:
            self._on_command = handler
            pending, self._pending = self._pending, []
        if handler is not None:
            for cmd in pending:
                handler(cmd)

    def _dispatch(self, cmd: dict) -> None:
        with self._handler_lock:
            handler = self._on_command
            if handler is None:
                self._pending.append(cmd)              # хаб ещё строится: команда не потеряется
                return
        handler(cmd)

    def _serve(self) -> None:
        while not self._closed.is_set():
            try:
                conn, _address = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), name="mkga-hub-command", daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            with conn:
                conn.settimeout(self.timeout)
                try:
                    raw = _read_line(conn, MAX_MESSAGE_SIZE)
                except _MessageTooBig:
                    self._reply(conn, "error")
                    return
                except OSError:
                    return
                if raw is None:
                    return
                try:
                    cmd = json.loads(raw.decode("utf-8"))
                except (UnicodeError, ValueError):
                    self._reply(conn, "error")
                    return
                if not isinstance(cmd, dict):
                    self._reply(conn, "error")
                    return
                token = cmd.get("token")
                if not isinstance(token, str):
                    return
                if not secrets.compare_digest(token.encode("utf-8"), self.token.encode("ascii")):
                    return                                      # чужой токен: молча игнорируем
                try:
                    self._dispatch(cmd)                      # вызывается из потока сервера
                except Exception:
                    self._reply(conn, "error")
                    return
                self._reply(conn, "ok")
        except OSError:
            return

    @staticmethod
    def _reply(conn: socket.socket, text: str) -> None:
        try:
            conn.sendall(text.encode("ascii") + b"\n")
        except OSError:
            pass

    def _remove_info(self) -> None:
        info = _read_info(self.info_path)
        if not info or info.get("token") != self.token or info.get("pid") != self.pid:
            return                                              # в файле уже другой хаб
        try:
            self.info_path.unlink()
        except OSError:
            pass

    def close(self) -> None:
        """Остановить сервер и удалить свой hub-instance.json. Повторный вызов безопасен."""
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2.0)
            self._remove_info()

    def __enter__(self) -> "InstanceServer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def send_command(cmd: dict, timeout: float = CONNECT_TIMEOUT, *,
                 info_path: str | Path | None = None) -> bool:
    """Передать команду запущенному хабу. False, если его нет или он не принял команду.

    Просроченный файл не удаляется: новый хаб просто перезапишет его при старте.
    """
    if not isinstance(cmd, dict):
        return False
    path = Path(info_path) if info_path is not None else instance_info_path()
    info = _read_info(path)
    if info is None:
        return False
    pid, port, token = info.get("pid"), info.get("port"), info.get("token")
    if not pid_alive(pid):
        return False
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        return False
    if not isinstance(token, str) or not token:
        return False
    message = dict(cmd)
    message["token"] = token
    try:
        line = json.dumps(message, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError):
        return False
    if len(line) > MAX_MESSAGE_SIZE:
        return False
    payload = line + b"\n"
    try:
        with socket.create_connection((_HOST, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(payload)
            reply = _read_line(sock, _REPLY_LIMIT)
    except (OSError, _MessageTooBig):
        return False
    return reply is not None and reply.strip() == b"ok"


def acquire_or_forward(cmd: dict, on_command: Callable[[dict], object] | None = None, *,
                       timeout: float = CONNECT_TIMEOUT,
                       info_path: str | Path | None = None) -> InstanceServer | None:
    """Если хаб уже запущен и принял команду, вернуть None. Иначе запустить и вернуть новый сервер.

    Блокировка внутри процесса не даёт двум потокам одновременно решить, что хаба нет, и поднять два сервера.
    """
    with _ACQUIRE_LOCK:
        if send_command(cmd, timeout=timeout, info_path=info_path):
            return None
        return InstanceServer(on_command, info_path=info_path)