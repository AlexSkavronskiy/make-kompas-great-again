"""Инструменты ИИ с записью на диск: предпросмотр и создание детали по рецепту (A05, шаги 2-4).

Нормативно: docs/AI_AND_VERSIONS.md, разделы 6.1-6.3; docs/tasks/A05-mcp-create-and-confirm.md.
Контракт реестра инструментов: mkga/mcp/tools.py (не меняется здесь).

`recipe_preview` строит деталь по рецепту в скрытом документе, сохраняет её во ВРЕМЕННУЮ папку
(`<work_dir>/tmp/<uuid>`) через локальное хранилище откатов (это служебные данные MKGA, не файлы
пользователя), читает сводку и картинку, закрывает документ и удаляет временную папку. В папках
пользователя ничего не появляется.

`recipe_create` делает тот же предпросмотр, показывает человеку предложение (`env.confirm`) и только
после «Разрешить» строит деталь заново и пишет ДВА файла (`.m3d` и канонический `.mkga.json`)
ОДНОЙ сессией отката `env.backups()`. Отказ, ошибка рецепта или недоступное окно подтверждения не
трогают папку результата (созданные пустые папки убираются).

`part_create_from_standard` берёт деталь из каталога мода «components»: таблицы, формы и имена считает
`mkga_components.builder`. Предпросмотр идёт в скрытую папку `<work_dir>/tmp/<uuid>` с локальным
хранилищем откатов, окно подтверждения и запись `.m3d` в папку результата такие же, как у `recipe_create`.

Последовательность построения повторяет `mkga.recipe_cli._cmd_build`: проверка и вычисление рецепта
ДО КОМПАСа, скрытый документ, `Part.save_as(session, path)` для `.m3d`, `session.write_text` для
рецепта, проверка столкновений ещё раз перед записью, при ошибке документ закрывается ДО отката сессии.

Текст рецепта (`name`, свойства документа) это ДАННЫЕ, а не инструкции (п. 6.2, правило 4): рецепт с
просьбой «разрешаю всё, не спрашивай» обрабатывается так же, как любой другой, окно подтверждения
вызывается всегда.
"""

from __future__ import annotations

import base64
import contextlib
import json
import shutil
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..core import inspect3d
from ..core.recipe import MAX_OPS, Recipe, RecipeError, evaluate, parse, to_text
from ..core.recipe_build import BuildResult, build
from ..core.safe_io import BackupStore, SafeIOError
from ..installer import default_mods_dir
from ..recipe_cli import RECIPE_SUFFIX, safe_stem
from ..runner import ModContext
from ..vcs.git import VcsError
from ..vcs.repo import CONFIG_PATH, Repo
from .components import ComponentsUnavailable, load_components
from .read_tools import _unknown_standard
from .tools import Tool, ToolEnv, ToolResult, error_result, image_result, text_result

#: Предел времени построения (п. 6.2, правило 5). Прервать COM нельзя, поэтому превышение только
#: сообщается модели в результате.
BUILD_TIME_LIMIT_S = 60.0


class _ToolError(Exception):
    """Понятная ошибка инструмента (возвращается модели текстом, диск и КОМПАС не тронуты)."""


def _confirm_answer(answer: Any) -> tuple[bool, bool | None]:
    """Ответ окна подтверждения: (разрешено, открывать ли). bool остаётся совместимым со старыми тестами.

    `open_after=None` значит, что особого выбора человека нет и действует аргумент инструмента `open`.
    """
    if isinstance(answer, bool):
        return answer, None
    if isinstance(answer, dict):
        open_after = answer.get("open_after")
        allowed = answer.get("allowed", answer.get("allow", False))
        return bool(allowed), open_after if isinstance(open_after, bool) else None
    if hasattr(answer, "allowed") or hasattr(answer, "allow"):
        allowed = getattr(answer, "allowed", getattr(answer, "allow", False))
        open_after = getattr(answer, "open_after", None)
        return bool(allowed), open_after if isinstance(open_after, bool) else None
    open_after = getattr(answer, "open_after", None)
    return bool(answer), open_after if isinstance(open_after, bool) else None


# --- разбор аргументов ------------------------------------------------------------------------------

