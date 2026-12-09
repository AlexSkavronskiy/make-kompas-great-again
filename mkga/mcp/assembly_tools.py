"""Инструменты ИИ для сборок (задача A16): `assembly_preview` и `assembly_create`.

Нормативно: формат рецепта сборки docs/AI_AND_VERSIONS.md, раздел 4.4; исполнитель `mkga.core.assembly`;
правила записи те же, что у деталей (п. 6.2-6.3, `mkga.mcp.create_tools`):

- `assembly_preview` строит ВСЁ (детали, изделия каталога, сборку) во временной папке MKGA, читает сводку и
  картинку сборки и удаляет папку: в папках пользователя ничего не появляется;
- `assembly_create` делает тот же предпросмотр, показывает человеку окно подтверждения со списком ВСЕХ файлов
  (детали, их рецепты, сборка и её рецепт) и только после «Разрешить» строит заново и пишет всё ОДНОЙ сессией
  отката `env.backups()`. Отказ, ошибка или недоступное окно папку результата не меняют.

Пути компонентов: всё создаётся в папке сборки (`folder`), готовые файлы (`file`, `recipe_file` рецепта) берутся
только из неё по относительному пути. Так сборка с деталями лежит в одной папке проекта и попадает в версии.

На настоящем КОМПАС операции, не проверенные живьём (сейчас только сопряжения), выключены
(`mkga.core.assembly.check_allowed`): инструменты возвращают понятный отказ ДО построения. Изделия каталога строит код мода «Каталог комплектующих»
(`mkga.mcp.components`), запись идёт через ту же сессию сборки (`_SharedSessionContext`).
"""

from __future__ import annotations

import base64
import contextlib
import json
import shutil
import time
from dataclasses import dataclass, replace as dc_replace
from pathlib import Path
from typing import Any, Mapping

from ..core import assembly
from ..core.assembly import AssemblyError, AssemblyNotVerified
from ..core.inspect3d import summarize
from ..core.kompas import KompasError
from ..core.recipe import RecipeError
from ..core.safe_io import BackupStore, SafeIOError
from ..installer import default_mods_dir
from .components import ComponentsUnavailable, load_components
from .create_tools import (_check_dir, _check_targets, _cleanup_dirs, _confirm_answer, _ensure_dir, _num,
                           _open_in_kompas, _part_request, _snapshot_note, _stem, _target_dir, _temp_dir,
                           _ToolError)
from .read_tools import _readable, _unknown_standard
from .tools import Tool, ToolEnv, ToolResult, error_result, image_result, text_result


# --- изделия каталога для исполнителя сборки ------------------------------------------------------------

class _SharedSessionContext:
    """Контекст для `create_part` мода: `ctx.session(...)` отдаёт ОБЩУЮ сессию сборки без своей фиксации."""

    def __init__(self, session, kompas, mod_dir: Path):
        self._session, self._kompas = session, kompas
        self.mod_dir = mod_dir
        self.data_dir = default_mods_dir().parent / "data" / "components"
        self.mod_id = "mcp"

    def kompas(self):
        return self._kompas

    def log(self, text: str) -> None:   # мод может писать в журнал: для инструмента это не нужно
        pass

    @contextlib.contextmanager
    def session(self, title: str, dry_run: bool = False):
        yield self._session              # фиксирует или откатывает владелец сессии (инструмент сборки)


class CatalogStandards:
    """`StandardMaker` для `mkga.core.assembly`: проверка по таблице стандарта и построение кодом мода."""

    def __init__(self):
        self.components = load_components()

    def _request(self, spec: Mapping[str, Any], folder: Path, overwrite: bool = False):
        catalog = self.components.catalog
        standard_id = str(spec["id"]).strip()
        std = catalog.standards.get(standard_id) or catalog.standards.get(standard_id.casefold())
        if std is None:
            raise RecipeError(_unknown_standard(standard_id, catalog))
        arguments = {key: spec[key] for key in ("size", "length", "strength", "variant") if key in spec}
        try:
            return _part_request(self.components.builder_module, std, arguments, folder, overwrite)
        except _ToolError as e:
            raise RecipeError(str(e)) from e

    def path(self, spec: Mapping[str, Any], folder: Path) -> Path:
        builder = self.components.builder_module
        try:
            return builder.plan(self._request(spec, folder)).path
        except builder.BuildError as e:
            raise RecipeError(str(e)) from e

    def create(self, spec: Mapping[str, Any], folder: Path, session, kompas, overwrite: bool) -> Path:
        builder = self.components.builder_module
        ctx = _SharedSessionContext(session, kompas, Path(self.components.mod_dir))
        req = dc_replace(self._request(spec, folder, overwrite), open_after=False, overwrite=overwrite)
        try:
            return builder.create_part(ctx, req).path
        except builder.BuildError as e:
            raise RecipeError(str(e)) from e


