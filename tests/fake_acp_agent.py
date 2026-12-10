"""Подставной ACP-агент для тестов `mkga/ai/acp.py` (только стандартная библиотека).

    python tests/fake_acp_agent.py [basic|permission|auth|slow|crash|limit|v2|logout|slash_logout|no_logout|
                                 media|config|legacy]

logout: агент объявляет `agentCapabilities.auth.logout` и выходит по методу `logout`; slash_logout: метода нет,
выход командой `/logout` в разговоре (как codex-acp); no_logout: выйти нельзя никак.
media: как basic, но агент объявляет promptCapabilities (image, embeddedContext) и отвечает списком видов блоков
задания («блоки: text,image,resource»), чтобы тест видел, как ушли вложения.
config: в session/new отдаёт configOptions с двумя моделями (Opus, Sonnet), принимает session/set_config_option и
повторяет в ответе текущую модель. legacy: старый ответ models и session/set_model. В остальных сценариях
configOptions тоже есть (кроме ответа с моделью до выбора): старые тесты не должны меняться. После
session/set_config_option или session/set_model ответ всегда называет текущую модель.
Переменные окружения: MKGA_FAKE_ACP_LEGACY_MODELS=1 включает старый режим models, MKGA_FAKE_ACP_MODEL_REPLY=1
добавляет текущую модель в текст ответа.
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time

# Как настоящие адаптеры (Node.js): обмен всегда в UTF-8, независимо от кодовой страницы Windows.
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8")

SCENARIO = sys.argv[1] if len(sys.argv) > 1 else "basic"
PROTOCOL = 2 if SCENARIO == "v2" else 1
LEGACY_MODELS = SCENARIO in ("legacy", "legacy_models", "models_legacy", "models") \
    or os.environ.get("MKGA_FAKE_ACP_LEGACY_MODELS") == "1"
MENTION_MODEL = SCENARIO in ("config", "config_options", "legacy", "legacy_models", "models_legacy", "models") \
    or os.environ.get("MKGA_FAKE_ACP_MODEL_REPLY") == "1"
MODES = {
    "currentModeId": "default",
    "availableModes": [{"id": "default", "name": "Default"}, {"id": "plan", "name": "Plan"}],
}
MODEL_VALUES = [
    {"value": "opus", "name": "Opus"},
    {"value": "sonnet", "name": "Sonnet"},
]

AUTH_METHODS = [{"id": "login", "name": "Войти"}]
if SCENARIO == "auth":
    AUTH_METHODS.append({"id": "term", "name": "В терминале", "type": "terminal",
                         "args": ["--login"], "env": {}})

EOF = False
GARBAGE_SENT = False
STATE = {"auth": SCENARIO != "auth", "cwd": None, "servers": [], "prompt_id": None, "model": "sonnet",
         "model_set": False}
LOGOUT_CAPS = {"auth": {"logout": {}}} if SCENARIO == "logout" else {}


def config_options() -> list[dict]:
    """Две модели в формате ACP Session Config Options."""
    return [{
        "id": "model",
        "name": "Модель",
        "category": "model",
        "type": "select",
        "currentValue": STATE["model"],
        "options": [dict(value) for value in MODEL_VALUES],
    }]


def legacy_models() -> dict:
    """Старый нестабильный формат models."""
    available = []
    for value in MODEL_VALUES:
        item = {"modelId": value["value"], "name": value["name"]}
        available.append(item)
    return {"currentModelId": STATE["model"], "availableModels": available}


def model_name() -> str:
    for value in MODEL_VALUES:
        if value["value"] == STATE["model"]:
            return str(value["name"])
    return str(STATE["model"])

_LINES: queue.Queue = queue.Queue()


def _reader() -> None:
    for line in sys.stdin:
        _LINES.put(line)
    _LINES.put(None)


threading.Thread(target=_reader, name="fake-stdin", daemon=True).start()


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def send_result(request_id, result) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


def send_error(request_id, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def notify(method: str, params: dict) -> None:
    send({"jsonrpc": "2.0", "method": method, "params": params})


def update(session_id: str, data: dict) -> None:
    notify("session/update", {"sessionId": session_id, "update": data})


def send_garbage() -> None:
    global GARBAGE_SENT
    if not GARBAGE_SENT:
        GARBAGE_SENT = True
        sys.stdout.write("это не JSON, адаптер шумит\n")
        sys.stdout.flush()


def get_message(timeout: float | None = None) -> tuple[str, dict | None]:
    global EOF
    try:
        line = _LINES.get(timeout=timeout) if timeout is not None else _LINES.get()
    except queue.Empty:
        return "timeout", None
    if line is None:
        EOF = True
        return "eof", None
    try:
        message = json.loads(line)
    except ValueError:
        return "garbage", None
    if not isinstance(message, dict):
        return "garbage", None
    return "ok", message


def _prompt_text(params: dict) -> str:
    text = ""
    for block in params.get("prompt") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            text += str(block.get("text", ""))
    return text


def _chunk(session_id: str, kind: str, text: str) -> None:
    update(session_id, {"sessionUpdate": kind, "content": {"type": "text", "text": text}})


def _plan_updates(session_id: str) -> None:
    """План с тремя обновлениями (A24): шаги по очереди в работу и выполнены."""
    update(session_id, {"sessionUpdate": "plan", "entries": [
        {"content": "Шаг 1", "priority": "high", "status": "in_progress"},
        {"content": "Шаг 2", "priority": "medium", "status": "pending"},
        {"content": "Шаг 3", "priority": "low", "status": "pending"},
    ]})
    update(session_id, {"sessionUpdate": "plan", "entries": [
        {"content": "Шаг 1", "priority": "high", "status": "completed"},
        {"content": "Шаг 2", "priority": "medium", "status": "in_progress"},
        {"content": "Шаг 3", "priority": "low", "status": "pending"},
    ]})
    update(session_id, {"sessionUpdate": "plan", "entries": [
        {"content": "Шаг 1", "priority": "high", "status": "completed"},
        {"content": "Шаг 2", "priority": "medium", "status": "completed"},
        {"content": "Шаг 3", "priority": "low", "status": "completed"},
    ]})


def _basic_turn(request_id, session_id: str, text: str) -> None:
    send_garbage()
    _chunk(session_id, "agent_thought_chunk", "думаю")
    _chunk(session_id, "agent_message_chunk", "При")
    if text == "servers?":
        echo = json.dumps({"mcpServers": STATE["servers"], "cwd": STATE["cwd"]}, ensure_ascii=False)
        _chunk(session_id, "agent_message_chunk", "вет: " + echo)
    else:
        suffix = f" [модель: {model_name()}]" if MENTION_MODEL or STATE["model_set"] else ""
        _chunk(session_id, "agent_message_chunk", "вет: " + text + suffix)
    _plan_updates(session_id)
    update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Чтение",
                        "kind": "read", "status": "pending", "rawInput": {"path": "a.txt"}})
    update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "in_progress"})
    update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                        "content": [{"type": "content", "content": {"type": "text", "text": "ok"}}]})
    send_result(request_id, {"stopReason": "end_turn"})


def _permission_turn(request_id, session_id: str) -> None:
    update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "t2", "title": "Запись файла",
                        "kind": "edit", "status": "pending", "rawInput": {"path": "C:/x/a.txt"}})
    request = {
        "jsonrpc": "2.0", "id": 100, "method": "session/request_permission",
        "params": {
            "sessionId": session_id,
            "toolCall": {"toolCallId": "t2", "title": "Запись файла", "kind": "edit",
                         "rawInput": {"path": "C:/x/a.txt"}},
            "options": [{"optionId": "allow_once", "name": "Разрешить", "kind": "allow_once"},
                        {"optionId": "reject_once", "name": "Отклонить", "kind": "reject_once"}],
        },
    }
    send(request)
    deadline = time.monotonic() + 30
    while True:
        status, message = get_message(timeout=max(0.0, deadline - time.monotonic()))
        if status == "eof":
            return
        if status == "timeout":
            send_result(request_id, {"stopReason": "cancelled"})
            return
        if status != "ok" or message is None:
            continue
        if message.get("method") == "session/cancel":
            send_result(request_id, {"stopReason": "cancelled"})
            return
        if message.get("id") == 100 and message.get("method") is None:
            outcome = (message.get("result") or {}).get("outcome") or {}
            option_id = outcome.get("optionId")
            if outcome.get("outcome") == "selected" and isinstance(option_id, str) \
                    and option_id.startswith("allow"):
                update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t2",
                                    "status": "completed",
                                    "content": [{"type": "diff", "path": "C:/x/a.txt", "newText": "1"}]})
                _chunk(session_id, "agent_message_chunk", "записано")
                send_result(request_id, {"stopReason": "end_turn"})
            elif outcome.get("outcome") == "selected":
                update(session_id, {"sessionUpdate": "tool_call_update", "toolCallId": "t2",
                                    "status": "failed"})
                _chunk(session_id, "agent_message_chunk", "отклонено")
                send_result(request_id, {"stopReason": "end_turn"})
            else:
                send_result(request_id, {"stopReason": "cancelled"})
            return


def _slow_turn(request_id, session_id: str) -> None:
    _chunk(session_id, "agent_message_chunk", "Жду")
    deadline = time.monotonic() + 30
    while True:
        status, message = get_message(timeout=max(0.0, deadline - time.monotonic()))
        if status == "eof":
            return
        if status == "timeout":
            send_result(request_id, {"stopReason": "end_turn"})
            return
        if status == "ok" and message is not None and message.get("method") == "session/cancel":
            send_result(request_id, {"stopReason": "cancelled"})
            return


def handle_prompt(request_id, params: dict) -> None:
    text = _prompt_text(params)
    session_id = str(params.get("sessionId") or "s1")
    STATE["prompt_id"] = request_id
    if SCENARIO == "crash":
        sys.stderr.write("boom\n")
        sys.stderr.flush()
        os._exit(3)
    if SCENARIO == "limit":
        send_garbage()
        _chunk(session_id, "agent_message_chunk", "При")
        send_result(request_id, {"stopReason": "max_tokens"})
        return
    if SCENARIO == "slow":
        _slow_turn(request_id, session_id)
        return
    if SCENARIO == "permission":
        _permission_turn(request_id, session_id)
        return
    if SCENARIO == "slash_logout" and text.strip() == "/logout":
        STATE["auth"] = False
        _chunk(session_id, "agent_message_chunk", "Logged out")
        send_result(request_id, {"stopReason": "end_turn"})
        return
    if SCENARIO == "media":
        kinds = [str(b.get("type")) for b in params.get("prompt") or [] if isinstance(b, dict)]
        text = "блоки: " + ",".join(kinds)
    _basic_turn(request_id, session_id, text)


def handle_request(message: dict) -> None:
    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "initialize":
        capabilities = dict(LOGOUT_CAPS)
        if SCENARIO == "media":
            capabilities["promptCapabilities"] = {"image": True, "embeddedContext": True}
        send_result(request_id, {"protocolVersion": PROTOCOL, "agentCapabilities": capabilities,
                                 "agentInfo": {"name": "fake"}, "authMethods": AUTH_METHODS})
    elif method == "session/new":
        if not STATE["auth"]:
            send_error(request_id, -32000, "Authentication required")
            return
        STATE["cwd"] = params.get("cwd")
        STATE["servers"] = params.get("mcpServers") or []
        result = {"sessionId": "s1", "modes": MODES}
        if LEGACY_MODELS:
            result["models"] = legacy_models()
        else:
            result["configOptions"] = config_options()
        send_result(request_id, result)
    elif method == "authenticate":
        if params.get("methodId") == "login":
            STATE["auth"] = True
            send_result(request_id, {})
        else:
            send_error(request_id, -32000, "Authentication required")
    elif method == "logout" and SCENARIO == "logout":
        STATE["auth"] = False
        send_result(request_id, {})
    elif method == "session/prompt":
        handle_prompt(request_id, params)
    elif method == "session/set_mode":
        mode_id = params.get("modeId")
        if isinstance(mode_id, str):
            update(str(params.get("sessionId") or "s1"),
                   {"sessionUpdate": "current_mode_update", "currentModeId": mode_id})
        send_result(request_id, {})
    elif method == "session/set_config_option" and not LEGACY_MODELS:
        config_id = params.get("configId")
        value = params.get("value")
        values = {item["value"] for item in MODEL_VALUES}
        if config_id != "model" or value not in values:
            send_error(request_id, -32602, f"Неизвестная настройка: {config_id}={value}")
            return
        STATE["model"] = value
        STATE["model_set"] = True
        options = config_options()
        update(str(params.get("sessionId") or "s1"),
               {"sessionUpdate": "config_option_update", "configOptions": options})
        send_result(request_id, {"configOptions": options})
    elif method == "session/set_model" and LEGACY_MODELS:
        model_id = params.get("modelId")
        values = {item["value"] for item in MODEL_VALUES}
        if model_id not in values:
            send_error(request_id, -32602, f"Неизвестная модель: {model_id}")
            return
        STATE["model"] = model_id
        STATE["model_set"] = True
        send_result(request_id, {"models": legacy_models()})
    else:
        send_error(request_id, -32601, f"Method not found: {method}")


def main() -> None:
    while not EOF:
        status, message = get_message()
        if status == "eof":
            break
        if status != "ok" or message is None:
            continue
        if message.get("method") is None:
            continue                      # ответ на запрос агента (обрабатывается в цикле хода)
        if message.get("id") is None:
            continue                      # уведомление клиента
        handle_request(message)


if __name__ == "__main__":
    main()
