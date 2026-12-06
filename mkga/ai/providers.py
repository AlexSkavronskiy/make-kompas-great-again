"""Клиенты провайдеров: Anthropic Messages API и OpenAI-совместимые серверы.

Модуль переводит внутренний вид сообщений (`mkga.ai.messages`) в формат провайдера и обратно.
Сеть — только через `urllib.request`; ключ никогда не попадает в журналы, исключения и `repr`.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator

from .config import Provider, load_presets
from .messages import Limits, Message, ProviderError, Reply, ToolCall, Usage

__all__ = [
    "AccountInfo",
    "AnthropicClient",
    "Client",
    "ModelInfo",
    "OpenAICompatibleClient",
    "make_client",
]

ANTHROPIC_VERSION = "2023-06-01"
CANCELLED_TEXT = "Остановлено"
MAX_DETAIL = 300
TOOL_IMAGES_TITLE = "Картинки из результатов инструментов:"

ANTHROPIC_STOP = {
    "end_turn": "end",
    "stop_sequence": "end",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
}

OPENAI_STOP = {
    "stop": "end",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
}

ANTHROPIC_ERROR_KINDS = {
    "authentication_error": "auth",
    "permission_error": "auth",
    "rate_limit_error": "rate_limit",
    "overloaded_error": "server",
    "api_error": "server",
    "invalid_request_error": "bad_request",
}

NETWORK_TEXT = {
    "timeout": "Провайдер не ответил вовремя. Проверьте подключение и повторите попытку.",
    "network": "Нет связи с провайдером. Проверьте подключение к интернету и повторите попытку.",
}

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_DURATION_UNIT = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}


@dataclass
class ModelInfo:
    """Модель, доступная у провайдера."""

    id: str
    context_window: int | None = None


@dataclass
class AccountInfo:
    """Баланс или лимиты учётной записи провайдера."""

    text: str
    balance: float | None = None
    currency: str = ""
    limit: float | None = None
    used: float | None = None


# --------------------------------------------------------------------------- служебное


def _truncate(text: str, limit: int = MAX_DETAIL) -> str:
    text = str(text).strip()
    return text if len(text) <= limit else text[:limit]


def _as_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _header_value(headers, name: str) -> str:
    if headers is None:
        return ""
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001 - заголовки могут быть любого вида
        return ""
    return "" if value is None else str(value).strip()


def _int_header(headers, name: str) -> int | None:
    value = _header_value(headers, name)
    if not value:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _parse_duration(value) -> float | None:
    """Длительность вида "6m0s", "1.5s", "20ms", "1h2m3s" (или просто число секунд) -> секунды."""
    if not value:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    total = 0.0
    matched = False
    for number, unit in _DURATION_RE.findall(text):
        matched = True
        total += float(number) * _DURATION_UNIT[unit]
    return round(total, 6) if matched else None


def _parse_rfc3339_after(value) -> float | None:
    """Время из RFC 3339 -> секунд до него (не меньше нуля)."""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())


def _parse_retry_after(value) -> float | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        return None


def _parse_arguments(raw) -> dict:
    """Строка с JSON-аргументами вызова -> словарь. Невалидный JSON -> {"_raw": ...}."""
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    text = str(raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return {"_raw": text}
    return parsed if isinstance(parsed, dict) else {"_raw": text}


def _error_detail(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return _truncate(text)
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message") is not None:
            return _truncate(error["message"])
        if isinstance(error, str):
            return _truncate(error)
        for key in ("message", "detail", "msg"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _truncate(value)
    return _truncate(text)


def _parse_json(raw: bytes, error_text: str) -> dict:
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise ProviderError(error_text, kind="other") from None
    if not isinstance(data, dict):
        raise ProviderError(error_text, kind="other")
    return data


def _network_kind(exc: BaseException) -> str:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "timeout"
    return "network"


def _read_all(resp) -> bytes:
    try:
        return resp.read()
    except (TimeoutError, ConnectionError, OSError, http.client.HTTPException):
        raise ProviderError("Связь с провайдером прервалась при чтении ответа",
                            kind="network") from None


def _close(resp) -> None:
    try:
        resp.close()
    except Exception:  # noqa: BLE001 - закрытие не должно заслонять исходную ошибку
        pass


def _readline(resp, cancel) -> bytes | None:
    """Одна строка потока с проверкой отмены. None — конец потока."""
    if cancel is not None and cancel.is_set():
        raise ProviderError(CANCELLED_TEXT, kind="cancelled")
    try:
        line = resp.readline()
    except (TimeoutError, ConnectionError, OSError, http.client.HTTPException):
        raise ProviderError("Связь с провайдером прервалась при чтении ответа",
                            kind="network") from None
    return line or None


def _iter_sse(resp, cancel) -> Iterator[tuple[str, str]]:
    """Построчный разбор SSE: отдаёт пары (имя события, данные)."""
    event = ""
    data: list[str] = []
    while True:
        raw = _readline(resp, cancel)
        if raw is None:
            if data:
                yield event, "\n".join(data)
            return
        line = raw.decode("utf-8", "replace")
        if line.endswith("\n"):
            line = line[:-1]
        if line.endswith("\r"):
            line = line[:-1]
        if not line:
            if data:
                yield event, "\n".join(data)
            event = ""
            data = []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data.append(value)
        elif field == "event":
            event = value


def _is_json_response(resp) -> bool:
    ctype = _header_value(getattr(resp, "headers", None), "Content-Type").lower()
    return "application/json" in ctype


def _finalize_stop(stop_reason: str, tool_calls: list[ToolCall]) -> str:
    if tool_calls and stop_reason not in ("tool_use", "max_tokens"):
        return "tool_use"
    return stop_reason


# --------------------------------------------------------------------------- Anthropic


def _anthropic_image(block: dict) -> dict:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": block.get("mime") or "image/png",
            "data": block.get("data", ""),
        },
    }


def _anthropic_document(block: dict) -> dict:
    """PDF (вложение человека, A17) -> блок document Anthropic."""
    return {
        "type": "document",
        "source": {
            "type": "base64",
            "media_type": block.get("mime") or "application/pdf",
            "data": block.get("data", ""),
        },
    }


def _anthropic_blocks(message: Message) -> list[dict]:
    blocks: list[dict] = []
    for block in message.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            text = block.get("text", "")
            if text:
                blocks.append({"type": "text", "text": text})
        elif kind == "image":
            blocks.append(_anthropic_image(block))
        elif kind == "document":
            blocks.append(_anthropic_document(block))
        elif kind == "tool_call":
            arguments = block.get("arguments")
            blocks.append({
                "type": "tool_use",
                "id": block.get("id", ""),
                "name": block.get("name", ""),
                "input": arguments if isinstance(arguments, dict) else {},
            })
    return blocks


def _anthropic_tool_result(message: Message) -> dict:
    content: list[dict] = []
    for block in message.get("content") or []:
        kind = block.get("type")
        if kind == "text":
            content.append({"type": "text", "text": block.get("text", "")})
        elif kind == "image":
            content.append(_anthropic_image(block))
    result = {
        "type": "tool_result",
        "tool_use_id": message.get("tool_call_id", ""),
        "content": content or [{"type": "text", "text": ""}],
    }
    if message.get("is_error"):
        result["is_error"] = True
    return result


def _anthropic_messages(messages: list[Message]) -> list[dict]:
    """Внутренние сообщения -> messages Anthropic (чередование ролей, склейка tool_result)."""
    turns: list[dict] = []

    def add(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": list(blocks)})

    for message in messages:
        role = message.get("role")
        if role == "tool":
            add("user", [_anthropic_tool_result(message)])
        elif role in ("user", "assistant"):
            add(role, _anthropic_blocks(message))
    return turns


def _anthropic_tools(tools: list[dict] | None) -> list[dict]:
    specs: list[dict] = []
    for spec in tools or []:
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        specs.append({
            "name": spec["name"],
            "description": spec.get("description", ""),
            "input_schema": spec.get("input_schema") or {"type": "object", "properties": {}},
        })
    return specs


def _anthropic_usage(raw) -> Usage:
    usage = Usage()
    if not isinstance(raw, dict):
        return usage
    usage.cache_read_tokens = _as_int(raw.get("cache_read_input_tokens"))
    usage.input_tokens = (
        _as_int(raw.get("input_tokens"))
        + _as_int(raw.get("cache_read_input_tokens"))
        + _as_int(raw.get("cache_creation_input_tokens"))
    )
    usage.output_tokens = _as_int(raw.get("output_tokens"))
    return usage


def _anthropic_limits(headers) -> Limits:
    return Limits(
        requests_limit=_int_header(headers, "anthropic-ratelimit-requests-limit"),
        requests_remaining=_int_header(headers, "anthropic-ratelimit-requests-remaining"),
        tokens_limit=_int_header(headers, "anthropic-ratelimit-tokens-limit"),
        tokens_remaining=_int_header(headers, "anthropic-ratelimit-tokens-remaining"),
        reset_seconds=_parse_rfc3339_after(_header_value(headers, "anthropic-ratelimit-tokens-reset")),
    )


def _anthropic_error_kind(kind) -> str:
    return ANTHROPIC_ERROR_KINDS.get(str(kind or ""), "other")


def _anthropic_reply_from_json(raw: bytes, on_text, headers) -> Reply:
    """Разбор обычного (не потокового) ответа Anthropic."""
    data = _parse_json(raw, "Провайдер вернул некорректный ответ")
    error = data.get("error")
    if isinstance(error, dict):
        raise ProviderError(str(error.get("message") or "Ошибка на стороне провайдера"),
                            kind=_anthropic_error_kind(error.get("type")))
    text_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text_parts.append(str(block.get("text") or ""))
        elif kind == "tool_use":
            arguments = block.get("input")
            tool_calls.append(ToolCall(
                id=str(block.get("id") or f"call_{len(tool_calls) + 1}"),
                name=str(block.get("name") or ""),
                arguments=arguments if isinstance(arguments, dict) else {},
            ))
    text = "".join(text_parts)
    if on_text is not None and text:
        on_text(text)
    stop_reason = ANTHROPIC_STOP.get(str(data.get("stop_reason") or ""), "other")
    return Reply(
        text=text,
        tool_calls=tool_calls,
        usage=_anthropic_usage(data.get("usage") or {}),
        stop_reason=_finalize_stop(stop_reason, tool_calls),
        limits=_anthropic_limits(headers),
        model=str(data.get("model") or ""),
    )


# --------------------------------------------------------------------------- OpenAI


def _openai_image_part(block: dict) -> dict:
    mime = block.get("mime") or "image/png"
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{block.get('data', '')}"}}


def _openai_file_part(block: dict) -> dict:
    """PDF (вложение человека, A17) -> часть file (OpenAI Chat Completions, OpenRouter)."""
    mime = block.get("mime") or "application/pdf"
    return {"type": "file", "file": {"filename": block.get("name") or "document.pdf",
                                     "file_data": f"data:{mime};base64,{block.get('data', '')}"}}


def _openai_user_content(blocks: list[dict]):
    """Содержимое сообщения user: строка, если только текст; иначе части по порядку (подпись вложения перед ним)."""
    if not any(b.get("type") in ("image", "document") for b in blocks):
        return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    content: list[dict] = []
    texts: list[str] = []

    def flush() -> None:
        joined = "\n".join(texts).strip()
        if joined:
            content.append({"type": "text", "text": joined})
        texts.clear()

    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            texts.append(block.get("text", ""))
        elif kind == "image":
            flush()
            content.append(_openai_image_part(block))
        elif kind == "document":
            flush()
            content.append(_openai_file_part(block))
    flush()
    return content


def _openai_messages(messages: list[Message], system: str) -> list[dict]:
    """Внутренние сообщения -> messages OpenAI (system первым, картинки из tool — отдельным user)."""
    out: list[dict] = []
    if system:
        out.append({"role": "system", "content": system})
    index = 0
    total = len(messages)
    while index < total:
        message = messages[index]
        role = message.get("role")
        if role == "tool":
            images: list[dict] = []
            while index < total and messages[index].get("role") == "tool":
                tool = messages[index]
                blocks = tool.get("content") or []
                text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                out.append({
                    "role": "tool",
                    "tool_call_id": tool.get("tool_call_id", ""),
                    "content": text,
                })
                images.extend(b for b in blocks if b.get("type") == "image")
                index += 1
            if images:
                content = [{"type": "text", "text": TOOL_IMAGES_TITLE}]
                content.extend(_openai_image_part(image) for image in images)
                out.append({"role": "user", "content": content})
            continue
        if role == "assistant":
            texts: list[str] = []
            calls: list[dict] = []
            for block in message.get("content") or []:
                kind = block.get("type")
                if kind == "text":
                    texts.append(block.get("text", ""))
                elif kind == "tool_call":
                    arguments = block.get("arguments")
                    calls.append({
                        "id": block.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block.get("name", ""),
                            "arguments": json.dumps(arguments if isinstance(arguments, dict) else {},
                                                    ensure_ascii=False),
                        },
                    })
            if texts or calls:
                item: dict = {"role": "assistant", "content": "\n".join(texts) if texts else None}
                if calls:
                    item["tool_calls"] = calls
                out.append(item)
            index += 1
            continue
        out.append({"role": "user", "content": _openai_user_content(message.get("content") or [])})
        index += 1
    return out


def _openai_tools(tools: list[dict] | None) -> list[dict]:
    specs: list[dict] = []
    for spec in tools or []:
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        specs.append({
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec.get("description", ""),
                "parameters": spec.get("input_schema") or {"type": "object", "properties": {}},
            },
        })
    return specs


def _openai_usage(raw) -> Usage:
    usage = Usage()
    if not isinstance(raw, dict):
        return usage
    usage.input_tokens = _as_int(raw.get("prompt_tokens"))
    usage.output_tokens = _as_int(raw.get("completion_tokens"))
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict):
        usage.cache_read_tokens = _as_int(details.get("cached_tokens"))
    return usage


def _openai_limits(headers) -> Limits:
    return Limits(
        requests_limit=_int_header(headers, "x-ratelimit-limit-requests"),
        requests_remaining=_int_header(headers, "x-ratelimit-remaining-requests"),
        tokens_limit=_int_header(headers, "x-ratelimit-limit-tokens"),
        tokens_remaining=_int_header(headers, "x-ratelimit-remaining-tokens"),
        reset_seconds=_parse_duration(_header_value(headers, "x-ratelimit-reset-tokens")),
    )


# --------------------------------------------------------------------------- базовый клиент


class Client:
    """Общая часть клиентов: HTTP, разбор ошибок, заголовки лимитов, один повтор при сбое сети."""

    def __init__(self, provider: Provider, key: str | None, *, timeout: float = 120.0, opener=None):
        self.provider = provider
        self._key = (key or "").strip()
        self.timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        # Ключ не должен попадать даже в отладочный вывод.
        return f"<{type(self).__name__}: {self.provider.name}>"

    # --- ошибки ---

    def _fail(self, message: str, kind: str = "other", status: int | None = None,
              retry_after: float | None = None) -> ProviderError:
        """Создаёт ProviderError, вычищая ключ из текста, если сервер его эхом вернул."""
        if self._key and self._key in message:
            message = message.replace(self._key, "***")
        return ProviderError(message, kind=kind, status=status, retry_after=retry_after)

    def _http_error(self, exc: urllib.error.HTTPError) -> ProviderError:
        status = int(getattr(exc, "code", 0) or 0)
        try:
            raw = exc.read()
        except Exception:  # noqa: BLE001 - тело ошибки может быть недоступно
            raw = b""
        detail = _error_detail(raw or b"")
        retry_after = _parse_retry_after(_header_value(getattr(exc, "headers", None), "Retry-After"))
        if status in (401, 403):
            return self._fail("Неверный ключ или нет доступа", kind="auth", status=status)
        if status == 429:
            return self._fail("Провайдер ограничил частоту запросов. Попробуйте позже.",
                              kind="rate_limit", status=status, retry_after=retry_after)
        if status in (400, 404, 422):
            message = "Провайдер отклонил запрос"
            if detail:
                message = f"{message}: {detail}"
            return self._fail(message, kind="bad_request", status=status)
        if 500 <= status < 600:
            return self._fail(f"Ошибка на стороне провайдера (HTTP {status})",
                              kind="server", status=status)
        message = f"Неожиданный ответ провайдера (HTTP {status})"
        if detail:
            message = f"{message}: {detail}"
        return self._fail(message, kind="other", status=status)

    # --- HTTP ---

    def _open(self, method: str, url: str, data: bytes | None, headers: dict):
        """Открывает соединение; ровно один повтор при сбое сети (до чтения ответа)."""
        for attempt in (0, 1):
            request = urllib.request.Request(url, data=data, headers=dict(headers), method=method)
            try:
                return self._opener(request, timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                # HTTP-ошибки не повторяем никогда.
                raise self._http_error(exc) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    http.client.HTTPException) as exc:
                if attempt == 1:
                    kind = _network_kind(exc)
                    raise self._fail(NETWORK_TEXT[kind], kind=kind) from None
        raise self._fail(NETWORK_TEXT["network"], kind="network")  # pragma: no cover

    def _post(self, url: str, body: dict, headers: dict):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        merged = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        merged.update(headers)
        return self._open("POST", url, data, merged)

    def _get_json(self, url: str, headers: dict) -> dict:
        merged = {"Accept": "application/json"}
        merged.update(headers)
        resp = self._open("GET", url, None, merged)
        try:
            raw = _read_all(resp)
        finally:
            _close(resp)
        return _parse_json(raw, "Провайдер вернул некорректный ответ")

    # --- общий вид ---

    def _headers(self) -> dict:  # pragma: no cover - переопределяется
        raise NotImplementedError

    def chat(self, messages: list[Message], *, system: str, tools: list[dict],
             model: str | None = None, max_tokens: int = 4096,
             on_text: Callable[[str], None] | None = None,
             cancel: threading.Event | None = None) -> Reply:  # pragma: no cover
        raise NotImplementedError

    def list_models(self) -> list[ModelInfo]:  # pragma: no cover - переопределяется
        raise NotImplementedError

    def account(self) -> AccountInfo | None:
        """Баланс/лимиты по настройке пресета; None, если пресет этого не умеет."""
        preset = _find_preset(self.provider.preset)
        how = (preset or {}).get("account")
        if how == "deepseek_balance":
            return self._deepseek_balance()
        if how == "openrouter_key":
            return self._openrouter_key()
        return None

    def _deepseek_balance(self) -> AccountInfo:
        url = self.provider.base_url.rstrip("/") + "/user/balance"
        data = self._get_json(url, self._headers())
        infos = data.get("balance_infos") or []
        info = infos[0] if infos and isinstance(infos[0], dict) else {}
        currency = str(info.get("currency") or "")
        total = _as_float(info.get("total_balance"))
        if total is None:
            return AccountInfo(text="Баланс: нет данных", currency=currency)
        text = f"Баланс: {total:.2f} {currency}".strip()
        return AccountInfo(text=text, balance=total, currency=currency)

    def _openrouter_key(self) -> AccountInfo:
        url = self.provider.base_url.rstrip("/") + "/key"
        data = self._get_json(url, self._headers())
        info = data.get("data") if isinstance(data.get("data"), dict) else data
        used = _as_float(info.get("usage")) or 0.0
        limit = _as_float(info.get("limit"))
        if limit is not None:
            text = f"Израсходовано {used:.2f} из {limit:.2f} $"
        else:
            text = f"Израсходовано {used:.2f} $ (без лимита)"
        return AccountInfo(text=text, currency="USD", limit=limit, used=used)


def _find_preset(preset_id: str) -> dict | None:
    if not preset_id:
        return None
    try:
        presets = load_presets()
    except Exception:  # noqa: BLE001 - без пресета просто не показываем баланс
        return None
    for preset in presets:
        if isinstance(preset, dict) and preset.get("id") == preset_id:
            return preset
    return None


# --------------------------------------------------------------------------- Anthropic-клиент


class AnthropicClient(Client):
    """Клиент Anthropic Messages API (`/v1/messages`)."""

    def _headers(self) -> dict:
        headers = {"anthropic-version": ANTHROPIC_VERSION}
        if self._key:
            headers["x-api-key"] = self._key
        return headers

    def chat(self, messages: list[Message], *, system: str, tools: list[dict],
             model: str | None = None, max_tokens: int = 4096,
             on_text: Callable[[str], None] | None = None,
             cancel: threading.Event | None = None) -> Reply:
        body: dict = {
            "model": model or self.provider.model,
            "max_tokens": int(max_tokens),
            "messages": _anthropic_messages(messages),
            "stream": True,
        }
        if system:
            body["system"] = system
        specs = _anthropic_tools(tools)
        if specs:
            body["tools"] = specs
        url = self.provider.base_url.rstrip("/") + "/v1/messages"
        resp = self._post(url, body, self._headers())
        try:
            if _is_json_response(resp):
                raw = _read_all(resp)
                if cancel is not None and cancel.is_set():
                    raise self._fail(CANCELLED_TEXT, kind="cancelled")
                return _anthropic_reply_from_json(raw, on_text, getattr(resp, "headers", None))
            return self._read_stream(resp, on_text, cancel)
        finally:
            _close(resp)

    def _read_stream(self, resp, on_text, cancel) -> Reply:
        text_parts: list[str] = []
        usage = Usage()
        model_name = self.provider.model
        stop_reason = "other"
        blocks: dict[int, dict] = {}

        for event, data in _iter_sse(resp, cancel):
            if not data:
                continue
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            kind = payload.get("type") or event
            if kind == "message_start":
                raw_message = payload.get("message") or {}
                model_name = str(raw_message.get("model") or model_name)
                start_usage = _anthropic_usage(raw_message.get("usage") or {})
                usage.input_tokens = start_usage.input_tokens
                usage.cache_read_tokens = start_usage.cache_read_tokens
            elif kind == "content_block_start":
                index = int(payload.get("index") or 0)
                block = payload.get("content_block") or {}
                if block.get("type") == "tool_use":
                    blocks[index] = {
                        "id": str(block.get("id") or ""),
                        "name": str(block.get("name") or ""),
                        "parts": [],
                    }
            elif kind == "content_block_delta":
                index = int(payload.get("index") or 0)
                delta = payload.get("delta") or {}
                delta_type = delta.get("type")
                if delta_type == "text_delta":
                    piece = delta.get("text") or ""
                    if piece:
                        text_parts.append(piece)
                        if on_text is not None:
                            on_text(piece)
                elif delta_type == "input_json_delta":
                    slot = blocks.get(index)
                    if slot is not None:
                        slot["parts"].append(delta.get("partial_json") or "")
            elif kind == "message_delta":
                delta = payload.get("delta") or {}
                reason = delta.get("stop_reason")
                if reason:
                    stop_reason = ANTHROPIC_STOP.get(str(reason), "other")
                delta_usage = payload.get("usage")
                if isinstance(delta_usage, dict) and "output_tokens" in delta_usage:
                    usage.output_tokens = _as_int(delta_usage.get("output_tokens"))
            elif kind == "message_stop":
                break
            elif kind == "error":
                error = payload.get("error") or {}
                raise self._fail(str(error.get("message") or "Ошибка на стороне провайдера"),
                                 kind=_anthropic_error_kind(error.get("type")))

        tool_calls: list[ToolCall] = []
        for index in sorted(blocks):
            slot = blocks[index]
            tool_calls.append(ToolCall(
                id=slot["id"] or f"call_{len(tool_calls) + 1}",
                name=slot["name"],
                arguments=_parse_arguments("".join(slot["parts"])),
            ))

        return Reply(
            text="".join(text_parts),
            tool_calls=tool_calls,
            usage=usage,
            stop_reason=_finalize_stop(stop_reason, tool_calls),
            limits=_anthropic_limits(getattr(resp, "headers", None)),
            model=model_name,
        )

    def list_models(self) -> list[ModelInfo]:
        url = self.provider.base_url.rstrip("/") + "/v1/models"
        data = self._get_json(url, self._headers())
        models: list[ModelInfo] = []
        for item in data.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                models.append(ModelInfo(id=str(item["id"]), context_window=None))
        return models


# --------------------------------------------------------------------------- OpenAI-клиент


class OpenAICompatibleClient(Client):
    """Клиент OpenAI-совместимых серверов (`/chat/completions`)."""

    def _headers(self) -> dict:
        headers: dict = {}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        return headers

    def chat(self, messages: list[Message], *, system: str, tools: list[dict],
             model: str | None = None, max_tokens: int = 4096,
             on_text: Callable[[str], None] | None = None,
             cancel: threading.Event | None = None) -> Reply:
        body: dict = {
            "model": model or self.provider.model,
            "messages": _openai_messages(messages, system),
            "max_tokens": int(max_tokens),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        specs = _openai_tools(tools)
        if specs:
            body["tools"] = specs
        url = self.provider.base_url.rstrip("/") + "/chat/completions"
        resp = self._post(url, body, self._headers())
        try:
            if _is_json_response(resp):
                raw = _read_all(resp)
                if cancel is not None and cancel.is_set():
                    raise self._fail(CANCELLED_TEXT, kind="cancelled")
                return self._reply_from_json(raw, on_text, getattr(resp, "headers", None))
            return self._read_stream(resp, on_text, cancel)
        finally:
            _close(resp)

    def _read_stream(self, resp, on_text, cancel) -> Reply:
        text_parts: list[str] = []
        usage = Usage()
        model_name = self.provider.model
        stop_reason = "other"
        slots: dict[int, dict] = {}

        for _event, data in _iter_sse(resp, cancel):
            if not data:
                continue
            data = data.strip()
            if data == "[DONE]":
                break
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            error = payload.get("error")
            if isinstance(error, dict):
                raise self._fail(str(error.get("message") or "Ошибка на стороне провайдера"),
                                 kind="server")
            model_name = str(payload.get("model") or model_name)
            raw_usage = payload.get("usage")
            if isinstance(raw_usage, dict):
                parsed = _openai_usage(raw_usage)
                usage.input_tokens = parsed.input_tokens
                usage.output_tokens = parsed.output_tokens
                usage.cache_read_tokens = parsed.cache_read_tokens
            for choice in payload.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    text_parts.append(piece)
                    if on_text is not None:
                        on_text(piece)
                # reasoning_content (DeepSeek и др.) намеренно игнорируем
                for call in delta.get("tool_calls") or []:
                    if not isinstance(call, dict):
                        continue
                    index = int(call.get("index") or 0)
                    slot = slots.setdefault(index, {"id": "", "name": "", "parts": []})
                    if call.get("id"):
                        slot["id"] = str(call["id"])
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["name"] = str(function["name"])
                    arguments = function.get("arguments")
                    if isinstance(arguments, str):
                        slot["parts"].append(arguments)
                finish = choice.get("finish_reason")
                if finish:
                    stop_reason = OPENAI_STOP.get(str(finish), "other")

        tool_calls: list[ToolCall] = []
        for index in sorted(slots):
            slot = slots[index]
            tool_calls.append(ToolCall(
                id=slot["id"] or f"call_{len(tool_calls) + 1}",
                name=slot["name"],
                arguments=_parse_arguments("".join(slot["parts"])),
            ))

        return Reply(
            text="".join(text_parts),
            tool_calls=tool_calls,
            usage=usage,
            stop_reason=_finalize_stop(stop_reason, tool_calls),
            limits=_openai_limits(getattr(resp, "headers", None)),
            model=model_name,
        )

    def _reply_from_json(self, raw: bytes, on_text, headers) -> Reply:
        data = _parse_json(raw, "Провайдер вернул некорректный ответ")
        error = data.get("error")
        if isinstance(error, dict):
            raise self._fail(str(error.get("message") or "Ошибка на стороне провайдера"),
                             kind="server")
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        stop_reason = "other"
        for choice in data.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message") or {}
            content = message.get("content")
            if isinstance(content, str) and content:
                text_parts.append(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        text_parts.append(str(part.get("text") or ""))
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                tool_calls.append(ToolCall(
                    id=str(call.get("id") or f"call_{len(tool_calls) + 1}"),
                    name=str(function.get("name") or ""),
                    arguments=_parse_arguments(function.get("arguments")),
                ))
            finish = choice.get("finish_reason")
            if finish:
                stop_reason = OPENAI_STOP.get(str(finish), "other")
        text = "".join(text_parts)
        if on_text is not None and text:
            on_text(text)
        return Reply(
            text=text,
            tool_calls=tool_calls,
            usage=_openai_usage(data.get("usage")),
            stop_reason=_finalize_stop(stop_reason, tool_calls),
            limits=_openai_limits(headers),
            model=str(data.get("model") or ""),
        )

    def list_models(self) -> list[ModelInfo]:
        url = self.provider.base_url.rstrip("/") + "/models"
        data = self._get_json(url, self._headers())
        models: list[ModelInfo] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            window = item.get("context_length")
            if window is None:
                window = item.get("context_window")
            models.append(ModelInfo(id=str(item["id"]), context_window=_as_int(window) if window is not None else None))
        return models


# --------------------------------------------------------------------------- фабрика


def make_client(provider: Provider, key: str | None, **kwargs) -> Client:
    """Создаёт клиент по типу провайдера."""
    kind = getattr(provider, "kind", "")
    if kind == "anthropic":
        return AnthropicClient(provider, key, **kwargs)
    if kind == "openai_compatible":
        return OpenAICompatibleClient(provider, key, **kwargs)
    raise ProviderError(f"Неизвестный тип провайдера: {kind}. Поддерживаются anthropic и openai_compatible.",
                        kind="other")
