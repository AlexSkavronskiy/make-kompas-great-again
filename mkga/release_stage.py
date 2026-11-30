"""Стадия версии: пока мажорная цифра 0, проект и моды показываются как Beta (обычная практика: 0.x это ещё не стабильный выпуск)."""

from __future__ import annotations


def is_beta(version: str) -> bool:
    """Версия ниже 1.0 (0.x.y, а также «dev» и непонятная строка не считается Beta: показывается как есть)."""
    head = str(version).strip().lstrip("vV").split(".")[0]
    return head.isdigit() and int(head) == 0


def label(version: str) -> str:
    """Версия для показа пользователю: «0.13.0 Beta», начиная с 1.0 просто «1.0.0»."""
    version = str(version).strip().lstrip("vV")
    return f"{version} Beta" if is_beta(version) else version
