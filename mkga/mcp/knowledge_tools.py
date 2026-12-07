"""Инструменты MCP со знаниями для моделирования (задача A18, только чтение).

`modeling_guide` отдаёт руководство по моделированию (целиком или один раздел), `recipe_examples`
ищет образцы рецептов, `recipe_example` возвращает рецепт по имени. Файлы лежат в пакете
`mkga/ai` (`knowledge.py`), ничего не пишут и не обращаются к КОМПАСу.
"""

from __future__ import annotations

import json

from ..ai import knowledge
from .tools import Tool, ToolEnv, ToolResult, error_result, text_result


def modeling_guide(env: ToolEnv, arguments: dict) -> ToolResult:
    """Полное руководство или один раздел `## ...` по подстроке заголовка."""
    section = arguments.get("section")
    if section:
        text = knowledge.guide_section(section)
        if text is None:
            return error_result(f"Раздел руководства «{section}» не найден. "
                                "Запросите руководство целиком без параметра section.")
        return text_result(text)
    return text_result(knowledge.guide_text())


def recipe_examples(env: ToolEnv, arguments: dict) -> ToolResult:
    """Список образцов: имя, русское название, теги, описание и отметка живой проверки."""
    query = arguments.get("query", "")
    limit = arguments.get("limit", 5)
    found = knowledge.search_examples(query, limit=limit)
    if not found:
        return error_result(f"По запросу «{query}» образцы не найдены. "
                            "Попробуйте слова «втулка», «фланец», «кронштейн», «паз», «вращение».")
    lines = [f"Найдено образцов: {len(found)}."]
    for example in found:
        live = "да" if example.verified_live else "нет"
        lines.append(f"- {example.name} — {example.title}; проверен на живом КОМПАСе: {live}. "
                     f"{example.description}")
    lines.append("Рецепт целиком: recipe_example с параметром name.")
    data = [{
        "name": example.name,
        "title": example.title,
        "tags": list(example.tags),
        "description": example.description,
        "verified_live": example.verified_live,
    } for example in found]
    return text_result("\n".join(lines), data)


def recipe_example(env: ToolEnv, arguments: dict) -> ToolResult:
    """JSON рецепта по имени; неизвестное имя — ошибка со списком доступных имён."""
    name = arguments["name"]
    try:
        recipe = knowledge.example_recipe(name)
    except KeyError:
        available = ", ".join(example.name for example in knowledge.examples())
        return error_result(f"Образец «{name}» не найден. Доступные имена: {available}")
    return text_result(json.dumps(recipe, ensure_ascii=False, indent=2))


TOOLS: list[Tool] = [
    Tool(
        name="modeling_guide",
        description="Руководство MKGA по моделированию деталей в КОМПАС-3D: плоскости XOY/XOZ/YOZ и знаки "
                    "их осей, порядок операций рецепта, проверка объёма и габарита через expect, частые "
                    "ошибки и как пользоваться образцами. Без section возвращает руководство целиком, "
                    "с section — один раздел по подстроке заголовка (например «Плоскости» или «expect»).",
        input_schema={
            "type": "object",
            "properties": {
                "section": {"type": "string", "maxLength": 100,
                            "description": "часть заголовка раздела, например «Частые ошибки»"},
            },
            "additionalProperties": False,
        },
        handler=modeling_guide,
    ),
    Tool(
        name="recipe_examples",
        description="Поиск по библиотеке образцов рецептов деталей MKGA: втулка, шайба, пластина, гайка, "
                    "ступенчатый вал, уголок, фланец, кронштейн, колпачок, пластина с пазом. Запрос — слова "
                    "из названия, тегов или описания (например «фланец отверстия» или «вращение»). "
                    "Возвращает name, название, теги, описание и verified_live (построено ли на живом КОМПАС).",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": 200,
                          "description": "слова для поиска; пустая строка — все образцы"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20,
                          "description": "сколько образцов вернуть (по умолчанию 5)"},
            },
            "additionalProperties": False,
        },
        handler=recipe_examples,
    ),
    Tool(
        name="recipe_example",
        description="Готовый рецепт детали из библиотеки MKGA по имени (имена даёт recipe_examples), "
                    "например bushing, flange, bracket, cup, slot-plate. Возвращает JSON, который можно "
                    "проверить recipe_validate, изменить под размеры задания и построить после предпросмотра. "
                    "У новых образцов expect посчитан по формуле, но на живом КОМПАСе они не проверены.",
        input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 100,
                         "description": "имя образца из recipe_examples, например bushing"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=recipe_example,
    ),
]