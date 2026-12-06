"""Команды `python -m mkga recipe ...`: проверка и построение детали по рецепту (задача A02).

Разбор, вычисление выражений и построение живут в `mkga.core.recipe` и `mkga.core.recipe_build`.
Здесь только командная строка, безопасные имена файлов и запись обоих результатов (`.m3d` и
`.mkga.json`) одной сессией отката.

Подключение к `mkga/__main__.py` (одна строка в `build_parser`):

    from . import recipe_cli
    ...
    recipe_cli.register(sub)

`register(subparsers)` добавляет команду `recipe` и ставит каждой подкоманде `func(args) -> int`
(`validate`, `build`, `schema`). Достаточно вызвать `args.func(args)` в `main()`.

Схема (`recipe.schema.json`) печатается командой `recipe schema`. В исходниках она лежит в
`docs/`; в wheel ставится как data-file в `sysconfig.get_path("data")/share/mkga` (см.
`pyproject.toml`); в собранном exe PyInstaller кладёт её в `_MEIPASS/docs` (см. `tools/mkga.spec`).

Правила записи: рядом с деталью сохраняется КАНОНИЧЕСКИЙ ИСХОДНЫЙ рецепт (с выражениями, а не
вычисленный словарь), чтобы различия версий читались построчно. Оба файла идут в ОДНУ сессию
`BackupStore` (`Kompas.save_as` трекает `.m3d`, `session.write_text` пишет рецепт). Существующие
файлы без `--replace` не заменяются; столкновения проверяются до подключения к КОМПАСу и ещё раз
непосредственно перед записью (файл мог появиться, пока строилась деталь). Две сборки в один путь
не пишут одновременно: перед записью папка берётся под замок `.mkga-build.lock` (создаётся атомарно),
поэтому вторая сборка получает понятную ошибку, а не молча перезаписывает первую. Остаётся гонка с
программой, которая пишет те же файлы мимо MKGA: `SaveAs` КОМПАСа не умеет «создать только новый
файл». Символические ссылки на месте результата отвергаются: сессия отката разрешает пути и иначе
записала бы чужой файл. Имя файла берётся из имени входного файла, а не из поля `name` рецепта:
рецепт может прийти от ИИ и содержать путь или запрещённые символы.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import sysconfig
import time
from contextlib import contextmanager
from pathlib import Path

from .core.kompas import KompasError
from .core.recipe import RecipeError, evaluate, parse, to_text
from .core.recipe_build import build
from .core.safe_io import BackupStore, SafeIOError

#: Суффикс рецепта: из `Втулка.mkga.json` получается деталь `Втулка.m3d` и рецепт `Втулка.mkga.json`.
RECIPE_SUFFIX = ".mkga.json"
#: Предел длины основы имени файла (Windows: 255 символов на имя целиком).
MAX_STEM = 120
#: Символы, недопустимые в именах файлов Windows.
_BAD_NAME_CHARS = set('<>:"/\\|?*')
#: Имена устройств Windows: файл с таким именем создать нельзя.
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class RecipeCliError(RuntimeError):
    """Ошибка командной строки рецепта (понятный текст для пользователя, без трассировки)."""


# --- имя файла и пути -----------------------------------------------------------------------------

def safe_stem(input_name: str) -> str:
    """Основа имени выходных файлов из имени входного рецепта.

    Никогда не берётся из поля `name` рецепта. Отбрасывает `.mkga.json` (или другое
    расширение), заменяет недопустимые для Windows символы на `_`, убирает точки и
    пробелы в конце, обходит зарезервированные имена (`CON`, `NUL`, `COM1`...).
    """
    name = Path(str(input_name)).name
    lower = name.lower()
    if lower.endswith(RECIPE_SUFFIX):
        name = name[: -len(RECIPE_SUFFIX)]
    else:
        name = Path(name).stem
    cleaned = "".join("_" if ch in _BAD_NAME_CHARS or ord(ch) < 32 else ch for ch in name)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "recipe"
    if cleaned.split(".")[0].strip().upper() in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:MAX_STEM].rstrip(" .") or "recipe"


def output_paths(input_path: Path, out: Path | None) -> tuple[Path, Path, Path]:
    """Папка и два файла результата: `(папка, деталь.m3d, рецепт.mkga.json)`.

    Без `--out` результат кладётся в НОВУЮ папку рядом с рецептом (`<имя рецепта>/`),
    поэтому образец `docs/recipes/plate.mkga.json` сам не перезаписывается.
    """
    stem = safe_stem(input_path.name)
    out_dir = Path(out) if out is not None else input_path.parent / stem
    return out_dir, out_dir / f"{stem}.m3d", out_dir / f"{stem}{RECIPE_SUFFIX}"


def _check_output_dir(path: Path) -> None:
    """Папка результата: не символическая ссылка и не файл."""
    if path.is_symlink():
        raise RecipeCliError(f"папка результата это символическая ссылка: {path}. "
                             f"Укажите обычную папку в --out")
    if path.exists() and not path.is_dir():
        raise RecipeCliError(f"это файл, а не папка: {path}. Укажите другой --out")


def _check_collisions(paths: list[Path], replace: bool) -> None:
    """Проверить ОБА результата до подключения к КОМПАСу и ещё раз перед записью.

    Символическая ссылка на месте результата отвергается даже с `--replace`: сессия отката
    разрешает пути (`Path.resolve`) и записала бы файл владельцу ссылки.
    """
    for path in paths:
        if path.is_symlink():
            raise RecipeCliError(f"на месте результата символическая ссылка: {path}. "
                                 f"Уберите её или укажите другой --out")
        if path.is_dir():
            raise RecipeCliError(f"на месте файла уже папка: {path}. Укажите другой --out")
    existing = [p for p in paths if p.exists()]
    if existing and not replace:
        shown = ", ".join(str(p) for p in existing)
        raise RecipeCliError(
            f"файлы уже есть: {shown}. Укажите другой --out или --replace, чтобы заменить их"
        )


def _ensure_dir(path: Path) -> list[Path]:
    """Создать папку результата; вернуть созданные папки (для уборки при ошибке)."""
    _check_output_dir(path)
    if path.exists():
        return []
    path.mkdir(parents=True)
    return [path]


def _cleanup_dirs(created: list[Path]) -> None:
    """Убрать созданные нами пустые папки после неудачи (файлы откатывает сессия)."""
    for path in reversed(created):
        try:
            path.rmdir()
        except OSError:
            pass  # не пусто: там чужие файлы, их не трогаем


# --- схема -----------------------------------------------------------------------------------------

def schema_candidates() -> list[Path]:
    """Где искать `recipe.schema.json`: исходники, установленный wheel, собранный exe."""
    candidates = [Path(__file__).resolve().parent.parent / "docs" / "recipe.schema.json"]
    data = sysconfig.get_path("data")
    if data:
        candidates.append(Path(data) / "share" / "mkga" / "recipe.schema.json")
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "docs" / "recipe.schema.json")
    return candidates


def find_schema() -> Path:
    """Найти файл схемы; понятная ошибка, если в поставку его забыли положить."""
    tried = schema_candidates()
    for path in tried:
        if path.is_file():
            return path
    lines = "\n".join(f"  {p}" for p in tried)
    raise RecipeCliError(
        "схема рецепта recipe.schema.json не найдена. Искал:\n"
        f"{lines}\n"
        "В исходниках файл лежит в docs/; в wheel он ставится data-file в share/mkga "
        "(pyproject.toml); для собранного exe добавляется в datas (tools/mkga.spec)."
    )


# --- вспомогательное -------------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    """Прочитать рецепт в UTF-8 (BOM от редактора Windows допускается)."""
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as e:
        raise RecipeCliError(f"файл рецепта не найден: {path}") from e
    except IsADirectoryError as e:
        raise RecipeCliError(f"это папка, а не файл рецепта: {path}") from e
    except UnicodeDecodeError as e:
        raise RecipeCliError(f"файл рецепта не в UTF-8: {path}") from e


def _fmt_number(value, digits: int = 6) -> str:
    try:
        return f"{float(value):.{digits}g}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_bbox(bbox) -> str:
    try:
        return "[" + ", ".join(_fmt_number(v) for v in bbox) + "]"
    except TypeError:
        return str(bbox)


def _connect(args):
    """Фейковый КОМПАС для проверки CLI без установленного КОМПАСа."""
    if args.fake_kompas:
        from .core.fake import make_fake_kompas
        return make_fake_kompas()
    from .core.kompas import connect
    return connect()


def _make_store() -> BackupStore:
    """Хранилище откатов (в тестах подменяется на временную папку)."""
    return BackupStore()


def _close_result(result) -> None:
    """Закрыть созданный нами документ; ошибка закрытия не подменяет причину и не портит успех."""
    if result is None:
        return
    try:
        result.close()
    except Exception:  # noqa: BLE001 - исходная ошибка важнее, документ всё равно создан нами
        pass


def _rollback_session(session) -> None:
    """Откатить неудачную сессию; предупредить, если откат сам не удался.

    Ловим любое исключение: ошибка отката не должна подменять исходную причину сбоя сборки.
    """
    try:
        session.rollback()
    except Exception as e:  # noqa: BLE001 - исходная ошибка важнее ошибки отката
        print(f"Предупреждение: откат не удался: {e}", file=sys.stderr)


def _abort(result, session, created_dirs: list[Path]) -> None:
    """Убрать следы неудачной сборки: документ, сессию отката и созданные нами папки.

    Документ закрывается ПЕРВЫМ: на Windows файл `.m3d` занят КОМПАСом, пока документ открыт,
    поэтому откат не смог бы его убрать. Ошибка закрытия не мешает откату.
    """
    _close_result(result)
    if session is not None:
        _rollback_session(session)
    _cleanup_dirs(created_dirs)


@contextmanager
def _build_lock(out_dir: Path):
    """Исключительный замок папки результата: две сборки в один путь не пишут одновременно.

    Замок это файл `.mkga-build.lock`, создаваемый атомарно (`O_EXCL`). Вторая сборка получает
    понятную ошибку, а не молча перезаписывает первую. Остаётся гонка с программой, которая пишет
    те же файлы мимо MKGA: `SaveAs` КОМПАСа не умеет «создать только новый файл». Замок снимается
    в `finally`; если процесс убили, файл `.mkga-build.lock` придётся удалить вручную.
    """
    lock = out_dir / ".mkga-build.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as e:
        raise RecipeCliError(
            f"в папке результата уже идёт сборка: {out_dir}. Дождитесь её конца; "
            f"если сборка была прервана, удалите файл {lock.name}"
        ) from e
    try:
        os.write(fd, f"pid={os.getpid()} time={time.time():.0f}\n".encode("ascii"))
        yield lock
    finally:
        os.close(fd)
        try:
            lock.unlink()
        except OSError:
            pass  # замок уже убран или папка исчезла: исходная ошибка важнее


def _fail(message: str) -> int:
    print(f"Ошибка: {message}", file=sys.stderr)
    return 1


# --- команды ---------------------------------------------------------------------------------------

def _validate_assembly(path: Path, text: str) -> int:
    """Рецепт сборки (A16, `type: assembly`): проверка без КОМПАСа."""
    from .core import assembly
    try:
        evaluated = assembly.evaluate(assembly.parse(text))
    except RecipeError as e:
        return _fail(str(e))
    print(f"OK: сборка {evaluated.get('name') or path.stem} ({path})")
    print(f"  деталей: {len(evaluated['parts'])}, компонентов: {len(evaluated['components'])}, "
          f"сопряжений: {len(evaluated['mates'])}")
    return 0


def _cmd_validate(args) -> int:
    path = Path(args.file)
    try:
        text = _read_text(path)
        try:
            from .core.assembly import is_assembly
            if is_assembly(json.loads(text)):
                return _validate_assembly(path, text)
        except (ValueError, RecursionError):
            pass                       # не JSON: понятную ошибку даст разбор рецепта детали
        parsed = parse(text)
        evaluated = evaluate(parsed)
    except (RecipeCliError, RecipeError, OSError, UnicodeError) as e:
        return _fail(str(e))

    name = evaluated.get("name") or path.stem
    print(f"OK: {name} ({path})")
    print(f"  операций: {len(evaluated['ops'])}")
    print(f"  параметров: {len(evaluated['params'])}")
    expect = evaluated.get("expect") or {}
    volume = expect.get("volume_mm3")
    if volume is not None:
        print(f"  ожидаемый объём: {_fmt_number(volume)} мм3")
    bbox = expect.get("bbox_mm")
    if bbox is not None:
        print(f"  ожидаемый габарит: {_fmt_bbox(bbox)} мм")
    return 0


def _cmd_build(args) -> int:
    input_path = Path(args.file)
    replace = bool(args.replace)
    try:
        parsed = parse(_read_text(input_path))
        evaluate(parsed)  # выражения и expect проверяются до подключения к КОМПАСу
        canonical = to_text(parsed)  # канонический ИСХОДНЫЙ рецепт: выражения сохраняются
        out_dir, m3d_path, recipe_path = output_paths(input_path, args.out)
        _check_output_dir(out_dir)
        _check_collisions([m3d_path, recipe_path], replace)
    except (RecipeCliError, RecipeError, OSError, UnicodeError) as e:
        return _fail(str(e))

    store = _make_store()
    created_dirs: list[Path] = []
    result = None
    session = None
    session_id = ""
    try:
        kompas = _connect(args)
        created_dirs = _ensure_dir(out_dir)
        result = build(parsed, kompas)
        session = store.begin("recipe", f"Построить {m3d_path.stem}")
        session_id = session.info.id
        # Замок и повторная проверка прямо перед записью: пока строилась деталь, файлы и папка могли
        # подмениться, а вторая сборка в тот же путь не должна молча перезаписать первую.
        with _build_lock(out_dir):
            _check_output_dir(out_dir)
            _check_collisions([m3d_path, recipe_path], replace)
            result.part.save_as(session, m3d_path)
            # КОМПАС уже создал .m3d: файл рецепта мог появиться за время сохранения.
            _check_collisions([recipe_path], replace)
            session.write_text(recipe_path, canonical)
            session.commit()
    except (RecipeCliError, RecipeError, KompasError, SafeIOError, OSError, UnicodeError) as e:
        _abort(result, session, created_dirs)
        result = None
        return _fail(str(e))
    except BaseException:
        # Неожиданная ошибка (RuntimeError, TypeError, Ctrl+C): следы убираем, причину не скрываем.
        _abort(result, session, created_dirs)
        result = None
        raise
    finally:
        _close_result(result)

    print(f"Построено: {m3d_path}")
    print(f"Рецепт:    {recipe_path}")
    print(f"Объём:     {_fmt_number(result.volume_mm3)} мм3")
    if result.bbox_mm is not None:
        print(f"Габарит:   {_fmt_bbox(result.bbox_mm)} мм")
    if session_id:
        print(f"Откат:     python -m mkga undo {session_id}")
    return 0


def _cmd_schema(args) -> int:
    try:
        path = find_schema()
        text = path.read_text(encoding="utf-8-sig")
    except (RecipeCliError, OSError, UnicodeError) as e:
        return _fail(str(e))
    try:
        json.loads(text)  # схема обязана быть настоящим JSON, а не «похожим»
    except ValueError as e:
        return _fail(f"файл схемы повреждён ({path}): {e}")
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


_HANDLERS = {
    "validate": _cmd_validate,
    "build": _cmd_build,
    "schema": _cmd_schema,
}


def run(args) -> int:
    """Точка входа для `main()`: выполняет подкоманду из `recipe_action`."""
    action = getattr(args, "recipe_action", None)
    handler = _HANDLERS.get(action)
    if handler is None:
        print("Укажите действие: recipe validate <файл> | recipe build <файл> [--out <папка>] | recipe schema",
              file=sys.stderr)
        return 2
    return handler(args)


def register(subparsers, name: str = "recipe") -> argparse.ArgumentParser:
    """Добавить в `main()` команду `recipe` (validate | build | schema).

    Возвращает созданный парсер; подкоманды несут `func(args) -> int`.
    """
    parser = subparsers.add_parser(
        name,
        help="деталь как код: проверить рецепт, построить деталь, напечатать схему",
        description="Рецепт детали (*.mkga.json): проверка без КОМПАСа, построение в скрытом "
                    "документе и сохранение через сессию отката.",
    )
    parser.set_defaults(func=run, recipe_action=None)
    actions = parser.add_subparsers(dest="recipe_action", metavar="ДЕЙСТВИЕ")

    v = actions.add_parser("validate", help="проверить рецепт без КОМПАСа")
    v.add_argument("file", type=Path, help="файл рецепта *.mkga.json")
    v.set_defaults(func=_cmd_validate)

    b = actions.add_parser("build", help="построить деталь в КОМПАСе и сохранить .m3d и .mkga.json")
    b.add_argument("file", type=Path, help="файл рецепта *.mkga.json")
    b.add_argument("--out", type=Path, default=None,
                   help="папка результата (по умолчанию новая папка <имя рецепта> рядом с файлом)")
    b.add_argument("--replace", action="store_true",
                   help="заменить уже существующие .m3d и .mkga.json (с откатом в журнале)")
    b.add_argument("--fake-kompas", action="store_true",
                   help="не подключаться к КОМПАСу, а использовать фейковый (для разработки)")
    b.set_defaults(func=_cmd_build)

    s = actions.add_parser("schema", help="напечатать схему рецепта (JSON Schema)")
    s.set_defaults(func=_cmd_schema)
    return parser
