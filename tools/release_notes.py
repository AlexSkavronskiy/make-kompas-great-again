"""Текст описания релиза из CHANGELOG.md (для workflow `release.yml` и для ручной публикации).

    python tools/release_notes.py 0.2.1            # раздел «## 0.2.1 Beta (...)» из CHANGELOG.md + шапка про установку и проверку
    python tools/release_notes.py 0.2.1 --out notes.md

Берёт раздел CHANGELOG, заголовок которого начинается с «## <версия>», до следующего «## ». Если раздела нет, завершается с ошибкой
(релиз без описания не выпускаем). Шапка: неофициальный проект, установка, обновление, проверка контрольной суммы.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mkga.console import ensure_utf8_output  # noqa: E402

HEADER = """Неофициальный проект, с АСКОН не связан.

**Установка:** скачайте `MKGA-{version}-windows.zip`, распакуйте в папку, где у вас есть право записи, запустите `MKGA.exe` (Python не нужен). Подробно: [docs/INSTALL.md](https://github.com/Plovvv/make-kompas-great-again/blob/v{version}/docs/INSTALL.md).
**Обновление:** хаб версии 0.2.1 и новее сам сообщает о новых релизах и обновляется после вашего согласия; до 0.2.1 обновляйте вручную (скачать zip и заменить папку, данные в `%APPDATA%\\MKGA` не затрагиваются).
**Контрольная сумма:** `SHA256SUMS.txt` в этом релизе; сравнить: `Get-FileHash MKGA-{version}-windows.zip`.
exe не подписан: Windows SmartScreen может показать предупреждение («Подробнее» → «Выполнить в любом случае»).

---

"""


def section(version: str, text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if re.match(rf"^## {re.escape(version)}(\s|$)", line)), None)
    if start is None:
        raise SystemExit(f"В CHANGELOG.md нет раздела для версии {version}")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = "\n".join(lines[start + 1:end]).strip()
    if not body:
        raise SystemExit(f"Раздел {version} в CHANGELOG.md пуст")
    return body


def build(version: str, changelog: str) -> str:
    return HEADER.format(version=version) + section(version, changelog) + "\n"


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_output()  # в CI на Windows вывод идёт не в UTF-8
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("version", help="версия без «v», например 0.2.1")
    ap.add_argument("--out", type=Path, help="записать в файл (UTF-8), иначе в stdout")
    ap.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    args = ap.parse_args(argv)
    text = build(args.version.lstrip("vV"), args.changelog.read_text(encoding="utf-8"))
    if args.out:
        args.out.write_text(text, encoding="utf-8", newline="\n")
        print(f"Записано: {args.out}")
    else:
        sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