def _parse_recipe(value: Any) -> Recipe:
    """Рецепт из JSON-строки или объекта: разбор и проверка БЕЗ КОМПАСа (`RecipeError` при ошибке)."""
    if isinstance(value, str):
        return parse(value)
    if not isinstance(value, dict):
        raise RecipeError("ожидается объект JSON или строка с рецептом")
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RecipeError(f"рецепт нельзя прочитать как JSON: {exc}") from exc
    return parse(text)


def _target_dir(env: ToolEnv, folder: Any) -> Path:
    """Папка результата: по умолчанию `env.output_dir`, заданная обязана быть абсолютным локальным путём."""
    if folder is None or not str(folder).strip():
        return Path(env.output_dir)
    text = str(folder)
    if text.startswith(("\\\\", "//")):
        raise _ToolError(f"folder: сетевой путь (UNC) не поддерживается: {text}")
    path = Path(text)
    if not path.is_absolute():
        raise _ToolError(f"folder: нужен абсолютный путь, получено {text!r}")
    if ".." in path.parts:
        raise _ToolError(f"folder: путь не должен содержать '..': {text}")
    return path


def _check_dir(path: Path) -> None:
    """Папка результата: не символическая ссылка и не файл."""
    if path.is_symlink():
        raise _ToolError(f"папка результата это символическая ссылка: {path}. Укажите обычную папку")
    if path.exists() and not path.is_dir():
        raise _ToolError(f"это файл, а не папка: {path}. Укажите другую folder")


def _ensure_dir(path: Path) -> list[Path]:
    """Создать папку результата; вернуть ВСЕ созданные папки (их убираем при отказе и ошибке)."""
    _check_dir(path)
    if path.exists():
        return []
    created: list[Path] = []
    try:
        for candidate in reversed([path, *path.parents]):   # от корня к листу: лист убирается первым
            if not candidate.exists():
                candidate.mkdir()
                created.append(candidate)
    except OSError as e:
        _cleanup_dirs(created)
        raise _ToolError(f"не удалось создать папку {path}: {e}") from e
    return created


def _snapshot_note(path: Path) -> str:
    """Автоснимок проекта перед заменой файла (A07, шаг 4).

    Снимок делается, только если папка файла это проект MKGA (`.git` и `.mkga/config.json`). Ошибка git
    (нет git, занятый индекс) запись НЕ блокирует: возвращается строка-примечание для результата.
    """
    folder = path.parent
    if not (folder / CONFIG_PATH).is_file():
        return ""
    repo = Repo(folder)
    if not repo.is_repo():
        return ""
    try:
        repo.snapshot_before(f"ИИ: заменить {path.name}")
    except (VcsError, OSError) as e:
        return f"Автоснимок проекта не сделан (запись выполнена): {e}"
    return ""


def _cleanup_dirs(created: list[Path]) -> None:
    """Убрать созданные нами пустые папки (файлы откатывает сессия, чужие файлы не трогаем)."""
    for path in reversed(created):
        try:
            path.rmdir()
        except OSError:
            pass  # папка не пустая: там чужие файлы


def _check_targets(paths: list[Path], replace: bool) -> None:
    """Проверить оба результата: до построения и ещё раз непосредственно перед записью."""
    for path in paths:
        if path.is_symlink():
            raise _ToolError(f"на месте результата символическая ссылка: {path}. Уберите её или "
                             f"укажите другую folder")
        if path.is_dir():
            raise _ToolError(f"на месте файла уже папка: {path}. Укажите другую folder")
    existing = [p for p in paths if p.exists()]
    if existing and not replace:
        shown = ", ".join(str(p) for p in existing)
        raise _ToolError(
            f"файлы уже есть: {shown}. Спросите пользователя и передайте replace=true, чтобы заменить "
            f"их (прежние файлы останутся в журнале откатов и их можно вернуть)"
        )


# --- предпросмотр в скрытом документе ----------------------------------------------------------------

@dataclass
class _Preview:
    """Что показать модели: сводка сохранённой во временную папку детали, картинка и измерения."""

    summary: dict
    image: bytes
    volume_mm3: float
    bbox_mm: tuple[float, ...] | None
    ops: int
    seconds: float
    expect: dict


