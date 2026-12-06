"""Провайдеры ИИ: готовые пресеты, настройки подключений и согласие пользователя.

Модуль ничего не отправляет по сети: он только читает и пишет небольшие файлы в `data_dir()`.

Файлы:
    providers.json — список провайдеров и активный провайдер;
    consent.json   — запомненное согласие на отправку данных (по схеме и хосту).

Ключи доступа здесь не хранятся никогда: они живут только в диспетчере учётных данных Windows.
"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .paths import data_dir

#: поддерживаемые типы подключения (gigachat отложен)
KINDS = ("anthropic", "openai_compatible")

#: версия формата файлов настроек и согласия
SCHEMA = 1

PROVIDERS_FILE = "providers.json"
CONSENT_FILE = "consent.json"

#: максимальная длина имени провайдера
MAX_NAME_LEN = 100

#: имена полей, в которых может «приползти» ключ: такие значения отбрасываем молча
_SECRET_FIELDS = ("key", "api_key", "apikey", "api-key", "token", "access_token", "secret")

#: обязательные поля описания пресета в presets.json
_PRESET_FIELDS = (
    "id", "title", "kind", "base_url", "models", "model",
    "context_window", "needs_key", "country", "account", "notes",
)

_presets_cache: list[dict] | None = None


class ConfigError(ValueError):
    """Ошибка настроек провайдера; текст пригоден для показа пользователю."""


# --------------------------------------------------------------------------- адреса


def _split_url(base_url: str):
    """Разбирает адрес; если схема не указана, считает её http (для проверок)."""
    url = (base_url or "").strip()
    if "://" not in url:
        url = "http://" + url
    try:
        return urlsplit(url)
    except ValueError:
        return urlsplit("http://")


def _host(base_url: str) -> str:
    """Имя хоста в нижнем регистре (пустая строка, если разобрать не удалось)."""
    host = _split_url(base_url).hostname or ""
    return host.strip().lower().rstrip(".")


def is_local(base_url: str) -> bool:
    """Адрес ведёт на этот же компьютер (localhost, 127.0.0.1, ::1, *.localhost)."""
    host = _host(base_url)
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    return host.endswith(".localhost")


# --------------------------------------------------------------------------- провайдер


@dataclass
class Provider:
    """Одно подключение к модели: адрес, тип, модель и необязательные цены."""

    name: str
    kind: str
    base_url: str
    model: str = ""
    models: list[str] = field(default_factory=list)
    context_window: int | None = None
    preset: str = ""
    price_in: float | None = None
    price_out: float | None = None
    show_usage: bool = True

    def to_dict(self) -> dict:
        """Словарь для providers.json (ключа доступа тут нет и быть не может)."""
        return {
            "name": self.name,
            "kind": self.kind,
            "base_url": self.base_url,
            "model": self.model,
            "models": list(self.models),
            "context_window": self.context_window,
            "preset": self.preset,
            "price_in": self.price_in,
            "price_out": self.price_out,
            "show_usage": self.show_usage,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Provider":
        """Создаёт провайдера из словаря с проверкой (см. `validate_provider`)."""
        return validate_provider(data)


def _positive_int(value: Any, what: str) -> int | None:
    """Положительное целое или None; иначе ConfigError."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{what}: ожидается целое положительное число.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what}: ожидается целое положительное число.") from None
    if number <= 0:
        raise ConfigError(f"{what}: ожидается целое положительное число.")
    return number


