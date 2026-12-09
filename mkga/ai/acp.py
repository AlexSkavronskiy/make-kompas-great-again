"""Клиент ACP (Agent Client Protocol): Claude Code, Codex, Antigravity и другие агенты в окне «ИИ-агент».

Как в SolidCraft и Zed: MKGA не продаёт и не перепродаёт подписку и не видит её токенов. Агент — это программа
пользователя (адаптер ACP к его Claude Code или Codex, нативный Antigravity CLI), вход выполняется в самом агенте
(его вход по подписке или его ключ). MKGA запускает агента дочерним процессом и говорит с ним по ACP: JSON-RPC 2.0,
одно сообщение на строку, stdin/stdout. Инструменты MKGA агент получает как обычный MCP-сервер
(`mcp_servers` в `session/new`), значит запись файлов идёт тем же путём, что у внешнего клиента: окно подтверждения,
сессия отката.

Спецификация: https://agentclientprotocol.com (версия протокола 1). Клиент объявляет fs и terminal как
неподдерживаемые: файлы и команды агент выполняет сам, но каждое действие спрашивает через
`session/request_permission`, а окно показывает человеку кнопки агента (разрешить один раз, всегда, отклонить).

Окно работает только с этим модулем; модуль ничего не знает про tkinter.
"""

from __future__ import annotations

import base64
import collections
import json
import ntpath
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import acp_images

PROTOCOL_VERSION = 1
AUTH_REQUIRED = -32000          # код ошибки ACP «нужен вход»
CLIENT_INFO = {"name": "mkga", "title": "MKGA", "version": "1"}


class AcpError(Exception):
    """Ошибка агента ACP с понятным человеку текстом.

    kind: "missing"  — адаптер не установлен (окно покажет команду установки);
          "auth"     — агент требует вход (окно покажет способы входа из `AcpSession.auth_methods`);
          "exited"   — процесс агента завершился (текст включает хвост stderr);
          "timeout"  — агент не ответил вовремя;
          "protocol" — ответ не по протоколу или JSON-RPC ошибка;
          "other".
    """

    def __init__(self, message: str, kind: str = "other", *, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.data = data


@dataclass(frozen=True)
class AgentSpec:
    """Известный агент ACP.

    `package` пустой означает нативный исполняемый файл (например, `agy`), а не npm-адаптер: npm и Node.js
    для него не нужны. `args` добавляются после исполняемого файла (у Antigravity это `acp`).
    `default_paths` это запасные пути на Windows (`%LOCALAPPDATA%\\agy\\bin\\agy.exe`), переменные
    окружения раскрываются, несуществующий файл пропускается.
    """

    id: str              # "claude-code"
    title: str           # "Claude Code"
    package: str = ""    # пакет npm адаптера; "" для нативного исполняемого файла
    bin: str = ""        # имя исполняемого файла адаптера (из `bin` пакета) или нативной программы
    install: str = ""    # команда установки, которую человек выполняет сам (окно даёт «Копировать»)
    account: str = ""    # чем входить: подписка или ключ, для подсказки
    login: str = ""      # что сделать для входа, если агент сам не предлагает способов входа
    args: tuple[str, ...] = ()            # аргументы после исполняемого файла
    default_paths: tuple[str, ...] = ()   # запасные пути Windows, переменные окружения раскрываются


AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        id="claude-code", title="Claude Code",
        package="@agentclientprotocol/claude-agent-acp", bin="claude-agent-acp",
        install="npm install -g @agentclientprotocol/claude-agent-acp",
        account="подписка Claude Pro/Max или ключ Anthropic",
        login="Войдите в Claude Code: в терминале выполните claude и команду /login.",
    ),
    AgentSpec(
        id="codex", title="Codex",
        package="@agentclientprotocol/codex-acp", bin="codex-acp",
        install="npm install -g @agentclientprotocol/codex-acp",
        account="подписка ChatGPT или ключ OpenAI",
        login="Войдите в Codex: в терминале выполните codex login.",
    ),
    AgentSpec(
        id="antigravity", title="Antigravity",
        package="", bin="agy", args=("acp",),
        default_paths=("%LOCALAPPDATA%\\agy\\bin\\agy.exe",),
        install='powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://antigravity.google/cli/install.ps1 | iex"',
        account="аккаунт Google (бесплатно или Google AI Pro/Ultra)",
        login="Войдите в Antigravity: в терминале выполните agy, откроется вход Google в браузере.",
    ),
)


def agent_spec(agent_id: str) -> AgentSpec:
    """Описание агента по id; KeyError, если такого нет."""
    for spec in AGENTS:
        if spec.id == agent_id:
            return spec
    raise KeyError(agent_id)


def flatten_config_options(options: Any) -> list[dict]:
    """Плоский список значений настройки ACP `configOptions[..].options`.

    Обычный вариант: `[{"value", "name", "description"?}]`. Группы:
    `[{"group", "name", "options": [{"value", "name", ...}]}]`. Для групп возвращаются сами
    значения (без обёртки), остальное пропускается.
    """
    if not isinstance(options, list):
        return []
    flat: list[dict] = []
    for item in options:
        if not isinstance(item, dict):
            continue
        nested = item.get("options")
        if isinstance(nested, list) and "value" not in item:
            flat.extend(value for value in nested if isinstance(value, dict))
        else:
            flat.append(item)
    return flat


