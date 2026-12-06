"""Единый внутренний вид сообщений, вызовов инструментов, расхода токенов и лимитов.

Клиенты провайдеров (`providers.py`) переводят его в формат Anthropic или OpenAI и обратно; цикл чата,
история и окно работают только с этим видом. Сообщение это JSON-совместимый словарь (так он и хранится):

    {"role": "user", "content": [блок, ...]}
    {"role": "assistant", "content": [блок, ...]}            # текст и вызовы инструментов
    {"role": "tool", "tool_call_id": str, "name": str, "is_error": bool, "content": [блок, ...]}

Блоки: {"type": "text", "text"}, {"type": "image", "mime", "data" (base64)},
{"type": "tool_call", "id", "name", "arguments" (dict)},
{"type": "document", "mime", "name", "data" (base64)} (PDF человека, только в запросе к провайдеру),
{"type": "attachment", "kind", "name", "mime", "size", "file"} (ссылка на копию вложения в истории; перед запросом
заменяется блоками выше, `mkga.ai.attachments.expand_for_model`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

Message = dict


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict

    def block(self) -> dict:
        return {"type": "tool_call", "id": self.id, "name": self.name, "arguments": self.arguments}


def _from(cls, data: Any):
    if not isinstance(data, dict):
        return cls()
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Usage:
    """Расход токенов одного запроса (или сумма). input_tokens включает прочитанные из кэша."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "Usage":
        return _from(cls, data)


@dataclass
class Limits:
    """Лимиты из заголовков ответа (None: провайдер не сообщил)."""

    requests_remaining: int | None = None
    requests_limit: int | None = None
    tokens_remaining: int | None = None
    tokens_limit: int | None = None
    reset_seconds: float | None = None

    def known(self) -> bool:
        return any(v is not None for v in asdict(self).values())

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "Limits":
        return _from(cls, data)


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "end"          # end | tool_use | max_tokens | other
    limits: Limits = field(default_factory=Limits)
    model: str = ""

    def message(self) -> Message:
        """Ответ модели как сообщение истории."""
        content: list[dict] = []
        if self.text:
            content.append({"type": "text", "text": self.text})
        content += [c.block() for c in self.tool_calls]
        return {"role": "assistant", "content": content}


class ProviderError(RuntimeError):
    """Понятная пользователю ошибка провайдера. kind: auth|rate_limit|timeout|network|server|bad_request|other."""

    def __init__(self, message: str, kind: str = "other", status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after


def user_text(text: str) -> Message:
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def message_text(message: Message) -> str:
    """Весь текст сообщения (без картинок и вызовов)."""
    return "\n".join(b.get("text", "") for b in message.get("content", []) if b.get("type") == "text")


def tool_specs(tools) -> list[dict]:
    """Описание инструментов для модели из реестра `mkga.mcp.tools`."""
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]