def _price(value: Any, what: str) -> float | None:
    """Неотрицательная цена или None; иначе ConfigError."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{what}: ожидается неотрицательное число.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what}: ожидается неотрицательное число.") from None
    if not math.isfinite(number) or number < 0:
        raise ConfigError(f"{what}: ожидается неотрицательное число.")
    return number


def validate_provider(data: Any) -> Provider:
    """Проверяет описание провайдера и возвращает `Provider`.

    Неизвестные поля игнорируются, а поля с ключом («key», «api_key», «token») отбрасываются:
    ключ никогда не попадает в настройки, журналы и `repr()`.
    """
    if isinstance(data, Provider):
        return data
    if not isinstance(data, dict):
        raise ConfigError("Описание провайдера должно быть словарём.")

    # ключи доступа не храним и не показываем
    clean = {
        key: value
        for key, value in data.items()
        if isinstance(key, str) and key.strip().lower() not in _SECRET_FIELDS
    }

    name = clean.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError("Не задано имя провайдера.")
    name = name.strip()
    if len(name) > MAX_NAME_LEN:
        raise ConfigError(f"Имя провайдера слишком длинное: не больше {MAX_NAME_LEN} символов.")

    kind = clean.get("kind")
    kind = kind.strip() if isinstance(kind, str) else ""
    if kind not in KINDS:
        shown = kind or "не указан"
        raise ConfigError(
            f"Неизвестный тип провайдера: «{shown}». Поддерживаются: {', '.join(KINDS)}."
        )

    base_url = clean.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ConfigError("Не задан адрес сервера (base_url).")
    base_url = base_url.strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("Адрес сервера должен начинаться с http:// или https://.")
    if not _host(base_url):
        raise ConfigError("В адресе сервера не указан хост.")
    if base_url.startswith("http://") and not is_local(base_url):
        raise ConfigError(
            "Незащищённый адрес http:// разрешён только для локальных серверов (localhost)."
        )

    model = clean.get("model")
    model = model.strip() if isinstance(model, str) else ""

    raw_models = clean.get("models")
    if raw_models in (None, ""):
        raw_models = []
    if not isinstance(raw_models, list):
        raise ConfigError("Список моделей (models) должен быть списком строк.")
    models = [item.strip() for item in raw_models if isinstance(item, str) and item.strip()]

    context_window = _positive_int(clean.get("context_window"), "Контекстное окно")

    preset = clean.get("preset")
    preset = preset.strip() if isinstance(preset, str) else ""

    price_in = _price(clean.get("price_in"), "Цена входа")
    price_out = _price(clean.get("price_out"), "Цена выхода")

    raw_show = clean.get("show_usage", True)
    show_usage = raw_show if isinstance(raw_show, bool) else True

    return Provider(
        name=name,
        kind=kind,
        base_url=base_url,
        model=model,
        models=models,
        context_window=context_window,
        preset=preset,
        price_in=price_in,
        price_out=price_out,
        show_usage=show_usage,
    )


# --------------------------------------------------------------------------- пресеты


def load_presets() -> list[dict]:
    """Читает и проверяет `presets.json` из пакета. Возвращает копию списка пресетов."""
    global _presets_cache
    if _presets_cache is None:
        _presets_cache = _read_presets()
    return copy.deepcopy(_presets_cache)


def _read_presets() -> list[dict]:
    path = Path(__file__).with_name("presets.json")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Не удалось прочитать список провайдеров {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Файл presets.json повреждён: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("Файл presets.json должен содержать объект JSON.")
    if data.get("schema") != SCHEMA:
        raise ConfigError("Файл presets.json имеет неизвестную версию схемы.")

    items = data.get("presets")
    if not isinstance(items, list) or not items:
        raise ConfigError("В presets.json нет списка провайдеров.")

    presets: list[dict] = []
    seen: set[str] = set()
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ConfigError(f"Провайдер №{number} в presets.json описан неверно.")
        missing = [name for name in _PRESET_FIELDS if name not in item]
        if missing:
            raise ConfigError(
                f"В описании провайдера «{item.get('id') or number}» нет полей: {', '.join(missing)}."
            )
        preset_id = item["id"]
        if not isinstance(preset_id, str) or not preset_id.strip():
            raise ConfigError(f"У провайдера №{number} в presets.json пустой id.")
        preset_id = preset_id.strip()
        if preset_id in seen:
            raise ConfigError(f"Провайдер «{preset_id}» встречается в presets.json дважды.")
        seen.add(preset_id)

        if not isinstance(item["title"], str) or not item["title"].strip():
            raise ConfigError(f"У провайдера «{preset_id}» не задано название (title).")
        kind = item["kind"]
        if kind not in KINDS:
            raise ConfigError(f"У провайдера «{preset_id}» неизвестный тип: «{kind}».")
        base_url = item["base_url"]
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigError(f"У провайдера «{preset_id}» не задан адрес сервера.")
        if base_url.endswith("/"):
            raise ConfigError(f"Адрес провайдера «{preset_id}» не должен заканчиваться на «/».")
        if not base_url.startswith(("http://", "https://")):
            raise ConfigError(f"Адрес провайдера «{preset_id}» должен начинаться с http:// или https://.")
        if not isinstance(item["models"], list) or any(
            not isinstance(model, str) for model in item["models"]
        ):
            raise ConfigError(f"У провайдера «{preset_id}» список моделей должен быть списком строк.")
        if not isinstance(item["model"], str):
            raise ConfigError(f"У провайдера «{preset_id}» поле model должно быть строкой.")
        context_window = item["context_window"]
        if context_window is not None and (
            isinstance(context_window, bool)
            or not isinstance(context_window, int)
            or context_window <= 0
        ):
            raise ConfigError(
                f"У провайдера «{preset_id}» context_window должно быть положительным числом или null."
            )
        if not isinstance(item["needs_key"], bool):
            raise ConfigError(f"У провайдера «{preset_id}» поле needs_key должно быть true или false.")
        if item["country"] is not None and not isinstance(item["country"], str):
            raise ConfigError(f"У провайдера «{preset_id}» поле country должно быть строкой или null.")
        if item["account"] is not None and not isinstance(item["account"], str):
            raise ConfigError(f"У провайдера «{preset_id}» поле account должно быть строкой или null.")
        if not isinstance(item["notes"], str):
            raise ConfigError(f"У провайдера «{preset_id}» поле notes должно быть строкой.")
        presets.append(item)
    return presets


def _find_preset(preset_id: str) -> dict | None:
    """Описание пресета по id (None, если такого нет или файл недоступен)."""
    if not preset_id:
        return None
    try:
        presets = load_presets()
    except ConfigError:
        return None
    for item in presets:
        if item.get("id") == preset_id:
            return item
    return None


def provider_from_preset(preset_id: str, name: str | None = None) -> Provider:
    """Готовое подключение из пресета; имя можно заменить своим."""
    preset = _find_preset(preset_id)
    if preset is None:
        raise ConfigError(f"Неизвестный провайдер: «{preset_id}».")
    title = preset["title"]
    chosen = (name or "").strip() or title
    return Provider(
        name=chosen,
        kind=preset["kind"],
        base_url=preset["base_url"],
        model=preset.get("model") or "",
        models=list(preset.get("models") or []),
        context_window=preset.get("context_window"),
        preset=preset["id"],
    )


# --------------------------------------------------------------------------- согласие


OLLAMA_CLOUD = "https://ollama.com"


def is_cloud_model(model: str) -> bool:
    """Облачная модель Ollama, запускаемая через локальное приложение (`gemma4:cloud`, `gpt-oss:120b-cloud`):
    адрес локальный, но запрос уходит на серверы Ollama."""
    name = (model or "").strip().lower()
    if ":" not in name:
        return False
    return name.rsplit(":", 1)[1].endswith("cloud")


def _local_cloud(provider: Any) -> bool:
    return is_local(getattr(provider, "base_url", "") or "") and is_cloud_model(getattr(provider, "model", "") or "")


def needs_consent(provider: Provider) -> bool:
    """Нужно ли согласие на отправку данных: всё, что уходит с этого компьютера
    (облачные провайдеры и облачные модели Ollama через локальное приложение)."""
    return not is_local(getattr(provider, "base_url", "") or "") or _local_cloud(provider)


def consent_address(provider: Provider) -> str:
    """Адрес, куда на самом деле уходят данные: для облачной модели через локальный Ollama это ollama.com."""
    if _local_cloud(provider):
        return OLLAMA_CLOUD
    return getattr(provider, "base_url", "") or ""


def _preset_for(provider: Any, preset: dict | str | None) -> dict | None:
    """Описание пресета для текста согласия (переданное явно или найденное по provider.preset)."""
    if isinstance(preset, dict):
        return preset
    if isinstance(preset, str) and preset:
        return _find_preset(preset)
    return _find_preset(getattr(provider, "preset", "") or "")


def consent_text(provider: Provider, preset: dict | None = None) -> str:
    """Текст окна согласия: что и куда уходит, где лежит ключ."""
    name = getattr(provider, "name", "") or "провайдеру"
    base_url = consent_address(provider)
    info = _preset_for(provider, preset)
    country = (info or {}).get("country")
    host = _host(base_url) or base_url or "неизвестный сервер"
    if _local_cloud(provider):
        host += " (облачная модель Ollama: запросы идут через приложение Ollama на серверы Ollama)"

    lines = [
        f"Отправлять данные в «{name}»?",
        "",
        "На сервер провайдера уйдут:",
        "• сообщения чата и приложенные к ним файлы (чертежи, фото, PDF, текст);",
        "• ответы инструментов MKGA — сводки и картинки деталей, которые вы показываете модели.",
        "",
        f"Сервер: {host}",
    ]
    if country:
        lines.append(f"Серверы провайдера: {country}")
    lines += [
        "Ключ доступа хранится в диспетчере учётных данных Windows и в файлах не сохраняется.",
        "",
        "Без согласия запросы не отправляются. Отказ запоминается.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- файлы


def _atomic_write(path: Path, text: str) -> None:
    """Запись во временный файл рядом с целевым и атомарная подмена (os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _consent_file() -> Path:
    return data_dir() / CONSENT_FILE


def _consent_key(base_url: str) -> str:
    """Ключ согласия: схема и хост (порт и путь не важны)."""
    parts = _split_url(base_url)
    scheme = (parts.scheme or "https").lower()
    host = (parts.hostname or "").lower().rstrip(".")
    return f"{scheme}://{host}" if host else f"{scheme}://"


def _read_consent() -> dict:
    try:
        raw = _consent_file().read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def consent_state(base_url: str) -> bool | None:
    """Запомненное согласие для адреса: True — разрешено, False — отказ, None — не спрашивали."""
    hosts = _read_consent().get("hosts")
    if not isinstance(hosts, dict):
        return None
    value = hosts.get(_consent_key(base_url))
    return value if isinstance(value, bool) else None


def set_consent(base_url: str, allowed: bool) -> None:
    """Запоминает ответ пользователя (в том числе отказ) для схемы и хоста адреса."""
    hosts = _read_consent().get("hosts")
    if not isinstance(hosts, dict):
        hosts = {}
    hosts[_consent_key(base_url)] = bool(allowed)
    payload = {"schema": SCHEMA, "hosts": hosts}
    try:
        _atomic_write(_consent_file(), json.dumps(payload, ensure_ascii=False, indent=1))
    except OSError as exc:
        raise ConfigError(f"Не удалось сохранить согласие: {exc}") from exc


# --------------------------------------------------------------------------- настройки


class Config:
    """Список провайдеров и активный провайдер (файл providers.json в data_dir())."""

    def __init__(self, providers: list[Provider] | None = None, active: str = "") -> None:
        self.providers: list[Provider] = list(providers or [])
        self.active: str = active or ""
        #: некритичные проблемы, найденные при загрузке (пропущенные провайдеры и т. п.)
        self.problems: list[str] = []
        self.path: Path | None = None

    # -- загрузка и сохранение ------------------------------------------------

    def load(self, path: str | os.PathLike | None = None) -> "Config":
        """Читает настройки. Нет файла — пустая настройка, битый JSON — ConfigError."""
        self.path = Path(path) if path is not None else data_dir() / PROVIDERS_FILE
        self.providers = []
        self.active = ""
        self.problems = []

        if not self.path.exists():
            return self
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"Не удалось прочитать настройки {self.path}: {exc}") from exc
        if not raw.strip():
            return self
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Файл настроек {self.path.name} повреждён (не JSON): {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError("Файл настроек провайдеров должен содержать объект JSON.")

        schema = data.get("schema", SCHEMA)
        if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCHEMA:
            raise ConfigError(
                "Файл настроек создан более новой версией MKGA — обновите программу."
            )

        items = data.get("providers")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise ConfigError("Поле providers в файле настроек должно быть списком.")

        for number, item in enumerate(items, 1):
            try:
                provider = validate_provider(item)
            except ConfigError as exc:
                self.problems.append(f"Провайдер №{number}: {exc}")
                continue
            if self.get(provider.name) is not None:
                self.problems.append(
                    f"Провайдер №{number}: имя «{provider.name}» уже занято — пропущен."
                )
                continue
            self.providers.append(provider)

        active = data.get("active")
        active = active if isinstance(active, str) else ""
        if active and self.get(active) is None:
            self.problems.append(f"Активный провайдер «{active}» не найден.")
            active = ""
        self.active = active
        return self

    def save(self, path: str | os.PathLike | None = None) -> Path:
        """Пишет providers.json (UTF-8, отступ 1, атомарно). Возвращает путь файла."""
        target = Path(path) if path is not None else self.target_path()
        text = self.dumps()
        try:
            _atomic_write(target, text)
        except OSError as exc:
            raise ConfigError(f"Не удалось сохранить настройки {target}: {exc}") from exc
        self.path = target
        return target

    def target_path(self) -> Path:
        """Куда пишется providers.json: путь, из которого прочитали, иначе папка данных чата."""
        return self.path or data_dir() / PROVIDERS_FILE

    def dumps(self) -> str:
        """Текст providers.json, ровно как его пишет `save()` (для записи через сессию отката, A15)."""
        if self.active and self.get(self.active) is None:
            self.active = self.providers[0].name if self.providers else ""
        payload = {
            "schema": SCHEMA,
            "active": self.active,
            "providers": [provider.to_dict() for provider in self.providers],
        }
        return json.dumps(payload, ensure_ascii=False, indent=1)

    # -- работа со списком ----------------------------------------------------

    def get(self, name: str) -> Provider | None:
        """Провайдер по имени (None, если такого нет)."""
        for provider in self.providers:
            if provider.name == name:
                return provider
        return None

    def add(self, provider: Provider | dict) -> Provider:
        """Добавляет провайдера; имя должно быть уникальным."""
        item = validate_provider(provider)
        if self.get(item.name) is not None:
            raise ConfigError(f"Провайдер «{item.name}» уже есть в списке.")
        self.providers.append(item)
        if not self.active:
            self.active = item.name
        return item

    def remove(self, name: str) -> bool:
        """Удаляет провайдера; True, если что-то удалили."""
        provider = self.get(name)
        if provider is None:
            return False
        self.providers.remove(provider)
        if self.active == name:
            self.active = self.providers[0].name if self.providers else ""
        return True

    def replace(self, old_name: str, provider: Provider | dict) -> Provider:
        """Заменяет провайдера `old_name` новым описанием (с сохранением позиции в списке)."""
        current = self.get(old_name)
        if current is None:
            raise ConfigError(f"Провайдер «{old_name}» не найден.")
        item = validate_provider(provider)
        if item.name != old_name and self.get(item.name) is not None:
            raise ConfigError(f"Провайдер «{item.name}» уже есть в списке.")
        index = self.providers.index(current)
        self.providers[index] = item
        if self.active == old_name:
            self.active = item.name
        return item

    def active_provider(self) -> Provider | None:
        """Активный провайдер, иначе первый из списка, иначе None."""
        if self.active:
            provider = self.get(self.active)
            if provider is not None:
                return provider
        return self.providers[0] if self.providers else None