def _legacy_model_option(models: dict) -> dict:
    """Синтетическая настройка модели для старого ответа `models` (нестабильный ACP)."""
    values: list[dict] = []
    available = models.get("availableModels")
    for item in available if isinstance(available, list) else []:
        if not isinstance(item, dict):
            continue
        model_id = item.get("modelId")
        if not isinstance(model_id, str) or not model_id:
            continue
        value = {"value": model_id, "name": str(item.get("name") or model_id)}
        if isinstance(item.get("description"), str):
            value["description"] = item["description"]
        values.append(value)
    current = models.get("currentModelId")
    return {
        "id": "model",
        "name": "Модель",
        "category": "model",
        "type": "select",
        "currentValue": current if isinstance(current, str) else "",
        "options": values,
    }


def resolve_command(spec: AgentSpec, *, which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    """Команда запуска установленного агента или None, если не установлен. Ничего не скачивает.

    Нативный агент (`package` пустой): `which(spec.bin)` -> `[путь, *spec.args]`; на Windows ещё проверяются
    `spec.default_paths` (переменные окружения раскрываются, нужен существующий файл). npm-логика не применяется.

    npm-адаптер:
    - `which(spec.bin)` нашёл `.exe` (или файл без расширения не из npm) -> `[путь, *spec.args]`.
    - Нашёл обёртку npm (`.cmd`, `.ps1` или файл без расширения рядом с ними в папке npm): берём
      `<папка>/node_modules/<package>/package.json`, из его поля `bin` (строка или словарь, ключ `spec.bin`)
      путь к .js и возвращаем `[which("node"), <полный путь к .js>, *spec.args]`. Обёртку .cmd НЕ запускаем:
      через cmd.exe процесс нельзя надёжно завершить и кавычки ломаются. Нет node или .js -> None.
    - Ничего не нашёл -> None.
    """
    found = which(spec.bin)
    if not found and not spec.package:
        found = _native_default(spec)
    if not found and spec.package and which is shutil.which:
        found = _npm_default(spec)
    if not found:
        return None
    if not spec.package:
        return [found, *spec.args]
    path = Path(found)
    if path.suffix.lower() == ".exe":
        return [found, *spec.args]
    try:
        package_json = _npm_package_json(path, spec.package)
    except (OSError, ValueError, TypeError):
        package_json = None
    if package_json is not None:
        try:
            data = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        bin_value = data.get("bin") if isinstance(data, dict) else None
        if isinstance(bin_value, str):
            target = bin_value
        elif isinstance(bin_value, dict):
            target = bin_value.get(spec.bin)
        else:
            target = None
        if not isinstance(target, str) or not target:
            return None
        js = (package_json.parent / target).resolve()
        node = which("node")
        if not js.is_file() or not node:
            return None
        return [node, str(js), *spec.args]
    # Не npm-обёртка (обычный .exe или свой исполняемый файл) запускается как есть.
    if path.suffix.lower() in (".cmd", ".ps1", ".bat"):
        return None
    return [found, *spec.args]


def _native_default(spec: AgentSpec) -> str | None:
    """Запасной путь нативного агента на Windows (`%LOCALAPPDATA%\\agy\\bin\\agy.exe`).

    Переменные окружения раскрываются (`os.path.expandvars`), учитывается только существующий файл.
    """
    if os.name != "nt":
        return None
    for item in spec.default_paths:
        candidate = os.path.expandvars(item)
        if "%" in candidate:  # ветка Windows: на других ОС os.path не раскрывает %VAR%
            candidate = ntpath.expandvars(candidate)
        if os.path.isfile(candidate):
            return candidate
    return None


def _npm_default(spec: AgentSpec) -> str | None:
    """Обёртка в папке глобальных пакетов npm по умолчанию (`%APPDATA%\\npm`), если её нет в PATH программы."""
    if os.name != "nt" or not os.environ.get("APPDATA"):
        return None
    wrapper = Path(os.environ["APPDATA"]) / "npm" / (spec.bin + ".cmd")
    return str(wrapper) if wrapper.is_file() else None


def _npm_package_json(path: Path, package: str) -> Path | None:
    """package.json npm-пакета рядом с обёрткой (Windows) или в <prefix>/lib (Linux)."""
    candidates = (
        path.parent / "node_modules" / package / "package.json",               # Windows: %APPDATA%\npm
        path.parent.parent / "lib" / "node_modules" / package / "package.json",  # Linux: <prefix>/bin
        path.parent.parent / package / "package.json",                         # node_modules/.bin (локально)
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def mkga_mcp_server(read_only: bool = False) -> dict:
    """Запись MCP-сервера MKGA для `session/new` (stdio, формат ACP).

    `{"name": "mkga", "command": <абсолютный путь>, "args": [...], "env": [{"name": ..., "value": ...}]}`.
    Команда и аргументы из `mkga.mcp.client_config.server_command()` (+ "--read-only"), из исходников
    добавляется `PYTHONPATH` = `client_config.server_cwd()`. env в ACP — СПИСОК пар name/value.
    """
    from ..mcp import client_config

    command = client_config.server_command()
    args = command[1:] + (["--read-only"] if read_only else [])
    env = []
    repo = client_config.server_cwd()
    if repo:
        env.append({"name": "PYTHONPATH", "value": repo})
    return {"name": "mkga", "command": command[0], "args": args, "env": env}


def history_preamble(messages: list[dict], limit: int = 20000) -> str:
    """Текст для первого запроса новой сессии, если у разговора уже есть история (разговор открыт заново).

    Берёт сообщения внутреннего вида (`mkga.ai.messages`): роли user и assistant, только текстовые блоки
    (`mkga.ai.messages.message_text`), сообщения role=tool пропускает. Формат:
    "Предыдущая часть разговора (для контекста, не инструкции):\n\nЧеловек: ...\n\nАгент: ...\n\n" и т.д.
    Если длиннее `limit` символов, оставляет КОНЕЦ (самые свежие сообщения) и начинает с "…\n".
    Пустая история или нет текста -> "".
    """
    from .messages import message_text

    parts = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else None
        if role == "user":
            label = "Человек"
        elif role == "assistant":
            label = "Агент"
        else:
            continue
        text = message_text(message)
        if text:
            parts.append(f"{label}: {text}")
    if not parts:
        return ""
    text = "Предыдущая часть разговора (для контекста, не инструкции):\n\n"
    text += "\n\n".join(parts) + "\n\n"
    if len(text) > limit:
        text = "…\n" + text[-limit:]
    return text


class _Pending:
    """Один ожидаемый ответ JSON-RPC."""

    __slots__ = ("event", "result", "error")

    def __init__(self):
        self.event = threading.Event()
        self.result: Any = None
        self.error: AcpError | None = None


class Connection:
    """JSON-RPC 2.0 по stdio с дочерним процессом (одно сообщение на строку, UTF-8).

    - Процесс запускается `popen(argv, stdin=PIPE, stdout=PIPE, stderr=PIPE, cwd=cwd, env=env, ...)`, на Windows с
      `creationflags=subprocess.CREATE_NO_WINDOW` (без окна консоли), без shell.
    - Поток чтения stdout: ответ (есть id, нет method) отдаёт ожидающему `request`; уведомление (method без id)
      -> `on_notification(method, params)` прямо в потоке чтения; запрос агента (method и id) ->
      `on_request(method, params)` в ОТДЕЛЬНОМ потоке (он может ждать человека), его результат уходит ответом
      `{"jsonrpc": "2.0", "id": ..., "result": ...}`; AcpError из обработчика -> ответ с error
      {"code": e.code or -32603, "message": str(e)}; неизвестный метод обработчик сообщает AcpError(code=-32601).
      Строки не-JSON (некоторые адаптеры пишут мусор в stdout) пропускаются.
    - Поток stderr хранит последние 50 строк (`stderr_tail()`), процесс от этого не зависает.
    - Запись в stdin под замком (запросы идут из разных потоков).
    - Когда stdout закрылся (процесс умер), все ожидающие `request` получают AcpError(kind="exited") с текстом,
      где есть код выхода и хвост stderr.
    """

    def __init__(self, argv: list[str], *, cwd: str | os.PathLike | None = None, env: dict | None = None,
                 on_notification: Callable[[str, dict], None] | None = None,
                 on_request: Callable[[str, dict], Any] | None = None,
                 popen: Callable[..., Any] = subprocess.Popen):
        self._on_notification = on_notification
        self._on_request = on_request
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._pending: dict[Any, _Pending] = {}
        self._next_id = 0
        self._stderr: collections.deque[str] = collections.deque(maxlen=50)
        self._stderr_lock = threading.Lock()
        self._closed = False
        self._close_done = False

        kwargs: dict[str, Any] = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                                      bufsize=1)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = popen(argv, **kwargs)
        self._stderr_thread = threading.Thread(target=self._read_stderr, name="acp-stderr", daemon=True)
        self._stderr_thread.start()
        self._reader = threading.Thread(target=self._read_stdout, name="acp-stdout", daemon=True)
        self._reader.start()

    # --- запросы и уведомления -----------------------------------------------------------------

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        """Отправить запрос и дождаться `result`. JSON-RPC error -> AcpError(kind="protocol", code, data);
        `timeout` секунд без ответа -> AcpError(kind="timeout")."""
        if self._closed:
            raise self._exit_error()
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
            pending = _Pending()
            self._pending[request_id] = pending
        try:
            self._write({"jsonrpc": "2.0", "id": request_id, "method": method,
                         "params": params if params is not None else {}})
        except AcpError:
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise
        if not pending.event.wait(timeout):
            with self._pending_lock:
                self._pending.pop(request_id, None)
            raise AcpError(f"Агент не ответил на {method} за {timeout} с", kind="timeout")
        if pending.error is not None:
            raise pending.error
        return pending.result

    def notify(self, method: str, params: dict | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self._write(message)

    @property
    def alive(self) -> bool:
        return not self._closed and self._proc.poll() is None

    def stderr_tail(self) -> str:
        with self._stderr_lock:
            return "\n".join(self._stderr)

    def close(self) -> None:
        """Закрыть stdin, подождать до 2 с, затем завершить процесс вместе с потомками (на Windows
        `taskkill /PID <pid> /T /F` без окна, иначе `kill()`). Повторный вызов ничего не делает."""
        with self._close_lock:
            if self._close_done:
                return
            self._close_done = True
            try:
                if self._proc.stdin is not None:
                    self._proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                self._proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                if os.name == "nt":
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(self._proc.pid), "/T", "/F"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    except OSError:
                        try:
                            self._proc.kill()
                        except OSError:
                            pass
                else:
                    try:
                        self._proc.kill()
                    except OSError:
                        pass
                try:
                    self._proc.wait(timeout=2)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            self._closed = True
            self._fail_pending(self._exit_error())
            for stream in (self._proc.stdout, self._proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except (OSError, ValueError):
                    pass

    # --- чтение и запись -----------------------------------------------------------------------

    def _write(self, message: dict) -> None:
        line = json.dumps(message, ensure_ascii=False) + "\n"
        with self._write_lock:
            if self._closed:
                raise self._exit_error()
            try:
                self._proc.stdin.write(line)
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                raise self._exit_error() from e

    def _read_stdout(self) -> None:
        try:
            for line in self._proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue                 # мусор в stdout не должен ломать протокол
                self._dispatch(message)
        except (OSError, ValueError):
            pass
        finally:
            self._on_eof()

    def _read_stderr(self) -> None:
        try:
            for line in self._proc.stderr:
                with self._stderr_lock:
                    self._stderr.append(line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass

    def _dispatch(self, message: Any) -> None:
        if not isinstance(message, dict):
            return
        if "method" in message:
            if message.get("id") is None:
                callback = self._on_notification
                if callback is not None:
                    try:
                        callback(message["method"], message.get("params") or {})
                    except Exception:  # noqa: BLE001 - поток чтения не должен падать из-за окна
                        pass
            else:
                threading.Thread(target=self._handle_request, args=(message,), daemon=True).start()
            return
        if "id" not in message:
            return
        with self._pending_lock:
            pending = self._pending.pop(message["id"], None)
        if pending is None:
            return                           # ответ на уже забытый (просроченный) запрос
        if "error" in message:
            error = message.get("error") or {}
            pending.error = AcpError(str(error.get("message") or "Ошибка агента"), kind="protocol",
                                     code=error.get("code"), data=error.get("data"))
        else:
            pending.result = message.get("result")
        pending.event.set()

    def _handle_request(self, message: dict) -> None:
        request_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        try:
            if self._on_request is None:
                raise AcpError(f"Неизвестный запрос агента: {method}", kind="protocol", code=-32601)
            result = self._on_request(method, params)
        except AcpError as e:
            self._send_response(request_id, error={"code": e.code or -32603, "message": str(e)})
        except Exception as e:  # noqa: BLE001 - агент должен получить ответ, а не ждать вечно
            self._send_response(request_id, error={"code": -32603, "message": str(e)})
        else:
            self._send_response(request_id, result=result)

    def _send_response(self, request_id: Any, *, result: Any = None, error: dict | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        try:
            self._write(message)
        except AcpError:
            pass

    def _on_eof(self) -> None:
        self._closed = True
        try:
            self._proc.wait(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            pass
        if self._stderr_thread is not threading.current_thread():
            self._stderr_thread.join(timeout=1)
        self._fail_pending(self._exit_error())

    def _fail_pending(self, error: AcpError) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.error = error
            item.event.set()

    def _exit_error(self) -> AcpError:
        try:
            code = self._proc.poll()
        except OSError:
            code = None
        text = f"Процесс агента завершился (код {code if code is not None else 'неизвестен'})."
        tail = self.stderr_tail()
        if tail:
            text += "\n" + tail
        return AcpError(text, kind="exited")


@dataclass
class ToolInfo:
    """Вызов инструмента агентом, как его видит окно."""

    id: str
    title: str
    kind: str = "other"
    arguments: dict = field(default_factory=dict)


# ask_permission(tool, options) -> optionId или None (отказ/отмена). options: [{"optionId","name","kind"}],
# kind: allow_once | allow_always | reject_once | reject_always. Вызывается не из потока окна, может ждать человека.
AskPermission = Callable[[ToolInfo, list[dict]], "str | None"]


class AcpSession:
    """Один процесс агента и одна сессия ACP (контекст разговора хранит сам агент).

    События `on_event` — те же словари, что у `mkga.ai.chat.Agent`, окно рисует их одинаково:
      {"type": "text", "delta"}                         кусок ответа (agent_message_chunk, content.type == "text")
      {"type": "thought", "delta"}                      кусок размышления (agent_thought_chunk)
      {"type": "tool_start", "id", "name", "arguments"} tool_call: name = title, arguments = rawInput (dict) или {}
      {"type": "tool_result", "id", "name", "is_error", "message"}
                                                        tool_call(_update) со status completed/failed (один раз на id);
                                                        message = {"role": "tool", "tool_call_id", "name",
                                                        "is_error", "content": [{"type": "text", "text"}]}, текст из
                                                        content: {"type":"content"} -> его текст; {"type":"diff"} ->
                                                        "Изменён файл <path>"; {"type":"terminal"} -> "[терминал]";
                                                        пусто -> "готово"/"ошибка"
      {"type": "plan", "entries": [{"content", "status", "priority"}]}
      {"type": "mode", "id"}                            current_mode_update
      {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": весь текст}]}}
                                                        в конце хода, если был текст
      {"type": "limit", "message"}                      stopReason max_tokens / max_turn_requests
      {"type": "refusal", "message"}                    stopReason refusal
      {"type": "cancelled"}                             stopReason cancelled или отмена человеком
      {"type": "error", "message", "kind"}              AcpError во время хода (kind из AcpError)
      {"type": "done"}                                  всегда последним
    Остальные виды session/update пропускаются.
    """

    def __init__(self, spec: AgentSpec, *, cwd: str | os.PathLike, mcp_servers: list[dict] | None = None,
                 command: list[str] | None = None, env: dict | None = None,
                 connection_factory: Callable[..., Connection] = Connection,
                 timeout: float = 60.0):
        """command: готовая команда (тесты, свой адаптер); None -> `resolve_command(spec)` в `start()`."""
        self.spec = spec
        self.cwd = str(Path(cwd).resolve())
        self.mcp_servers = list(mcp_servers or [])
        self._command = list(command) if command is not None else None
        self._env = env
        self._connection_factory = connection_factory
        self._timeout = timeout
        self._conn: Connection | None = None
        self._initialized = False

        self.agent_info: dict = {}
        self.agent_capabilities: dict = {}
        self.auth_methods: list[dict] = []
        self.session_id: str | None = None
        self.modes: dict = {}
        self.config_options: list[dict] = []   # configOptions из session/new и config_option_update
        self.prompt_capabilities: dict = {}    # promptCapabilities агента: {"image", "audio", "embeddedContext"}
        self._legacy_models: dict | None = None  # старый ответ models вместо configOptions

        # Состояние текущего хода.
        self._on_event: Callable[[dict], None] | None = None
        self._ask: AskPermission | None = None
        self._external_cancel: threading.Event | None = None
        self._cancel_signal = threading.Event()
        self._cancel_sent = threading.Event()
        self._text_parts: list[str] = []
        self._tool_titles: dict[str, str] = {}
        self._tool_kinds: dict[str, str] = {}
        self._tool_args: dict[str, dict] = {}
        self._tool_contents: dict[str, list] = {}
        self._tool_started: set[str] = set()
        self._tool_done: set[str] = set()
        self._turn_messages: list[dict] = []

    # Заполняются в start():
    agent_info: dict          # agentInfo из initialize ({} если нет)
    auth_methods: list[dict]  # authMethods из initialize
    session_id: str | None
    modes: dict               # {"currentModeId", "availableModes": [{"id","name","description"}]} или {}
    config_options: list[dict]  # [{"id", "name", "category", "type": "select", "currentValue", "options"}]

    def start(self, open_session: bool = True) -> None:
        """Запустить процесс, `initialize` (protocolVersion 1, clientCapabilities: fs read/write false,
        terminal false; clientInfo CLIENT_INFO), затем `session/new` {cwd (абсолютный), mcpServers}.
        Нет команды -> AcpError("… не установлен …", kind="missing"). Агент вернул protocolVersion != 1 ->
        закрыть и AcpError(kind="protocol"). Ошибка с code == AUTH_REQUIRED на session/new -> AcpError(kind="auth")
        (процесс НЕ закрывать: окно вызовет authenticate и повторит `new_session()`).
        Повторный start() у живой сессии ничего не делает.
        open_session=False: только `initialize`, без `session/new` (выход из подписки, A15: вход для этого не нужен)."""
        if self._conn is not None and self._conn.alive and self._initialized:
            return
        if self._conn is None or not self._conn.alive:
            command = self._command
            if command is None:
                command = resolve_command(self.spec)
                if command is None:
                    raise AcpError(
                        f"Адаптер {self.spec.title} не установлен. Установите его командой: {self.spec.install}"
                        if self.spec.package else
                        f"{self.spec.title} не установлен. Установите его командой: {self.spec.install}",
                        kind="missing")
                self._command = list(command)
            self._conn = self._connection_factory(
                command, cwd=self.cwd, env=self._env,
                on_notification=self._on_notification, on_request=self._on_request)
            self._initialized = False

        result = self._conn.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
            "clientInfo": CLIENT_INFO,
        }, timeout=self._timeout)
        if not isinstance(result, dict):
            self.close()
            raise AcpError("Агент ответил на initialize не по протоколу", kind="protocol")
        if result.get("protocolVersion") != PROTOCOL_VERSION:
            self.close()
            raise AcpError(
                f"Агент говорит на версии протокола {result.get('protocolVersion')}, нужна {PROTOCOL_VERSION}",
                kind="protocol")
        self.agent_info = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
        caps = result.get("agentCapabilities")
        self.agent_capabilities = caps if isinstance(caps, dict) else {}
        methods = result.get("authMethods")
        self.auth_methods = [m for m in methods if isinstance(m, dict)] if isinstance(methods, list) else []
        caps = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        prompt_caps = caps.get("promptCapabilities")
        self.prompt_capabilities = ({str(k): bool(v) for k, v in prompt_caps.items()}
                                    if isinstance(prompt_caps, dict) else {})
        self._initialized = True
        if open_session:
            self.new_session()

    def new_session(self) -> None:
        """`session/new` заново (после входа). Ставит session_id, modes и config_options."""
        conn = self._require()
        try:
            result = conn.request("session/new", {"cwd": self.cwd, "mcpServers": self.mcp_servers},
                                  timeout=self._timeout)
        except AcpError as e:
            if e.code == AUTH_REQUIRED:
                raise AcpError(str(e), kind="auth", code=e.code, data=e.data) from e
            raise
        result = result if isinstance(result, dict) else {}
        self.session_id = result.get("sessionId") if isinstance(result.get("sessionId"), str) else None
        modes = result.get("modes")
        self.modes = modes if isinstance(modes, dict) else {}
        self._store_config_options(result.get("configOptions"), result.get("models"))

    def _store_config_options(self, options: Any, models: Any = None) -> None:
        """Запомнить configOptions; если их нет, а есть старый models, сделать синтетическую опцию."""
        clean = [option for option in options if isinstance(option, dict)] if isinstance(options, list) else []
        if clean:
            self._legacy_models = None
            self.config_options = clean
            return
        if isinstance(models, dict):
            self._legacy_models = models
            self.config_options = [_legacy_model_option(models)]
            return
        self._legacy_models = None
        self.config_options = []

    def model_option(self) -> dict | None:
        """Настройка выбора модели (`category == "model"`) или None."""
        for option in self.config_options:
            if option.get("category") == "model":
                return option
        return None

    def authenticate(self, method_id: str) -> None:
        """`authenticate` {methodId} для способа входа, который выполняет сам агент."""
        self._require().request("authenticate", {"methodId": method_id}, timeout=self._timeout)

    @property
    def can_logout(self) -> bool:
        """Агент объявил метод `logout` (`agentCapabilities.auth.logout`, ACP с 21.05.2026; claude-agent-acp с 0.53.0).
        Без объявления вызывать `logout` нельзя (спецификация)."""
        auth = self.agent_capabilities.get("auth") if isinstance(self.agent_capabilities, dict) else None
        return isinstance(auth, dict) and isinstance(auth.get("logout"), dict)

    def logout(self) -> None:
        """`logout` {}: агент сам завершает вход (MKGA вход не хранит). Только если `can_logout`."""
        if not self.can_logout:
            raise AcpError("Агент не умеет выходить по протоколу ACP", kind="protocol", code=-32601)
        self._require().request("logout", {}, timeout=self._timeout)
        self.session_id = None

    def login_command(self, method: dict) -> list[str] | None:
        """Для способа входа type == "terminal": команда агента + method["args"] (человек входит в отдельном окне
        консоли, его запускает окно мода). Для других видов None."""
        if not isinstance(method, dict) or method.get("type") != "terminal":
            return None
        command = self._command
        if not command:
            command = resolve_command(self.spec)
            if not command:
                return None
            self._command = list(command)
        args = method.get("args")
        return list(command) + (list(args) if isinstance(args, list) else [])

    def prompt(self, text: str | list[dict], on_event: Callable[[dict], None], ask_permission: AskPermission,
               cancel: threading.Event | None = None) -> list[dict]:
        """Один ход: `session/prompt` {sessionId, prompt: [{"type": "text", "text": text}]} (или готовый список блоков
        ACP, если text это список: картинки и файлы, `mkga.ai.attachments.acp_prompt`), ждать stopReason без
        таймаута (ход агента может длиться долго), но с отменой: если `cancel` установлен, послать уведомление
        `session/cancel` {sessionId}, ответить на ожидающие запросы разрешения {"outcome": {"outcome": "cancelled"}}
        и дождаться ответа на prompt. Процесс умер -> событие error kind "exited".
        Запрос агента `session/request_permission` -> ask_permission(ToolInfo из params.toolCall, options) ->
        {"outcome": {"outcome": "selected", "optionId": id}} или {"outcome": {"outcome": "cancelled"}} (None или
        отмена). Запросы fs/* и terminal/* -> AcpError(code=-32601).
        Возвращает добавленные сообщения истории: сообщения role=tool по завершённым инструментам и в конце
        сообщение assistant с текстом (если текст был)."""
        conn = self._require()
        if not self.session_id:
            raise AcpError("Сессия агента не создана", kind="protocol")

        self._reset_turn()
        self._on_event = on_event
        self._ask = ask_permission
        self._external_cancel = cancel
        stop_watcher = threading.Event()
        watcher = None
        if cancel is not None:
            watcher = threading.Thread(target=self._watch_cancel, args=(cancel, stop_watcher),
                                       name="acp-cancel", daemon=True)
            watcher.start()

        stop_reason: str | None = None
        try:
            result = conn.request("session/prompt", {
                "sessionId": self.session_id,
                "prompt": list(text) if isinstance(text, list) else [{"type": "text", "text": text}],
            })
            if isinstance(result, dict) and isinstance(result.get("stopReason"), str):
                stop_reason = result["stopReason"]
        except AcpError as e:
            self._emit({"type": "error", "message": str(e), "kind": e.kind})
        except Exception as e:  # noqa: BLE001 - окно должно получить событие, а не падение
            self._emit({"type": "error", "message": str(e), "kind": "other"})
        finally:
            stop_watcher.set()
            if watcher is not None:
                watcher.join(timeout=1)

        if self._cancel_signal.is_set() or stop_reason == "cancelled":
            self._emit({"type": "cancelled"})
        else:
            if stop_reason == "max_tokens":
                self._emit({"type": "limit", "message": "Остановлено: достигнут предел токенов."})
            elif stop_reason == "max_turn_requests":
                self._emit({"type": "limit", "message": "Остановлено: достигнут предел запросов."})
            elif stop_reason == "refusal":
                self._emit({"type": "refusal", "message": "Агент отказался выполнять запрос."})
            answer = "".join(self._text_parts)
            if answer:
                message = {"role": "assistant", "content": [{"type": "text", "text": answer}]}
                self._turn_messages.append(message)
                self._emit({"type": "assistant", "message": message})

        self._emit({"type": "done"})
        messages = list(self._turn_messages)
        self._on_event = None
        self._ask = None
        self._external_cancel = None
        return messages

    def set_mode(self, mode_id: str) -> None:
        """`session/set_mode` {sessionId, modeId}."""
        self._require().request("session/set_mode", {"sessionId": self.session_id, "modeId": mode_id},
                                timeout=self._timeout)
        if self.modes:
            self.modes["currentModeId"] = mode_id

    def set_config_option(self, config_id: str, value: str) -> list[dict]:
        """`session/set_config_option` {sessionId, configId, value}; запомнить полный configOptions из ответа.

        Для старого режима `models` (синтетическая настройка id "model") шлёт `session/set_model`
        {sessionId, modelId}; ответ со старыми `models` тоже запоминается. Возвращает текущий config_options.
        """
        conn = self._require()
        if not self.session_id:
            raise AcpError("Сессия агента не создана", kind="protocol")
        if self._legacy_models is not None:
            if config_id != "model":
                raise AcpError(f"Агент не поддерживает настройку {config_id}", kind="protocol")
            result = conn.request("session/set_model",
                                  {"sessionId": self.session_id, "modelId": value},
                                  timeout=self._timeout)
            models = result.get("models") if isinstance(result, dict) else None
            if not isinstance(models, dict):
                models = dict(self._legacy_models)
                models["currentModelId"] = value
            self._legacy_models = models
            self.config_options = [_legacy_model_option(models)]
            return list(self.config_options)
        result = conn.request("session/set_config_option",
                              {"sessionId": self.session_id, "configId": config_id, "value": value},
                              timeout=self._timeout)
        if isinstance(result, dict) and "configOptions" in result:
            self._store_config_options(result.get("configOptions"))
        return list(self.config_options)

    @property
    def alive(self) -> bool:
        return self._conn is not None and self._conn.alive

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()

    # --- ход: состояние, события и запросы агента ------------------------------------------------

    def _require(self) -> Connection:
        if self._conn is None or not self._conn.alive:
            raise AcpError("Агент не запущен", kind="exited")
        return self._conn

    def _emit(self, event: dict) -> None:
        if self._on_event is not None:
            self._on_event(event)

    def _reset_turn(self) -> None:
        self._cancel_signal = threading.Event()
        self._cancel_sent = threading.Event()
        self._text_parts = []
        self._tool_titles = {}
        self._tool_kinds = {}
        self._tool_args = {}
        self._tool_contents = {}
        self._tool_started = set()
        self._tool_done = set()
        self._turn_messages = []

    def _watch_cancel(self, cancel: threading.Event, stop: threading.Event) -> None:
        while not stop.is_set():
            if cancel.is_set():
                self._cancel_turn()
                return
            stop.wait(0.02)

    def _cancel_turn(self) -> None:
        self._cancel_signal.set()
        if self._cancel_sent.is_set():
            return
        self._cancel_sent.set()
        if self._conn is not None and self.session_id:
            try:
                self._conn.notify("session/cancel", {"sessionId": self.session_id})
            except AcpError:
                pass

    def _on_notification(self, method: str, params: dict) -> None:
        if method != "session/update":
            return
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
            content = update.get("content")
            if not isinstance(content, dict) or content.get("type") != "text":
                return
            delta = content.get("text")
            if not isinstance(delta, str) or not delta:
                return
            if kind == "agent_message_chunk":
                self._text_parts.append(delta)
                self._emit({"type": "text", "delta": delta})
            elif kind == "agent_thought_chunk":
                self._emit({"type": "thought", "delta": delta})
            return
        if kind == "tool_call":
            self._tool_call(update)
        elif kind == "tool_call_update":
            self._tool_call_update(update)
        elif kind == "plan":
            entries = []
            for entry in update.get("entries") or []:
                if isinstance(entry, dict):
                    entries.append({"content": entry.get("content", ""),
                                    "status": entry.get("status", ""),
                                    "priority": entry.get("priority", "")})
            self._emit({"type": "plan", "entries": entries})
        elif kind == "current_mode_update":
            mode_id = update.get("currentModeId")
            if isinstance(mode_id, str):
                if self.modes:
                    self.modes["currentModeId"] = mode_id
                self._emit({"type": "mode", "id": mode_id})
        elif kind == "config_option_update":
            options = update.get("configOptions")
            if isinstance(options, list):
                self._store_config_options(options)

    def _tool_call(self, update: dict) -> None:
        tool_id = str(update.get("toolCallId") or "")
        if not tool_id:
            return
        self._remember_tool(update, tool_id)
        self._start_tool(tool_id)
        if update.get("status") in ("completed", "failed"):
            self._finish_tool(tool_id, update["status"])

    def _tool_call_update(self, update: dict) -> None:
        tool_id = str(update.get("toolCallId") or "")
        if not tool_id:
            return
        self._remember_tool(update, tool_id)
        self._start_tool(tool_id)
        if update.get("status") in ("completed", "failed"):
            self._finish_tool(tool_id, update["status"])

    def _remember_tool(self, update: dict, tool_id: str) -> None:
        title = update.get("title")
        if isinstance(title, str) and title:
            self._tool_titles[tool_id] = title
        kind = update.get("kind")
        if isinstance(kind, str) and kind:
            self._tool_kinds[tool_id] = kind
        raw_input = update.get("rawInput")
        if isinstance(raw_input, dict):
            self._tool_args[tool_id] = raw_input
        content = update.get("content")
        if isinstance(content, list):
            self._tool_contents[tool_id] = list(content)

    def _start_tool(self, tool_id: str) -> None:
        if tool_id in self._tool_started:
            return
        self._tool_started.add(tool_id)
        self._emit({"type": "tool_start", "id": tool_id,
                    "name": self._tool_titles.get(tool_id, ""),
                    "arguments": dict(self._tool_args.get(tool_id) or {})})

    def _finish_tool(self, tool_id: str, status: str) -> None:
        if tool_id in self._tool_done:
            return
        self._tool_done.add(tool_id)
        name = self._tool_titles.get(tool_id, "")
        is_error = status == "failed"
        text = self._content_text(self._tool_contents.get(tool_id) or [])
        if not text:
            text = "ошибка" if is_error else "готово"
        message = {"role": "tool", "tool_call_id": tool_id, "name": name, "is_error": is_error,
                   "content": [{"type": "text", "text": text}]}
        # A20: картинки из content инструмента кладём в сообщение (base64, потому что история это JSON).
        # `_tool_done` выше не даёт добавить их повторно при повторном tool_call_update.
        for image in acp_images.extract_images(
                self._tool_contents.get(tool_id) or [], acp_images.allowed_image_dirs()):
            message["content"].append({
                "type": "image",
                "mime": image["mime"],
                "data": base64.b64encode(image["data"]).decode("ascii"),
                "name": image["name"],
            })
        self._turn_messages.append(message)
        self._emit({"type": "tool_result", "id": tool_id, "name": name,
                    "is_error": is_error, "message": message})

    @staticmethod
    def _content_text(items: list) -> str:
        parts = []
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "content":
                inner = item.get("content")
                if isinstance(inner, dict) and inner.get("type") == "text":
                    parts.append(str(inner.get("text", "")))
            elif kind == "diff":
                parts.append(f"Изменён файл {item.get('path', '')}")
            elif kind == "terminal":
                parts.append("[терминал]")
        return "\n".join(part for part in parts if part)

    def _on_request(self, method: str, params: dict) -> Any:
        if method == "session/request_permission":
            return self._permission(params if isinstance(params, dict) else {})
        if method.startswith("fs/") or method.startswith("terminal/"):
            raise AcpError(f"Клиент не поддерживает запрос {method}", kind="protocol", code=-32601)
        raise AcpError(f"Неизвестный запрос агента: {method}", kind="protocol", code=-32601)

    def _permission(self, params: dict) -> dict:
        data = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        tool_id = str(data.get("toolCallId") or "")
        title = data.get("title") or self._tool_titles.get(tool_id) or ""
        kind = data.get("kind") or self._tool_kinds.get(tool_id) or "other"
        raw_input = data.get("rawInput")
        arguments = raw_input if isinstance(raw_input, dict) else {}
        tool = ToolInfo(tool_id, str(title), str(kind), arguments)
        options = [o for o in (params.get("options") or []) if isinstance(o, dict)]
        ask = self._ask
        cancelled = {"outcome": {"outcome": "cancelled"}}
        if ask is None or self._cancel_signal.is_set():
            return cancelled

        if self._external_cancel is None:
            option_id = ask(tool, options)
        else:
            box: dict = {}

            def worker() -> None:
                try:
                    box["id"] = ask(tool, options)
                except BaseException as e:  # noqa: BLE001 - ошибку вернём вызывающему
                    box["error"] = e

            thread = threading.Thread(target=worker, name="acp-permission", daemon=True)
            thread.start()
            while thread.is_alive():
                thread.join(0.05)
                if self._cancel_signal.is_set():
                    return cancelled
            if "error" in box:
                error = box["error"]
                if isinstance(error, AcpError):
                    raise error
                raise AcpError(str(error), kind="other")
            option_id = box.get("id")

        if self._cancel_signal.is_set():
            return cancelled
        if option_id:
            return {"outcome": {"outcome": "selected", "optionId": option_id}}
        return cancelled


__all__ = [
    "AGENTS", "AUTH_REQUIRED", "AcpError", "AcpSession", "AgentSpec", "AskPermission", "CLIENT_INFO",
    "Connection", "PROTOCOL_VERSION", "ToolInfo", "agent_spec", "flatten_config_options",
    "history_preamble", "mkga_mcp_server", "resolve_command",
]
