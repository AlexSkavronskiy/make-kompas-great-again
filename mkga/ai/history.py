"""История разговоров с ИИ (задача A09).

Разговоры лежат в `data_dir()/conversations/<id>.json` и сохраняются автоматически. Формат файла это
JSON-словарь с полями `Conversation`; сообщения хранятся во внутреннем виде (`mkga.ai.messages`), картинки
в base64. Ключей API здесь нет и быть не может: провайдер их не отдаёт.

Большие файлы (> 20 МБ) сохраняются без картинок из самых старых сообщений: вместо блока картинки
записывается текст «[картинка не сохранена]». В памяти разговора картинки при этом остаются.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .messages import Message, Usage
from .paths import data_dir

try:  # хранилище откатов уже содержит перенос в корзину (Windows) и удаление (Linux)
    from ..core.safe_io import move_to_recycle_bin
except ImportError:  # pragma: no cover - запасной путь, если модуль ещё не подключён
    def move_to_recycle_bin(path) -> None:
        Path(path).unlink(missing_ok=True)


MAX_FILE_BYTES = 20 * 1024 * 1024     # предел файла разговора; выше — выбрасываем старые картинки
MAX_TITLE_CHARS = 60                  # длина авто-названия
IMAGE_DROPPED = "[картинка не сохранена]"
_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")


class HistoryError(RuntimeError):
    """Понятная пользователю ошибка истории разговоров."""


@dataclass
class Conversation:
    id: str = ""
    title: str = ""
    created: str = ""      # ISO
    updated: str = ""      # ISO
    provider: str = ""
    model: str = ""
    messages: list[Message] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)          # суммарный расход за разговор
    last_input_tokens: int = 0                            # заполненность контекста последним запросом

    def to_dict(self) -> dict:
        return {
            "schema": 1,
            "id": self.id,
            "title": self.title,
            "created": self.created,
            "updated": self.updated,
            "provider": self.provider,
            "model": self.model,
            "messages": self.messages,
            "usage": self.usage.to_dict(),
            "last_input_tokens": self.last_input_tokens,
        }

    @classmethod
    def from_dict(cls, data) -> "Conversation":
        if not isinstance(data, dict):
            return cls()
        messages = data.get("messages")
        return cls(
            id=str(data.get("id") or ""),
            title=str(data.get("title") or ""),
            created=str(data.get("created") or ""),
            updated=str(data.get("updated") or ""),
            provider=str(data.get("provider") or ""),
            model=str(data.get("model") or ""),
            messages=[m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else [],
            usage=Usage.from_dict(data.get("usage")),
            last_input_tokens=_int(data.get("last_input_tokens")),
        )


@dataclass
class ConversationInfo:
    """Краткие сведения для списка разговоров (без загрузки всех сообщений)."""

    id: str
    title: str = ""
    updated: str = ""


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _dumps(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def new_id() -> str:
    """Идентификатор разговора: сортируется по времени создания."""
    return f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def auto_title(text: str) -> str:
    """Название разговора: первая строка первого сообщения, пробелы схлопнуты, не длиннее 60 символов."""
    first = ""
    for line in str(text or "").splitlines():
        line = " ".join(line.split())
        if line:
            first = line
            break
    if len(first) > MAX_TITLE_CHARS:
        first = first[:MAX_TITLE_CHARS].rstrip() + "…"
    return first


def _first_user_text(messages) -> str:
    for message in messages or []:
        if isinstance(message, dict) and message.get("role") == "user":
            for block in message.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    return str(block.get("text") or "")
    return ""


def _drop_oldest_image(data: dict) -> bool:
    """Заменить самую старую картинку пометкой. True, если что-то заменили."""
    for message in data.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for index, block in enumerate(content):
            if isinstance(block, dict) and block.get("type") == "image":
                content[index] = {"type": "text", "text": IMAGE_DROPPED}
                return True
    return False


class HistoryStore:
    """Хранилище разговоров в папке (по умолчанию `data_dir()/conversations`)."""

    def __init__(self, folder: Path | None = None):
        self.folder = Path(folder) if folder is not None else data_dir() / "conversations"

    # --- служебное -------------------------------------------------------------------------------

    def _path(self, conv_id: str) -> Path:
        if not isinstance(conv_id, str) or not _ID_RE.match(conv_id):
            raise HistoryError(f"Недопустимый идентификатор разговора: {conv_id!r}")
        return self.folder / f"{conv_id}.json"

    # --- операции --------------------------------------------------------------------------------

    def new(self, provider: str = "", model: str = "") -> Conversation:
        """Новый разговор в памяти; в файл попадёт только после `save()`."""
        stamp = _now()
        return Conversation(id=new_id(), title="", created=stamp, updated=stamp,
                            provider=provider, model=model)

    def save(self, conv: Conversation) -> None:
        stamp = _now()
        conv.updated = stamp
        if not conv.created:
            conv.created = stamp
        self._write(conv)

    def load(self, conv_id: str) -> Conversation:
        path = self._path(conv_id)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise HistoryError(f"Разговор не найден: {conv_id}") from None
        except OSError as e:
            raise HistoryError(f"Не удалось прочитать разговор: {e}") from e
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise HistoryError(f"Файл разговора повреждён: {conv_id}") from e
        if not isinstance(data, dict):
            raise HistoryError(f"Файл разговора повреждён: {conv_id}")
        conv = Conversation.from_dict(data)
        if not conv.id:
            conv.id = conv_id
        return conv

    def list(self) -> list[ConversationInfo]:
        """Список разговоров, новые сверху. Битые файлы пропускаются."""
        items: list[ConversationInfo] = []
        if not self.folder.is_dir():
            return items
        for path in self.folder.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            conv = Conversation.from_dict(data)
            conv_id = conv.id or path.stem
            title = conv.title or auto_title(_first_user_text(conv.messages))
            items.append(ConversationInfo(id=conv_id, title=title, updated=conv.updated or conv.created))
        items.sort(key=lambda item: (item.updated or "", item.id), reverse=True)
        return items

    def delete(self, conv_id: str) -> None:
        path = self._path(conv_id)
        if not path.exists():
            return
        move_to_recycle_bin(path)

    def set_title(self, conv_id: str, title: str) -> None:
        """Новое название диалога (имя файла не меняется)."""
        conv = self.load(conv_id)
        text = " ".join(str(title or "").split())
        if text:
            conv.title = text[:120]
        self._write(conv)   # переименование не считается активностью: updated не меняем

    # --- запись ----------------------------------------------------------------------------------

    def _write(self, conv: Conversation) -> None:
        if not conv.id:
            conv.id = new_id()
        path = self._path(conv.id)
        data = conv.to_dict()
        raw = _dumps(data)
        if len(raw) > MAX_FILE_BYTES:
            # Файл слишком большой: убираем картинки из самых старых сообщений, текст не трогаем.
            data = json.loads(raw.decode("utf-8"))
            while len(raw) > MAX_FILE_BYTES and _drop_oldest_image(data):
                raw = _dumps(data)
        tmp = path.with_name(path.name + ".tmp")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise HistoryError(f"Не удалось сохранить разговор: {e}") from e