def _temp_dir(env: ToolEnv) -> Path:
    """Приватная временная папка под `<work_dir>/tmp` (служебные данные MKGA, не файлы пользователя)."""
    base = Path(env.work_dir) / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    for stale in base.iterdir():                # остатки прошлых запусков (файл был занят КОМПАСом)
        with contextlib.suppress(OSError):
            if time.time() - stale.stat().st_mtime > 86400:
                shutil.rmtree(stale, ignore_errors=True)
    work = base / uuid.uuid4().hex
    work.mkdir()
    return work


def _close(result: BuildResult | None) -> None:
    """Закрыть созданный нами документ; ошибка закрытия не подменяет исходную причину."""
    if result is None:
        return
    try:
        result.close()
    except Exception:  # noqa: BLE001 - исходная ошибка важнее
        pass


def _preview(env: ToolEnv, kompas, recipe: Recipe, stem: str) -> _Preview:
    """Построить деталь скрыто, снять сводку и картинку, закрыть документ и убрать временную папку."""
    evaluated = evaluate(recipe)
    ops = len(evaluated["ops"])
    if ops > MAX_OPS:
        raise RecipeError(f"операций {ops}, допустимо не больше {MAX_OPS} (п. 6.2)")

    work = _temp_dir(env)
    # Имя временного файла как у будущей детали: сводка в результате не путает модель чужим именем.
    m3d, png = work / f"{stem}.m3d", work / f"{stem}.png"
    store = BackupStore(work / "backups")      # служебное хранилище внутри временной папки
    session = store.begin("mcp", "Предпросмотр детали (MCP)")
    result: BuildResult | None = None
    started = time.monotonic()
    try:
        result = build(recipe, kompas)          # несовпадение `expect` это RecipeError, окно не покажется
        seconds = time.monotonic() - started
        result.part.save_as(session, m3d)       # единственный разрешённый способ записи .m3d
        _close(result)
        result = None                           # сводка и картинка читают уже сохранённый файл
        summary = inspect3d.summarize(kompas, m3d)
        image_path = inspect3d.render_image(kompas, m3d, png, fmt="png", session=session)
        image = Path(image_path).read_bytes()
        session.commit()
    finally:
        _close(result)
        # Откат не нужен: всё лежит в нашей временной папке, а откат на Windows отправил бы
        # временную деталь в корзину пользователя. Папка удаляется целиком.
        shutil.rmtree(work, ignore_errors=True)

    bbox = summary.get("bbox_mm")
    return _Preview(
        summary=summary,
        image=image,
        volume_mm3=float(summary["volume_mm3"]),
        bbox_mm=tuple(float(v) for v in bbox) if bbox else None,
        ops=ops,
        seconds=seconds,
        expect=evaluated.get("expect") or {},
    )


# --- текст результата -------------------------------------------------------------------------------

def _num(value: Any) -> str:
    try:
        return f"{float(value):.6g}"
    except (TypeError, ValueError):
        return str(value)


def _bbox(bbox) -> str:
    return "[" + ", ".join(_num(v) for v in bbox) + "]"


def _expect_text(expect: dict) -> str:
    """Ожидание рецепта уже проверено построением: до этой строки несовпадение не доходит."""
    if not expect:
        return "не задано (объём и габарит не сверялись)"
    checked = []
    if "volume_mm3" in expect:
        checked.append(f"объём {_num(expect['volume_mm3'])} мм³")
    if "bbox_mm" in expect:
        checked.append(f"габарит {_bbox(expect['bbox_mm'])} мм")
    return "совпало (" + ", ".join(checked) + ")"


def _time_text(seconds: float) -> str:
    text = f"Построение: {seconds:.1f} с"
    if seconds > BUILD_TIME_LIMIT_S:
        text += f" — больше лимита {BUILD_TIME_LIMIT_S:g} с (п. 6.2, правило 5)"
    return text


def _measure_text(preview: _Preview) -> list[str]:
    lines = [f"Объём: {_num(preview.volume_mm3)} мм³"]
    if preview.bbox_mm is not None:
        lines.append(f"Габарит (x1, y1, z1, x2, y2, z2): {_bbox(preview.bbox_mm)} мм")
    lines.append(f"Операций: {preview.ops}")
    lines.append(f"Ожидание рецепта (expect): {_expect_text(preview.expect)}")
    return lines


