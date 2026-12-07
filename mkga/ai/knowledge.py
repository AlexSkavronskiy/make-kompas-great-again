"""Знания для ИИ-агента (задача A18): руководство по моделированию и библиотека образцов рецептов.

Файлы лежат рядом с модулем и находятся через `Path(__file__).with_name(...)`, поэтому одинаково
работают из исходников и из сборки PyInstaller (каталоги `mkga/ai` и `mkga/ai/recipes` добавлены
в `tools/mkga.spec`).

- `modeling_guide.md` — единственный источник руководства; короткая часть между маркерами
  `<!-- short:start -->` и `<!-- short:end -->` идёт в системные подсказки, полная доступна инструментом
  `modeling_guide`;
- `recipes/index.json` — каталог образцов, `recipes/*.mkga.json` — сами рецепты.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

_GUIDE_PATH = Path(__file__).with_name("modeling_guide.md")
_RECIPES_DIR = Path(__file__).with_name("recipes")
_INDEX_PATH = _RECIPES_DIR / "index.json"

SHORT_START = "<!-- short:start -->"
SHORT_END = "<!-- short:end -->"


@dataclass(frozen=True)
class Example:
    """Запись библиотеки образцов (`recipes/index.json`)."""

    name: str            # имя файла без .mkga.json, например "bushing"
    title: str           # русское название
    tags: tuple[str, ...]
    description: str
    file: str            # имя файла внутри mkga/ai/recipes
    verified_live: bool  # True только для рецептов, построенных на живом КОМПАСе


def guide_text() -> str:
    """Полное руководство (`mkga/ai/modeling_guide.md`)."""
    return _GUIDE_PATH.read_text(encoding="utf-8")


def guide_short() -> str:
    """Короткая часть руководства между маркерами `short:start` и `short:end` (без маркеров)."""
    text = guide_text()
    try:
        start = text.index(SHORT_START) + len(SHORT_START)
        end = text.index(SHORT_END, start)
    except ValueError:
        raise ValueError("в modeling_guide.md нет маркеров короткой части руководства") from None
    return text[start:end].strip()


def guide_section(title: str) -> str | None:
    """Один раздел `## ...` по подстроке заголовка без учёта регистра; нет раздела — None."""
    needle = str(title).strip().casefold()
    if not needle:
        return None
    text = guide_text().replace(SHORT_START, "").replace(SHORT_END, "")
    headings = list(re.finditer(r"(?m)^##(?!#)\s+(.+?)\s*$", text))
    for index, match in enumerate(headings):
        if needle not in match.group(1).casefold():
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        return text[match.start():end].strip()
    return None


def examples() -> list[Example]:
    """Все образцы библиотеки в порядке `recipes/index.json`."""
    data = json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
    records = data["examples"] if isinstance(data, dict) else data
    result = []
    for item in records:
        tags = tuple(str(tag) for tag in item.get("tags", ()))
        result.append(Example(
            name=str(item["name"]),
            title=str(item["title"]),
            tags=tags,
            description=str(item.get("description", "")),
            file=str(item["file"]),
            verified_live=bool(item.get("verified_live", False)),
        ))
    return result


def search_examples(query: str, limit: int = 5) -> list[Example]:
    """Поиск по словам запроса в названии, тегах и описании (все слова, без учёта регистра).

    Пустой запрос возвращает все образцы (с учётом `limit`).
    """
    words = [word for word in str(query).casefold().split() if word]
    limit = max(0, int(limit))
    if limit == 0:
        return []
    found = []
    for example in examples():
        haystack = " ".join((example.title, *example.tags, example.description)).casefold()
        if all(word in haystack for word in words):
            found.append(example)
        if len(found) >= limit:
            break
    return found


def example_recipe(name: str) -> dict:
    """Рецепт образца по имени из индекса. Неизвестное имя — `KeyError`."""
    for example in examples():
        if example.name == name:
            path = _RECIPES_DIR / example.file
            if path.parent != _RECIPES_DIR or not path.is_file():
                raise KeyError(name)
            return json.loads(path.read_text(encoding="utf-8"))
    raise KeyError(name)