def _standards(data: dict) -> CatalogStandards | None:
    """Каталог нужен только рецепту с изделиями `standard`; без них мод «components» не загружается."""
    if not any("standard" in part for part in data["parts"].values()):
        return None
    return CatalogStandards()


# --- разбор аргументов ----------------------------------------------------------------------------------

def _parse(value: Any) -> dict:
    if isinstance(value, str):
        return assembly.parse(value)
    if not isinstance(value, dict):
        raise RecipeError("ожидается объект JSON или строка с рецептом сборки")
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RecipeError(f"рецепт сборки нельзя прочитать как JSON: {exc}") from exc
    return assembly.parse(text)


def _assembly_stem(data: dict, file_name: Any) -> str:
    name = file_name or str(data.get("name") or "").split(";", 1)[0].strip() or "Сборка"
    return _stem(name)


def _summarizer(env: ToolEnv):
    """Сводка детали; открытый у пользователя файл читается по сохранённой копии (как `part_inspect`)."""
    def read(kompas, path: Path) -> dict:
        with _readable(env, kompas, Path(path)) as (source, _note):
            return summarize(kompas, source)
    return read


# --- предпросмотр ----------------------------------------------------------------------------------------

@dataclass
class _Preview:
    result: assembly.AssemblyResult
    summary: dict
    image: bytes | None
    image_note: str
    seconds: float


def _preview(env: ToolEnv, kompas, data: dict, sources: Path, stem: str, standards) -> _Preview:
    """Построить всё во временной папке MKGA, снять сводку и картинку сборки, удалить папку."""
    work = _temp_dir(env)
    store = BackupStore(work / "backups")     # служебное хранилище внутри временной папки
    session = store.begin("mcp", "Предпросмотр сборки (MCP)")
    started = time.monotonic()
    try:
        result = assembly.build(data, kompas, work, session, stem, standards=standards, replace=True,
                                sources=sources, summarize=_summarizer(env))
        seconds = time.monotonic() - started
        summary = assembly.summarize_assembly(kompas, result.path)
        image, note = None, ""
        try:
            from ..core.inspect3d import render_image
            image = Path(render_image(kompas, result.path, work / f"{stem}.png", fmt="png",
                                      session=session)).read_bytes()
        except (KompasError, OSError) as e:      # картинка сборки на КОМПАС не проверена: без неё можно
            note = f"Картинку сборки получить не удалось: {e}"
        session.commit()
    finally:
        # Откат не нужен: всё лежит во временной папке (откат отправил бы временные файлы в корзину).
        shutil.rmtree(work, ignore_errors=True)
    return _Preview(result, summary, image, note, seconds)


def _measure_lines(result: assembly.AssemblyResult) -> list[str]:
    lines = [f"Компонентов: {result.components}, деталей: {len(result.parts)}",
             f"Масса сборки: {_num(result.mass_g)} г (сумма масс деталей {_num(result.expected_mass_g)} г)"]
    if result.bbox_mm is not None:
        lines.append(f"Габарит (x1, y1, z1, x2, y2, z2): [{', '.join(_num(v) for v in result.bbox_mm)}] мм")
    elif result.expected_bbox_mm is not None:
        lines.append(f"Габарит по расчёту: [{', '.join(_num(v) for v in result.expected_bbox_mm)}] мм")
    if result.checks:
        lines.append("Сверено: " + "; ".join(result.checks) + ".")
    lines += [f"Внимание: {w}" for w in result.warnings]
    return lines


def _parts_data(result: assembly.AssemblyResult, full_paths: bool = True) -> list[dict]:
    """Детали сборки для модели; у предпросмотра созданные файлы лежали во временной папке: только имена."""
    out = []
    for info in result.parts.values():
        path = str(info.path) if full_paths or info.source == "file" else info.path.name
        out.append({"key": info.key, "source": info.source, "file": path, "mass_g": info.mass_g,
                    "bbox_mm": list(info.bbox_mm) if info.bbox_mm else None, "title": info.title})
    return out


def _errors(e: BaseException) -> ToolResult:
    if isinstance(e, AssemblyNotVerified):
        return error_result(str(e))
    if isinstance(e, RecipeError):
        return error_result(f"Рецепт сборки не принят: {e}")
    if isinstance(e, (AssemblyError, ComponentsUnavailable, _ToolError)):
        return error_result(f"Сборка не построена: {e}")
    raise e


