"""Командная строка: python -m mkga <команда>."""

from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

from . import __version__, inspect_cli, recipe_cli
from .console import ensure_utf8_output
from .core.kompas import KompasError
from .core.safe_io import BackupStore, SafeIOError
from .guard import check_path, violations
from .config import registry_source
from .installer import (
    InstallError, default_mods_dir, install_from_registry, install_zip,
    list_installed, uninstall,
)
from .manifest import ManifestError, load_manifest
from .registry import RegistryError, load_registry, search
from .runner import run_mod, run_mod_dir


def _add_run_options(s: argparse.ArgumentParser) -> None:
    s.add_argument("--fake-kompas", action="store_true",
                   help="не подключаться к КОМПАСу, а использовать фейковый (для разработки и проверки)")
    s.add_argument("--yes", action="store_true",
                   help="подтверждать предупреждения о версии КОМПАСа без вопроса")


def _cli_confirm(yes: bool):
    """Вопрос пользователю в консоли. Без терминала и без --yes ответ «нет»."""
    def confirm(message: str) -> bool:
        print(f"Предупреждение: {message}", file=sys.stderr)
        if yes:
            return True
        if not sys.stdin or not sys.stdin.isatty():
            return False
        return input("Продолжить? [y/N] ").strip().lower() in ("y", "yes", "д", "да")
    return confirm


def _connector(args):
    """None: обычное подключение к КОМПАСу; иначе фейковый КОМПАС с документом-заглушкой."""
    if not args.fake_kompas:
        return None
    from .core.fake import FakeDocument, make_fake_kompas
    return lambda: make_fake_kompas(documents=[FakeDocument("Фейковый документ.m3d")])