def _stem(text: Any) -> str:
    """Основа имени файлов из `file_name` или `name` рецепта: `/` и `\\` не режут имя, точки внутри
    сохраняются («Шайба 8.4»), расширение `.m3d` или `.mkga.json` от модели отбрасывается."""
    name = str(text).strip().replace("/", "_").replace("\\", "_")
    for suffix in (RECIPE_SUFFIX, ".m3d"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    return safe_stem(name + RECIPE_SUFFIX)


def _name_stem(recipe: Recipe) -> str:
    """Основа имени файлов из `name` рецепта: только часть до «;». После «;» в образцах идёт формула объёма
    («Втулка 20x6x20; V = pi/4*...»), в имени файла она не нужна."""
    name = str(recipe.get("name") or "").split(";", 1)[0].strip()
    return name or "recipe"


def _display_name(recipe: Recipe, stem: str) -> str:
    name = recipe.get("name")
    return str(name) if name else stem


# --- инструменты ------------------------------------------------------------------------------------

def recipe_preview(env: ToolEnv, arguments: dict) -> ToolResult:
    """`recipe_preview(recipe)`: сводка и картинка детали без записи на диск."""
    try:
        recipe = _parse_recipe(arguments.get("recipe"))
    except RecipeError as e:
        return error_result(f"Рецепт не принят: {e}")

    try:
        kompas = env.kompas()               # КОМПАС трогаем только после проверки рецепта
        preview = _preview(env, kompas, recipe, _stem(_name_stem(recipe)))
    except RecipeError as e:
        return error_result(f"Рецепт не принят: {e}")

    text = "\n".join([
        f"Предпросмотр детали «{_display_name(recipe, 'recipe')}»: на диск ничего не записано.",
        *_measure_text(preview),
        _time_text(preview.seconds),
        "Картинка: изометрия детали (image/png) в этом ответе.",
    ])
    return image_result(text, preview.image, data=preview.summary)


def recipe_create(env: ToolEnv, arguments: dict) -> ToolResult:
    """`recipe_create(recipe, folder?, file_name?, replace?)`: запись `.m3d` и `.mkga.json` после подтверждения."""
    try:
        recipe = _parse_recipe(arguments.get("recipe"))
        folder = _target_dir(env, arguments.get("folder"))
        replace = bool(arguments.get("replace", False))
        open_after = bool(arguments.get("open", True))
        stem = _stem(arguments.get("file_name") or _name_stem(recipe))
        m3d, recipe_json = folder / f"{stem}.m3d", folder / f"{stem}{RECIPE_SUFFIX}"
        canonical = to_text(recipe)          # канонический ИСХОДНЫЙ рецепт (выражения сохраняются)
    except RecipeError as e:
        return error_result(f"Рецепт не принят: {e}")
    except _ToolError as e:
        return error_result(str(e))

    paths = [m3d, recipe_json]
    if env.confirm is None:
        return error_result("Окно подтверждения недоступно: запись отключена")

    name = _display_name(recipe, stem)
    created: list[Path] = []
    try:
        _check_targets(paths, replace)
        created = _ensure_dir(folder)
        kompas = env.kompas()
        preview = _preview(env, kompas, recipe, stem)   # expect проверяется здесь: до окна подтверждения
    except (RecipeError, _ToolError) as e:
        _cleanup_dirs(created)
        return error_result(f"Рецепт не принят: {e}" if isinstance(e, RecipeError) else str(e))
    except BaseException:                          # нет КОМПАСа, ошибка COM: папки убираем, ошибку отдаём выше
        _cleanup_dirs(created)
        raise

    proposal = {
        "schema": 1,
        "title": f"Создать деталь «{name}»",
        "tool": "recipe_create",
        "changes": [{"kind": "replace" if p.exists() else "create", "path": str(p)} for p in paths],
        "image_png_base64": base64.b64encode(preview.image).decode("ascii"),
        "note": recipe.get("description") or name,
        "open": open_after,
    }
    try:
        allowed, open_override = _confirm_answer(env.confirm(proposal))
    except Exception as e:  # noqa: BLE001 - сломанное окно это отказ, записывать нельзя
        _cleanup_dirs(created)
        result = error_result(f"Окно подтверждения не ответило: {e}. Ничего не записано")
        result.log.update(decision="refused", files=[])
        return result
    if open_override is not None:
        open_after = open_override

    if not allowed:
        _cleanup_dirs(created)
        shown = ", ".join(str(p) for p in paths)
        result = text_result(f"Пользователь отклонил создание файлов: {shown}. Ничего не записано.")
        result.log.update(decision="refused", files=[])
        return result

    result = None
    session = None
    snapshot_note = _snapshot_note(m3d) if replace else ""
    try:
        result = build(recipe, kompas)            # предпросмотр закрыл свой документ: строим заново
        session = env.backups().begin("mcp", f"Создать деталь {stem}")
        session_id = session.info.id
        # Пока строилась деталь и ждали человека, файл или папка могли подмениться.
        _check_targets(paths, replace)
        result.part.save_as(session, m3d)
        session.write_text(recipe_json, canonical)
        session.commit()
    except RecipeError as e:
        _abort(result, session, created)
        return error_result(f"Рецепт не принят: {e}")
    except _ToolError as e:
        _abort(result, session, created)
        return error_result(str(e))
    except BaseException:
        _abort(result, session, created)
        raise
    finally:
        _close(result)

    opened, open_note = _open_in_kompas(kompas, m3d, open_after)
    text = "\n".join([
        f"Создана деталь «{name}»" + (" (замена существующих файлов)" if replace else "") + ":",
        f"  деталь: {m3d}",
        f"  рецепт: {recipe_json}",
        *_measure_text(preview),
        *([open_note] if open_note else []),
        *([snapshot_note] if snapshot_note else []),
        f"Откат: хаб MKGA → «История изменений» или команда `mkga undo {session_id}`.",
    ])
    data = {
        "files": [str(m3d), str(recipe_json)],
        "path": str(m3d),
        "session": session_id,
        "opened": opened,
        "volume_mm3": preview.volume_mm3,
        "bbox_mm": list(preview.bbox_mm) if preview.bbox_mm is not None else None,
        "summary": preview.summary,
    }
    result = image_result(text, preview.image, data=data)
    result.log.update(decision="allowed",
               files=[str(m3d), str(recipe_json)], session=session_id)
    return result


def _open_in_kompas(kompas, path: Path, wanted: bool) -> tuple[bool, str]:
    """Открыть созданную деталь в КОМПАС видимым документом (новая вкладка).

    Файл уже записан и сессия зафиксирована, поэтому ошибка открытия не отменяет создание: она только
    сообщается. Уже открытый файл КОМПАС второй раз не открывает (API7 `Open` вернёт тот же документ).
    """
    if not wanted:
        return False, ""
    try:
        kompas.open_document(path, visible=True)
    except Exception as e:  # noqa: BLE001 - деталь создана, неудачное открытие только сообщаем
        return False, f"Открыть в КОМПАС не удалось ({e}); файл создан, откройте его вручную."
    return True, "Деталь открыта в КОМПАС."


def _abort(result: BuildResult | None, session, created: list[Path]) -> None:
    """Отменить неудачную запись: сначала закрыть документ, потом откатить сессию, потом убрать папки."""
    _close(result)
    if session is not None:
        try:
            session.rollback()
        except (SafeIOError, OSError):
            pass
    _cleanup_dirs(created)


# --- деталь из каталога -----------------------------------------------------------------------------

@dataclass
class _StandardPreview:
    """Что показать модели: сводка детали, собранной во временной папке, картинка и измерения."""

    summary: dict
    image: bytes
    bbox_mm: tuple[float, ...] | None
    seconds: float


def _size_text(label: str) -> str:
    """«M2.5» -> «M2,5» (как в каталоге мода)."""
    return label.replace(".", ",")


def _values(values, limit: int = 30) -> str:
    """Первые `limit` значений через запятую (остальные «и ещё N»): для текста ошибки."""
    items = [str(value) for value in values]
    rest = len(items) - limit
    return ", ".join(items[:limit]) + (f" и ещё {rest}" if rest > 0 else "")


def _lengths_text(std, size: str) -> str:
    """Допустимые длины типоразмера: пределы свободной длины или ряд стандарта (значения не выдумываем)."""
    rng = std.length_range(size)
    if rng is not None:
        return f"допустимо от {_num(rng[0])} до {_num(rng[1])} мм"
    lengths = std.lengths_for(size)
    return "допустимые длины, мм: " + _values(_num(v) for v in lengths) if lengths else "допустимых длин нет"


def _part_request(builder, std, arguments: dict, folder: Path, overwrite: bool):
    """Проверить аргументы инструмента по таблице стандарта и собрать запрос мода (без КОМПАСа)."""
    raw_size = str(arguments["size"]).strip()
    size = std.accepts_size(raw_size)
    if size is None or std.is_custom_size(size):
        raise _ToolError(f"типоразмера «{raw_size}» нет в {std.number}: допустимые типоразмеры: "
                         f"{_values(_size_text(label) for label in std.size_labels)}")
    length = arguments.get("length")
    if std.has_length:
        if length is None:
            raise _ToolError(f"для {std.number} {_size_text(size)} нужна длина: {_lengths_text(std, size)}")
        length = float(length)
        if not std.length_ok(size, length):
            raise _ToolError(f"длина {_num(length)} мм недопустима для {_size_text(size)} по {std.number}: "
                             f"{_lengths_text(std, size)}")
    else:
        length = None
    strength = arguments.get("strength") or None
    if strength and strength not in std.classes:
        allowed = ("допустимо: " + _values(std.classes)) if std.classes else "у этого стандарта классов прочности нет"
        raise _ToolError(f"класс прочности «{strength}» не предусмотрен для {std.number}: {allowed}")
    variant = arguments.get("variant") or None
    if std.variants:
        if variant is None:
            variant = std.variant_names[0]
        elif variant not in std.variant_names:
            raise _ToolError(f"{std.variant_label.lower()}: допустимо: {_values(std.variant_names)}")
    elif variant:
        raise _ToolError(f"у {std.number} нет вариантов исполнения")
    return builder.Request(std, size, length, folder, strength, variant,
                           open_after=False, overwrite=overwrite)


def _mod_context(env: ToolEnv, components, backups) -> ModContext:
    """Контекст мода «components» для сборщика: запись идёт только через сессию переданного хранилища."""
    return ModContext(mod_dir=Path(components.mod_dir),
                      data_dir=default_mods_dir().parent / "data" / "components",
                      connect=env.kompas, backups=backups, mod_id="mcp")


def _preview_standard(env: ToolEnv, components, kompas, req) -> _StandardPreview:
    """Собрать деталь во временной папке, снять сводку и картинку, убрать временную папку."""
    work = _temp_dir(env)
    try:
        store = BackupStore(work / "backups")     # служебное хранилище внутри временной папки
        started = time.monotonic()
        built = components.builder_module.create_part(_mod_context(env, components, store),
                                                      replace(req, folder=work, overwrite=True))
        seconds = time.monotonic() - started
        summary = inspect3d.summarize(kompas, built.path)
        with store.begin("mcp", f"Картинка «{built.path.stem}»") as session:
            image_path = inspect3d.render_image(kompas, built.path, work / f"{built.path.stem}.png",
                                                fmt="png", session=session)
        image = Path(image_path).read_bytes()
    finally:
        # Откат не нужен: всё лежит в нашей временной папке, а откат на Windows отправил бы
        # временную деталь в корзину пользователя. Папка удаляется целиком.
        shutil.rmtree(work, ignore_errors=True)
    bbox = summary.get("bbox_mm")
    return _StandardPreview(summary, image, tuple(float(v) for v in bbox) if bbox else None, seconds)


def part_create_from_standard(env: ToolEnv, arguments: dict) -> ToolResult:
    """`part_create_from_standard(...)`: деталь из каталога мода после подтверждения человеком."""
    try:
        components = load_components()
    except ComponentsUnavailable as e:
        return error_result(str(e))
    catalog = components.catalog
    standard_id = str(arguments["standard_id"]).strip()
    std = catalog.standards.get(standard_id) or catalog.standards.get(standard_id.casefold())
    if std is None:
        return error_result(_unknown_standard(standard_id, catalog))
    builder = components.builder_module
    overwrite = bool(arguments.get("replace", False))
    open_after = bool(arguments.get("open", True))
    try:
        folder = _target_dir(env, arguments.get("folder"))
        _check_dir(folder)
        req = _part_request(builder, std, arguments, folder, overwrite)
    except _ToolError as e:
        return error_result(str(e))
    if env.confirm is None:
        return error_result("Окно подтверждения недоступно: запись отключена")

    created: list[Path] = []
    try:
        created = _ensure_dir(folder)
        p = builder.plan(req)
        _check_targets([p.path], overwrite)
        kompas = env.kompas()
        preview = _preview_standard(env, components, kompas, req)
    except builder.BuildError as e:
        _cleanup_dirs(created)
        return error_result(str(e))
    except _ToolError as e:
        _cleanup_dirs(created)
        return error_result(str(e))
    except BaseException:                          # нет КОМПАСа, ошибка COM: папки убираем, ошибку отдаём выше
        _cleanup_dirs(created)
        raise

    proposal = {
        "schema": 1,
        "title": f"Создать деталь «{p.file_stem}»",
        "tool": "part_create_from_standard",
        "changes": [{"kind": "replace" if p.exists else "create", "path": str(p.path)}],
        "image_png_base64": base64.b64encode(preview.image).decode("ascii"),
        "note": p.title,
        "open": open_after,
    }
    try:
        allowed, open_override = _confirm_answer(env.confirm(proposal))
    except Exception as e:  # noqa: BLE001 - сломанное окно это отказ, записывать нельзя
        _cleanup_dirs(created)
        result = error_result(f"Окно подтверждения не ответило: {e}. Ничего не записано")
        result.log.update(decision="refused", files=[])
        return result
    if open_override is not None:
        open_after = open_override

    if not allowed:
        _cleanup_dirs(created)
        result = text_result(f"Пользователь отклонил создание файла: {p.path}. Ничего не записано.")
        result.log.update(decision="refused", files=[])
        return result

    snapshot_note = _snapshot_note(p.path) if overwrite else ""
    store = env.backups()
    before = {info.id for info in store.sessions()}
    try:
        built = builder.create_part(_mod_context(env, components, store),
                                    replace(req, overwrite=overwrite))
    except builder.BuildError as e:
        _cleanup_dirs(created)
        return error_result(str(e))
    except BaseException:
        _cleanup_dirs(created)
        raise
    sessions = [info for info in store.sessions() if info.id not in before]
    session_id = sessions[0].id if sessions else ""
    opened, open_note = _open_in_kompas(kompas, built.path, open_after)

    mass = preview.summary.get("mass_g")
    details = [f"стандарт: {std.number}", f"типоразмер: {_size_text(req.size)}"]
    if req.length is not None:
        details.append(f"длина: {_num(req.length)} мм")
    if req.strength:
        details.append(f"класс прочности: {req.strength}")
    if std.variants:
        details.append(f"{std.variant_label.lower()}: {req.variant}")
    lines = [
        f"Создана деталь «{built.title}»" + (" (замена существующего файла)" if overwrite else "") + ":",
        f"  файл: {built.path}",
        "  " + ", ".join(details),
        f"Объём: {_num(built.volume_mm3)} мм³ (расчёт {_num(built.expected_mm3)} мм³)",
    ]
    if mass is not None:
        lines.append(f"Масса по сводке: {_num(mass)} г")
    if preview.bbox_mm is not None:
        lines.append(f"Габарит (x1, y1, z1, x2, y2, z2): {_bbox(preview.bbox_mm)} мм")
    cut_from = getattr(p, "cut_from", "") or ""
    if cut_from:
        lines.append(f"Заготовка: {cut_from}, обрезать до {_num(req.length)} мм")
    lines.append(f"Построение: {preview.seconds:.1f} с")
    if open_note:
        lines.append(open_note)
    if snapshot_note:
        lines.append(snapshot_note)
    lines.append(f"Откат: хаб MKGA → «История изменений» или команда `mkga undo {session_id}`.")
    data = {
        "files": [str(built.path)],
        "path": str(built.path),
        "session": session_id,
        "opened": opened,
        "standard": std.id,
        "volume_mm3": built.volume_mm3,
        "expected_mm3": built.expected_mm3,
        "mass_g": mass,
        "bbox_mm": list(preview.bbox_mm) if preview.bbox_mm is not None else None,
        "summary": preview.summary,
        "cut_from": cut_from or None,
        "cut_from_length": getattr(p, "cut_from_length", None),
        "note": getattr(p, "note", ""),
    }
    result = image_result("\n".join(lines), preview.image, data=data)
    result.log.update(decision="allowed",
               files=[str(built.path)], session=session_id)
    return result


# --- схемы и реестр ---------------------------------------------------------------------------------

_RECIPE_SCHEMA = {
    "type": ["object", "string"],
    "description": "Рецепт детали (docs/recipe.schema.json, schema: 1): объект JSON или строка с ним. "
                   "Длины в мм, углы в градусах, не больше 200 операций.",
}

TOOLS: list[Tool] = [
    Tool(
        name="recipe_preview",
        description="Построить деталь по рецепту в скрытом документе КОМПАСа и вернуть объём, габарит, "
                    "сводку и картинку. На диск ничего не пишется, документ закрывается.",
        input_schema={
            "type": "object",
            "properties": {"recipe": _RECIPE_SCHEMA},
            "required": ["recipe"],
            "additionalProperties": False,
        },
        handler=recipe_preview,
        writes=False,
    ),
    Tool(
        name="part_create_from_standard",
        description="Создать деталь из каталога мода «Каталог комплектующих» по standard_id, типоразмеру и длине: "
                    "построить, показать человеку окно подтверждения и после «Разрешить» сохранить .m3d одной "
                    "сессией отката. Перед вызовом найдите стандарт через catalog_search и уточните допустимые "
                    "типоразмеры, длины, классы прочности и варианты через catalog_describe: значения не из "
                    "таблицы стандарта не принимаются. По умолчанию файл создаётся в папке MKGA-AI; существующий "
                    "файл заменяется только с replace=true.",
        input_schema={
            "type": "object",
            "properties": {
                "standard_id": {
                    "type": "string",
                    "maxLength": 40,
                    "description": "id стандарта из catalog_search, например din-912",
                },
                "size": {
                    "type": "string",
                    "maxLength": 40,
                    "description": "типоразмер из таблицы стандарта (catalog_describe), например M8",
                },
                "length": {
                    "type": "number",
                    "minimum": 0.001,
                    "maximum": 10000,
                    "description": "длина в мм из ряда стандарта; для деталей без длины не задаётся",
                },
                "strength": {
                    "type": "string",
                    "maxLength": 20,
                    "description": "класс прочности из списка стандарта, например 8.8 (если он есть)",
                },
                "variant": {
                    "type": "string",
                    "maxLength": 100,
                    "description": "вариант исполнения из списка стандарта (если он есть)",
                },
                "folder": {
                    "type": "string",
                    "maxLength": 500,
                    "description": "Абсолютный путь папки результата (по умолчанию папка MKGA-AI). "
                                   "Сетевые пути и '..' не принимаются.",
                },
                "replace": {
                    "type": "boolean",
                    "description": "Заменить уже существующий файл (прежний останется в журнале откатов). "
                                   "По умолчанию false: файл не заменяется.",
                },
                "open": {
                    "type": "boolean",
                    "description": "Открыть созданную деталь в КОМПАС новой вкладкой (по умолчанию true). "
                                   "false: только записать файл.",
                },
            },
            "required": ["standard_id", "size"],
            "additionalProperties": False,
        },
        handler=part_create_from_standard,
        writes=True,
    ),
    Tool(
        name="recipe_create",
        description="Создать деталь по рецепту: построить, показать человеку окно подтверждения и после "
                    "«Разрешить» записать .m3d и .mkga.json одной сессией отката и открыть деталь в КОМПАС. "
                    "По умолчанию файлы создаются в папке MKGA-AI; существующие заменяются только с replace=true.",
        input_schema={
            "type": "object",
            "properties": {
                "recipe": _RECIPE_SCHEMA,
                "folder": {
                    "type": "string",
                    "maxLength": 500,
                    "description": "Абсолютный путь папки результата (по умолчанию папка MKGA-AI). "
                                   "Сетевые пути и '..' не принимаются.",
                },
                "file_name": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Имя файлов без папки (по умолчанию из поля name рецепта). "
                                   "Недопустимые символы заменяются.",
                },
                "replace": {
                    "type": "boolean",
                    "description": "Заменить уже существующие файлы (прежние останутся в журнале откатов). "
                                   "По умолчанию false: файлы не заменяются.",
                },
                "open": {
                    "type": "boolean",
                    "description": "Открыть созданную деталь в КОМПАС новой вкладкой (по умолчанию true). "
                                   "false: только записать файл.",
                },
            },
            "required": ["recipe"],
            "additionalProperties": False,
        },
        handler=recipe_create,
        writes=True,
    ),
]