def _source_folder(env: ToolEnv, arguments: dict) -> Path:
    folder = _target_dir(env, arguments.get("folder"))
    _check_dir(folder)
    return folder


def assembly_preview(env: ToolEnv, arguments: dict) -> ToolResult:
    """`assembly_preview(recipe, folder?)`: сборка во временной папке, сводка и картинка, на диск ничего."""
    try:
        data = _parse(arguments.get("recipe"))
        evaluated = assembly.evaluate(data)
        sources = _source_folder(env, arguments)
        standards = _standards(data)
        kompas = env.kompas()
        assembly.check_allowed(evaluated, kompas)
        preview = _preview(env, kompas, data, sources, _assembly_stem(data, None), standards)
    except (RecipeError, AssemblyError, ComponentsUnavailable, _ToolError) as e:
        return _errors(e)
    result = preview.result
    lines = [f"Предпросмотр сборки «{data.get('name') or 'Сборка'}»: на диск ничего не записано.",
             *_measure_lines(result), f"Построение: {preview.seconds:.1f} с"]
    if preview.image_note:
        lines.append(preview.image_note)
    data_out = {"summary": preview.summary, "parts": _parts_data(result, full_paths=False), "mass_g": result.mass_g,
                "expected_mass_g": result.expected_mass_g,
                "bbox_mm": list(result.bbox_mm) if result.bbox_mm else None,
                "warnings": result.warnings}
    if preview.image is None:
        return text_result("\n".join(lines), data_out)
    lines.append("Картинка: изометрия сборки (image/png) в этом ответе.")
    return image_result("\n".join(lines), preview.image, data=data_out)


def assembly_create(env: ToolEnv, arguments: dict) -> ToolResult:
    """`assembly_create(recipe, folder?, file_name?, replace?, open?)`: все файлы одной сессией после подтверждения."""
    created: list[Path] = []
    try:
        data = _parse(arguments.get("recipe"))
        evaluated = assembly.evaluate(data)
        folder = _source_folder(env, arguments)
        stem = _assembly_stem(data, arguments.get("file_name"))
        overwrite = bool(arguments.get("replace", False))
        open_after = bool(arguments.get("open", True))
        if env.confirm is None:
            return error_result("Окно подтверждения недоступно: запись отключена")
        standards = _standards(data)
        kompas = env.kompas()
        assembly.check_allowed(evaluated, kompas)      # на настоящем КОМПАС непроверенное выключено: до всего
        created = _ensure_dir(folder)
        the_plan = assembly.plan(data, folder, stem, standards)
        files = the_plan.created_files()
        _check_targets(files, overwrite)
        preview = _preview(env, kompas, data, folder, stem, standards)
    except (RecipeError, AssemblyError, ComponentsUnavailable, _ToolError) as e:
        _cleanup_dirs(created)
        return _errors(e)
    except BaseException:
        _cleanup_dirs(created)
        raise

    used = the_plan.used_files()
    note = (data.get("name") or stem) + (
        "\nИспользуются готовые файлы проекта: " + ", ".join(p.name for p in used) if used else "")
    proposal = {
        "schema": 1,
        "title": f"Создать сборку «{stem}» ({len(files)} файлов)",
        "tool": "assembly_create",
        "changes": [{"kind": "replace" if p.exists() else "create", "path": str(p)} for p in files],
        "note": note,
    }
    if preview.image is not None:
        proposal["image_png_base64"] = base64.b64encode(preview.image).decode("ascii")
    proposal["open"] = open_after
    try:
        allowed, open_override = _confirm_answer(env.confirm(proposal))
    except Exception as e:  # noqa: BLE001 - сломанное окно это отказ
        _cleanup_dirs(created)
        result = error_result(f"Окно подтверждения не ответило: {e}. Ничего не записано")
        result.log.update(decision="refused", files=[])
        return result
    if open_override is not None:
        open_after = open_override
    if not allowed:
        _cleanup_dirs(created)
        result = text_result(f"Пользователь отклонил создание сборки «{stem}» ({len(files)} файлов). "
                             "Ничего не записано.")
        result.log.update(decision="refused", files=[])
        return result

    snapshot_note = _snapshot_note(the_plan.path) if overwrite else ""
    session = env.backups().begin("mcp", f"Создать сборку {stem}")
    session_id = session.info.id
    try:
        _check_targets(files, overwrite)        # пока ждали человека, файлы могли появиться
        built = assembly.build(data, kompas, folder, session, stem, standards=standards, replace=overwrite,
                               summarize=_summarizer(env))
        session.commit()
    except (RecipeError, AssemblyError, ComponentsUnavailable, _ToolError) as e:
        _rollback(session, created)
        return _errors(e)
    except BaseException:
        _rollback(session, created)
        raise

    opened, open_note = _open_in_kompas(kompas, built.path, open_after)
    open_note = open_note.replace("Деталь открыта", "Сборка открыта")
    lines = [f"Создана сборка «{stem}»" + (" (замена существующих файлов)" if overwrite else "") + ":",
             f"  сборка: {built.path}", f"  рецепт сборки: {built.recipe_path}",
             *[f"  файл детали: {p}" for p in built.files if p not in (built.path, built.recipe_path)],
             *_measure_lines(built)]
    if open_note:
        lines.append(open_note)
    if snapshot_note:
        lines.append(snapshot_note)
    lines.append(f"Откат: хаб MKGA → «История изменений» или команда `mkga undo {session_id}`.")
    data_out = {"files": [str(p) for p in built.files], "path": str(built.path), "session": session_id,
                "opened": opened, "components": built.components, "mass_g": built.mass_g,
                "expected_mass_g": built.expected_mass_g,
                "bbox_mm": list(built.bbox_mm) if built.bbox_mm else None, "parts": _parts_data(built),
                "warnings": built.warnings}
    result = (image_result("\n".join(lines), preview.image, data=data_out) if preview.image is not None
              else text_result("\n".join(lines), data_out))
    result.log.update(decision="allowed", files=[str(p) for p in built.files], session=session_id)
    return result