def _run_guarded(call) -> int:
    """Запуск мода: ошибка мода не должна ронять хаб и не показывается как «падение»."""
    try:
        call()
    except (KompasError, SafeIOError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    except (ManifestError, InstallError):
        raise
    except Exception as e:  # мод упал: показываем причину и сохраняем работоспособность хаба
        traceback.print_exc()
        print(f"Мод завершился с ошибкой: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    return 0


def _install(args, mods_dir) -> int:
    """Установить мод: из реестра, а если реестр недоступен или мода в нём нет, из поставки (папка bundled рядом с exe)."""
    import urllib.error

    from .bundled import BUNDLED_REPO, bundled_by_id, load_bundled, merge_entries
    try:
        catalog = load_registry(registry_source(args.registry))
    except (RegistryError, OSError, urllib.error.URLError) as e:
        print(f"Реестр недоступен ({e}), ищу в поставке.", file=sys.stderr)
        catalog = []
    bundled, problems = load_bundled()
    for problem in problems:
        print(f"Поставка: {problem}", file=sys.stderr)
    entries = {e.id: e for e in merge_entries(catalog, bundled)}
    entry = entries.get(args.id)
    if entry is None:
        print(f"Мод {args.id!r} не найден ни в реестре, ни в поставке.", file=sys.stderr)
        return 1
    if entry.repo == BUNDLED_REPO:
        b = bundled_by_id(bundled)[entry.id]
        m = install_zip(b.path, mods_dir, expected_id=entry.id, expected_sha256=entry.sha256)
    else:
        m = install_from_registry(entry, mods_dir)
    print(f"Установлено: {m.name} {m.version}")
    return 0


def _kompas_menu(args, mods_dir) -> int:
    from . import kompas_menu as km
    versions = args.kompas_version
    try:
        if args.action == "status":
            st = km.status()
            if not st:
                print("Файл конфигурации КОМПАС не найден.")
            for ver, n in st.items():
                print(f"КОМПАС {ver}: пунктов MKGA в меню: {n}")
            for ver in km.versions_without_config():
                print(f"КОМПАС {ver}: файла настроек ещё нет: запустите КОМПАС и закройте его один раз, затем повторите")
            return 0
        entries: list = []
        if args.action == "add":
            exe = km.find_exe(args.exe)
            if exe is None:
                print("Ошибка: укажите --exe путь к MKGA.exe (собрать: python tools/build_exe.py)", file=sys.stderr)
                return 1
            entries = km.installed_entries(exe, mods_dir, bool(args.mods_dir))
        reports = km.apply(entries, versions=versions, dry_run=args.dry_run)
    except (km.MenuError, SafeIOError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    for r in reports:
        verb = ("было бы изменено" if args.dry_run else "изменено") if r.changed else "без изменений"
        print(f"КОМПАС {r.version}: {verb}, пунктов MKGA было {r.before}, стало {r.after} ({r.path})")
        if r.session_id:
            print(f"  откат: python -m mkga undo {r.session_id}")
    if args.action == "add" and not args.dry_run:
        print("Откройте КОМПАС: пункт «MKGA» появится в меню «Приложения → Утилиты».")
    return 0


def _uninstall(args) -> int:
    from . import uninstall as un
    plan = un.make_plan()
    print("Будет сделано:")
    print(un.describe(plan, with_data=args.with_data))
    if not args.yes:
        try:
            answer = input("Продолжить? [да/нет]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("да", "д", "yes", "y"):
            print("Ничего не изменено.")
            return 1
    cleanup = un.remove_integrations()
    for line in cleanup.done:
        print(line)
    for line in cleanup.errors:
        print(f"Ошибка: {line}", file=sys.stderr)
    if not cleanup.ok:
        print("Удаление остановлено: программа не удалена.", file=sys.stderr)
        return 1
    if args.with_data:
        for line in un.remove_secrets():
            print(line)
    if plan.app_dir is None and not args.with_data:
        print("Запуск из исходников: папку с кодом удалите сами.")
        return 0
    try:
        log = un.schedule_removal(plan.app_dir, plan.data_dirs if args.with_data else [])
    except un.UninstallError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    print(f"Папки MKGA уйдут в корзину после закрытия программ MKGA (журнал: {log}).")
    return 0


def _pack(args) -> int:
    import json

    from .release import ReleaseError, add_to_registry, build_release, registry_entry
    if args.add_to_registry and not args.repo:
        print("Ошибка: для --add-to-registry нужен --repo owner/name", file=sys.stderr)
        return 1
    try:
        info = build_release(args.path, args.out, args.tag)
        entry = registry_entry(info, args.repo) if args.repo else None
        action = add_to_registry(args.add_to_registry, entry) if args.add_to_registry else None
    except ReleaseError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    print(f"Собрано: {info.path}  ({info.size} байт, файлов {info.files})")
    print(f"sha256: {info.sha256}")
    print(f"Загрузите этот файл в релиз с тегом {info.tag!r} под именем {info.path.name!r}.")
    if entry:
        print("Запись для registry/registry.json:")
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        if action:
            print(f"Реестр {args.add_to_registry}: {action}.")
    return 0


def _verify_registry(args) -> int:
    from .verify import verify_registry
    reports = verify_registry(registry_source(args.registry), only=set(args.only) if args.only else None)
    bad = 0
    for r in reports:
        status = "OK" if r.ok else "ОШИБКА"
        print(f"{status:7} {r.entry.id} {r.entry.tag}")
        for line in r.problems:
            print(f"        - {line}")
        for line in r.warnings:
            print(f"        ! {line}")
        bad += 0 if r.ok else 1
    print(f"Записей проверено: {len(reports)}, с ошибками: {bad}")
    return 1 if bad else 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mkga", description="MAKE KOMPAS GREAT AGAIN: хаб модов для КОМПАС-3D (неофициальный)")
    p.add_argument("--version", action="version", version=f"mkga {__version__}")
    p.add_argument("--registry", help="файл или https-ссылка на registry.json")
    p.add_argument("--mods-dir", type=Path, help="папка установленных модов")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="найти мод в реестре")
    s.add_argument("query", nargs="*")
    sub.add_parser("list", help="показать установленные моды")
    s = sub.add_parser("install", help="установить мод из реестра")
    s.add_argument("id")
    s = sub.add_parser("install-zip", help="установить мод из локального zip (для разработки)")
    s.add_argument("zip", type=Path)
    s = sub.add_parser("uninstall", help="удалить мод")
    s.add_argument("id")
    s = sub.add_parser("run", help="запустить установленный мод")
    s.add_argument("id")
    _add_run_options(s)
    s = sub.add_parser("open", help="открыть мод вкладкой в хабе (или отдельным окном)")
    s.add_argument("id")
    _add_run_options(s)
    s = sub.add_parser("run-dev", help="запустить мод прямо из папки, без установки (для разработки)")
    s.add_argument("path", type=Path)
    _add_run_options(s)
    s = sub.add_parser("validate", help="проверить манифест мода в папке")
    s.add_argument("path", type=Path)
    s = sub.add_parser("pack", help="собрать релиз мода: воспроизводимый zip, хеш и запись для реестра")
    s.add_argument("path", type=Path, help="папка мода (с mkga-mod.json)")
    s.add_argument("--out", type=Path, default=Path("dist"), help="куда положить архив (по умолчанию dist)")
    s.add_argument("--tag", help="тег релиза (по умолчанию v<версия из манифеста>)")
    s.add_argument("--repo", help="репозиторий релиза owner/name: тогда печатается запись для реестра")
    s.add_argument("--add-to-registry", type=Path, metavar="registry.json",
                   help="добавить или обновить запись в этом файле реестра (нужен --repo)")
    s = sub.add_parser("verify-registry", help="скачать релизы из реестра и проверить хеш, манифест и страж правил")
    s.add_argument("--only", nargs="*", default=None, metavar="ID", help="проверить только эти id")
    s = sub.add_parser("check", help="проверить код мода: нет ли записи файлов в обход ctx.session")
    s.add_argument("path", type=Path)
    sub.add_parser("history", help="журнал изменений файлов, сделанных модами (для отката)")
    s = sub.add_parser("undo", help="откатить сессию изменений из журнала")
    s.add_argument("session_id")
    s.add_argument("--force", action="store_true",
                   help="откатить, даже если файлы изменены после сессии (затрёт эти правки!)")
    s = sub.add_parser("ui-demo", help="демо окна мода (пишет только во временную папку)")
    s.add_argument("--fake-kompas", action="store_true", help="не подключаться к настоящему КОМПАСу")
    s.add_argument("--dark", action="store_true", help="тёмная тема")
    s = sub.add_parser("kompas-menu", help="пункт MKGA в меню КОМПАС: status | add | remove")
    s.add_argument("action", choices=["status", "add", "remove"])
    s.add_argument("--exe", help="путь к MKGA.exe (для собранной версии берётся сам, из исходников нужен)")
    s.add_argument("--kompas-version", action="append", help="только эта версия КОМПАС (например 24); можно повторять")
    s.add_argument("--dry-run", action="store_true", help="показать, что изменится, ничего не записывая")
    s = sub.add_parser("remove-mkga", help="удалить сам MKGA: пункт в меню КОМПАС, записи в ИИ-клиентах, затем папку программы")
    s.add_argument("--with-data", action="store_true",
                   help="также моды, настройки, историю отката (в корзину) и ключи в Диспетчере учётных данных")
    s.add_argument("--yes", action="store_true", help="не спрашивать подтверждения")
    recipe_cli.register(sub)
    inspect_cli.register(sub)
    from .mcp import client_config as mcp_client_config, confirm as mcp_confirm, server as mcp_server
    mcp_server.register(sub)
    mcp_confirm.register(sub)
    mcp_client_config.register(sub)
    from .vcs import cli as vcs_cli
    vcs_cli.register(sub)
    s = sub.add_parser("gui", help="окно хаба")
    s.add_argument("--tabs", action="store_true",
                   help="хаб с вкладками модов (теперь по умолчанию; оставлен для совместимости)")
    s.add_argument("--classic", action="store_true",
                   help="прежний хаб с боковым меню (MKGA_HUB_CLASSIC=1)")
    return p


def normalize_executable() -> None:
    """Убрать `..` из `sys.executable` собранной версии.

    Прежние (до 0.3.5) пункты модов в меню КОМПАС вели на `...\\MKGA\\..\\MKGA\\MKGA.exe`. Windows
    запускает тот же файл, но `sys.executable` остаётся с `..`, и раньше этот путь уходил дальше: в настройки ИИ-клиентов,
    помощник git, запуск модов из хаба.
    """
    if getattr(sys, "frozen", False) and sys.executable:
        sys.executable = os.path.normpath(os.path.abspath(sys.executable))


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_output()  # перенаправленный вывод (CI, запуск из хаба) на Windows иначе падает на русском
    normalize_executable()  # пункт меню КОМПАС запускает `MKGA\\..\\MKGA\\MKGA.exe`: дальше этот путь не тащим
    args = build_parser().parse_args(argv)
    mods_dir = args.mods_dir or default_mods_dir()
    try:
        if hasattr(args, "func"):
            return args.func(args)
        if args.cmd == "search":
            entries = search(load_registry(registry_source(args.registry)), " ".join(args.query))
            if not entries:
                print("Ничего не найдено.")
            for e in entries:
                print(f"{e.id:24} {e.tag:10} {e.name} — {e.description}")
        elif args.cmd == "list":
            installed = list_installed(mods_dir)
            if not installed:
                print("Установленных модов нет.")
            for m in installed:
                print(f"{m.id:24} {m.version:10} {m.name}")
        elif args.cmd == "install":
            return _install(args, mods_dir)
        elif args.cmd == "install-zip":
            m = install_zip(args.zip, mods_dir)
            print(f"Установлено: {m.name} {m.version}")
        elif args.cmd == "uninstall":
            print("Удалено." if uninstall(args.id, mods_dir) else "Такого мода нет.")
        elif args.cmd == "run":
            return _run_guarded(lambda: run_mod(
                mods_dir, args.id, connect=_connector(args), confirm=_cli_confirm(args.yes)))
        elif args.cmd == "open":
            from .single_instance import send_command
            if send_command({"cmd": "open_mod", "mod": args.id}):
                return 0
            try:
                from .ui.browser import run_browser
            except ImportError:
                run_browser = None
            if run_browser is None:
                return _run_guarded(lambda: run_mod(
                    mods_dir, args.id, connect=_connector(args), confirm=_cli_confirm(args.yes)))
            run_browser(registry_source(args.registry), mods_dir,
                        initial={"cmd": "open_mod", "mod": args.id})
        elif args.cmd == "run-dev":
            return _run_guarded(lambda: run_mod_dir(
                args.path, connect=_connector(args), confirm=_cli_confirm(args.yes)))
        elif args.cmd == "validate":
            m = load_manifest(args.path, check_files=True)
            print(f"OK: {m.id} {m.version} ({m.kind})")
        elif args.cmd == "pack":
            return _pack(args)
        elif args.cmd == "verify-registry":
            return _verify_registry(args)
        elif args.cmd == "kompas-menu":
            return _kompas_menu(args, mods_dir)
        elif args.cmd == "remove-mkga":
            return _uninstall(args)
        elif args.cmd == "check":
            findings = check_path(args.path)
            for f in findings:
                print(f)
            bad = violations(findings)
            print(f"Нарушений: {len(bad)}, разрешено с пометкой: {len(findings) - len(bad)}")
            return 1 if bad else 0
        elif args.cmd == "history":
            sessions = BackupStore().sessions()
            if not sessions:
                print("Изменений файлов модами не было.")
            for si in sessions:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(si.created))
                print(f"{si.id}  {when}  {si.status:11} {si.mod_id}: {si.title} ({len(si.operations)} файл.)")
        elif args.cmd == "undo":
            report = BackupStore().undo(args.session_id, force=args.force)
            if report.ok:
                print(f"Откат выполнен, восстановлено файлов: {len(report.restored)}")
                for p in report.restored:
                    print(f"  {p}")
            else:
                print("Откат НЕ выполнен: эти файлы изменены после сессии:", file=sys.stderr)
                for p in report.conflicts:
                    print(f"  {p}", file=sys.stderr)
                print("Если уверены, повторите с --force (правки после сессии будут потеряны).", file=sys.stderr)
                return 1
        elif args.cmd == "ui-demo":
            from .ui.demo import run_demo
            run_demo(fake_kompas=args.fake_kompas, dark=args.dark)
        elif args.cmd == "gui":
            if args.tabs:
                os.environ["MKGA_HUB_TABS"] = "1"
            from .gui import launch
            launch(registry_source(args.registry), mods_dir, classic=args.classic)
    except (ManifestError, RegistryError, InstallError, SafeIOError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