def _rollback(session, created: list[Path]) -> None:
    try:
        session.rollback()
    except (SafeIOError, OSError):
        pass
    _cleanup_dirs(created)


# --- схемы и реестр -------------------------------------------------------------------------------------

_ASSEMBLY_SCHEMA = {
    "type": ["object", "string"],
    "description": "Рецепт сборки (docs/AI_AND_VERSIONS.md, раздел 4.4: schema 1, type \"assembly\"): parts "
                   "(recipe, recipe_file, standard или file), components (part, position [x,y,z] мм, rotate, fixed), "
                   "mates, expect. Объект JSON или строка с ним.",
}
_FOLDER = {
    "type": "string",
    "maxLength": 500,
    "description": "Абсолютный путь папки проекта: там создаются сборка и её детали, оттуда же берутся готовые "
                   "файлы (file, recipe_file) по относительному пути. По умолчанию папка MKGA-AI. "
                   "Сетевые пути и '..' не принимаются.",
}

TOOLS: list[Tool] = [
    Tool(
        name="assembly_preview",
        description="Построить сборку по рецепту сборки во временной папке: детали рецептов, изделия каталога, "
                    "вставка компонентов с положением и сопряжениями. Возвращает число компонентов, массу "
                    "(сверена с суммой масс деталей), габарит, сводку и картинку. На диск пользователя ничего не "
                    "пишется. Сначала проверьте рецепт сборки через recipe_validate.",
        input_schema={
            "type": "object",
            "properties": {"recipe": _ASSEMBLY_SCHEMA, "folder": _FOLDER},
            "required": ["recipe"],
            "additionalProperties": False,
        },
        handler=assembly_preview,
        writes=False,
    ),
    Tool(
        name="assembly_create",
        description="Создать сборку по рецепту сборки: построить, показать человеку окно подтверждения со списком "
                    "всех файлов (детали, их рецепты, сборка .a3d и её рецепт .mkga.json) и после «Разрешить» "
                    "записать всё одной сессией отката в папку проекта, затем открыть сборку в КОМПАС. "
                    "Существующие файлы заменяются только с replace=true. Перед вызовом сделайте assembly_preview.",
        input_schema={
            "type": "object",
            "properties": {
                "recipe": _ASSEMBLY_SCHEMA,
                "folder": _FOLDER,
                "file_name": {"type": "string", "maxLength": 200,
                              "description": "Имя файла сборки без папки (по умолчанию из name рецепта)."},
                "replace": {"type": "boolean",
                            "description": "Заменить существующие файлы (прежние останутся в журнале откатов). "
                                           "По умолчанию false."},
                "open": {"type": "boolean",
                         "description": "Открыть созданную сборку в КОМПАС (по умолчанию true)."},
            },
            "required": ["recipe"],
            "additionalProperties": False,
        },
        handler=assembly_create,
        writes=True,
    ),
]
