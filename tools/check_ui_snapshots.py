"""Проверка графики окон по снимкам (T05): сравнение с утверждёнными эталонами, КОМПАС не нужен.

Окна открываются на ФИКСИРОВАННЫХ подставных данных и фиксированном логическом размере, снимаются с экрана и сравниваются
с эталонами из `tests/snapshots/`. Ловит то, что глазами видно сразу: обрезанный текст, серые углы у скруглений, пустые
карточки. Структурную проверку обрезания (без эталонов, на любом экране) делает `mkga.ui.bench.find_clipped_widgets`: её
вызывает и этот инструмент, и замер `tools/bench_resize.py`.

    python tools/check_ui_snapshots.py                 # сравнить со всеми эталонами этого масштаба экрана
    python tools/check_ui_snapshots.py --only hub      # только сценарии, в имени которых есть «hub»
    python tools/check_ui_snapshots.py --update        # перезаписать эталоны (после просмотра коммитит человек)

Нужны: Windows с рабочим столом (окно на экране 5-15 секунд, мышь и клавиатуру не трогать, поверх окна не должно быть других)
и Pillow (`pip install pillow`, инструмент разработки, в зависимости проекта не входит). Эталон зависит от масштаба экрана и
шрифтов: имя файла содержит масштаб (`..._s200_light.png`); для масштаба без эталона сценарий пропускается с сообщением, а не
падает. Различия сохраняются в `build/snapshots/` (`*_actual.png`, `*_diff.png`).

Код выхода: 0 всё совпало (или нечего сравнивать), 1 есть отличия или обрезанные виджеты, 2 проверить не удалось.
"""

from __future__ import annotations

import argparse
import gc
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "components"
SNAP_DIR = ROOT / "tests" / "snapshots"
OUT_DIR = ROOT / "build" / "snapshots"

PIXEL_DELTA = 40          # на сколько должен отличаться канал цвета, чтобы пиксель считался другим (сглаживание шрифтов мельче)
MAX_CHANGED_SHARE = 0.003  # доля отличающихся пикселей, при которой снимок ещё считается совпавшим (0,3%)
BLOCK = 40                # «пятно» отличия: блок BLOCK x BLOCK логических px, в котором отличается больше четверти пикселей
BLOCK_SHARE = 0.25


# --- сценарии: каждый возвращает (окно, логический размер) ------------------------------------------------------------
def _components(std_id: str, dark: bool):
    sys.path.insert(0, str(MOD_DIR))
    from mkga.core.fake import FakeDocument, make_fake_kompas
    from mkga.runner import ModContext
    from mkga.ui.theme import DARK, LIGHT
    from mkga_components.catalog import load_catalog
    from mkga_components.ui import ComponentsWindow

    tmp = Path(tempfile.mkdtemp(prefix="mkga-snap-"))
    ctx = ModContext(mod_dir=MOD_DIR, data_dir=tmp / "data", mod_id="components",
                     connect=lambda: make_fake_kompas(documents=[FakeDocument("Фейк.m3d")]))
    ctx.settings.set("folder", "C:\\Parts")           # путь пользователя на снимок попадать не должен
    ctx.settings.set("last_standard", std_id)
    win = ComponentsWindow(ctx, load_catalog(MOD_DIR / "data"), version="0.0.0", palette=DARK if dark else LIGHT,
                           user_dir=tmp / "user", builtin_dir=MOD_DIR / "data", names_file=tmp / "names.json")
    return win, (1300, 800)


def _hub(page: str, dark: bool):
    import mkga.ui.hub as hub
    from mkga.core.safe_io import BackupStore
    from mkga.registry import RegistryEntry

    tmp = Path(tempfile.mkdtemp(prefix="mkga-snap-"))
    entries = [RegistryEntry("fasteners", "Метизы", "Винты и гайки", "o/r", "v0.2.0", "0" * 64, ("каталог",)),
               RegistryEntry("converter", "Конвертер", "Сохранение в v22", "o/r", "v1.0.0", "0" * 64)]
    hub.__version__ = "0.0.0"                          # версия хаба на снимок не попадает (иначе эталон менялся бы с каждым выпуском)
    win = hub.HubWindow(mods_dir=tmp / "mods", registry="snapshot", store=BackupStore(tmp / "backups", trash=lambda p: p.unlink()),
                        theme_name="dark" if dark else "light", loader=lambda _r: entries, bundled=[],
                        state={"entries": entries, "catalog_loaded": True, "page": page})
    return win, (1300, 760)


def _demo(dark: bool):
    from mkga.ui.demo import build_demo
    win = build_demo(fake_kompas=True, base_dir=Path(tempfile.mkdtemp(prefix="mkga-snap-")), dark=dark, auto_check=False)
    return win, (1100, 720)


def _versions(dark: bool):
    """Окно мода «Версии проекта» на проекте из двух фиксаций и правок на диске (нужен git). Даты, автор и id фиксаций постоянны."""
    import json
    import os
    from mkga.core.fake import make_fake_kompas
    from mkga.core.model3d import Part
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    from mkga.ui.theme import DARK, LIGHT
    sys.path.insert(0, str(ROOT / "mods" / "versions"))
    from mkga_versions.ui import VersionsWindow
    from mkga.vcs.repo import Repo
    from mkga.vcs.view import summarize_file

    tmp = Path(tempfile.mkdtemp(prefix="mkga-snap-"))
    (tmp / "gitconfig").write_text("", encoding="utf-8")
    os.environ.update(GIT_AUTHOR_DATE="2026-12-01T10:00:00+03:00", GIT_COMMITTER_DATE="2026-12-01T10:00:00+03:00",
                      GIT_CONFIG_GLOBAL=str(tmp / "gitconfig"), GIT_CONFIG_NOSYSTEM="1")
    kompas = make_fake_kompas()
    store = BackupStore(tmp / "backups", trash=lambda p: p.unlink())
    project = tmp / "Проект"
    repo = Repo(project).init(store=store)

    def part(name, radius, depth):
        with Part.new(kompas) as p:
            with p.sketch("XOY") as sk:
                sk.circle(0, 0, radius)
            p.extrude(sk, depth)
            with store.begin("snapshot", "деталь") as session:
                p.save_as(session, project / name)
        with open(project / name, "ab") as f:          # фейк пишет одинаковые байты: метка версии для git
            f.write(f"#{radius}x{depth}".encode())

    def recipe(depth):
        text = (ROOT / "docs" / "recipes" / "01-bushing.mkga.json").read_text(encoding="utf-8")
        (project / "Втулка.mkga.json").write_text(text.replace('"L": 20', f'"L": {depth}'), encoding="utf-8")

    summarize = lambda path: summarize_file(kompas, path, tmp / "work")
    part("Втулка.m3d", 10, 20), part("Шайба.m3d", 8, 2), recipe(20)
    repo.commit("Первая версия", summarizer=summarize)
    part("Втулка.m3d", 12, 20), recipe(24)
    repo.commit("Втулка: диаметр 24", summarizer=summarize)
    part("Втулка.m3d", 12, 30), part("Ось.m3d", 5, 60), recipe(30)
    (project / "Шайба.m3d").unlink()
    ctx = ModContext(mod_dir=tmp, data_dir=tmp / "data", backups=store, mod_id="versions", connect=lambda: kompas)
    win = VersionsWindow(ctx, project, palette=DARK if dark else LIGHT, folder_label=r"C:\Проекты\Проект")
    win.wait_idle(20)
    iid = next(i for i, item in win.items.items() if item.path == "Втулка.m3d")
    win.tree.selection_set(iid)
    win.root.update()
    win.wait_idle(20)
    return win, (1180, 720)


class _DialogShot:
    """Окно сервера мода «Версии» (Toplevel) как сценарий снимка: снимается само окно, главное закрывается вместе с ним."""

    def __init__(self, win, dialog):
        self.win, self.dialog = win, dialog
        self.root, self.theme, self.scrolling = dialog.top, win.theme, False

    def fit_min_size(self):
        self.dialog.fit()

    def close(self):
        self.win.close()


def _versions_remote(view_name: str, dark: bool):
    """Мод «Версии проекта» с сервером (A11), без сети: «сервер» это голый репозиторий в папке, адрес потом
    заменяется на https://github.com/ivan/proekt.git. Даты, автор и id фиксаций постоянны."""
    import os
    from mkga.core.fake import make_fake_kompas
    from mkga.core.model3d import Part
    from mkga.core.safe_io import BackupStore
    from mkga.runner import ModContext
    from mkga.ui.theme import DARK, LIGHT
    sys.path.insert(0, str(ROOT / "mods" / "versions"))
    from mkga_versions.ui import VersionsWindow
    from mkga.vcs.credentials import Account, MemoryCredentialStore, Secret
    from mkga.vcs.git import run_git
    from mkga.vcs.remote import PullRequest, make_provider
    from mkga.vcs.repo import Repo
    from mkga.vcs.sync import Sync
    from mkga.vcs.view import summarize_file

    tmp = Path(tempfile.mkdtemp(prefix="mkga-snap-"))
    (tmp / "gitconfig").write_text("[user]\n\tname = Иван\n\temail = ivan@example.org\n", encoding="utf-8")
    os.environ.update(GIT_AUTHOR_DATE="2026-12-01T10:00:00+03:00", GIT_COMMITTER_DATE="2026-12-01T10:00:00+03:00",
                      GIT_CONFIG_GLOBAL=str(tmp / "gitconfig"), GIT_CONFIG_NOSYSTEM="1")
    kompas = make_fake_kompas()
    store = BackupStore(tmp / "backups", trash=lambda p: p.unlink())
    server = tmp / "server.git"
    run_git(tmp, "init", "--bare", "-b", "main", str(server))

    def part(folder, name, radius, depth):
        with Part.new(kompas) as p:
            with p.sketch("XOY") as sk:
                sk.circle(0, 0, radius)
            p.extrude(sk, depth)
            with store.begin("snapshot", "деталь") as session:
                p.save_as(session, folder / name)
        with open(folder / name, "ab") as f:            # фейк пишет одинаковые байты: метка версии для git
            f.write(f"#{radius}x{depth}".encode())

    summarize = lambda path: summarize_file(kompas, path, tmp / "work")
    a = Repo(tmp / "Проект").init(store=store)
    part(a.folder, "Втулка.m3d", 10, 20), part(a.folder, "Шайба.m3d", 8, 2)
    a.commit("Первая версия", summarizer=summarize)
    sa = Sync(a)
    sa.set_remote(str(server))
    sa.push()
    b = Sync.clone(str(server), tmp / "Второй компьютер")
    b.init(store=store)
    part(b.folder, "Втулка.m3d", 12, 20)
    b.commit("Втулка: диаметр 24", summarizer=summarize)
    Sync(b).push()
    part(a.folder, "Втулка.m3d", 10, 30)
    a.commit("Втулка: длина 30", summarizer=summarize)
    project = a.folder
    if view_name == "conflicts":
        Sync(a).pull(store)                              # обе стороны изменили втулку: нужен выбор
    else:
        sa.fetch()
        sa.create_branch("dlina-30")
        sa.switch_branch("main", store)
    run_git(project, "remote", "set-url", "origin", "https://github.com/ivan/proekt.git")
    creds = MemoryCredentialStore()
    creds.save(Account(kind="github", host="github.com", login="ivan", web_url="https://github.com"), Secret("x"))
    factory = lambda kind, web, token: make_provider(kind, web, token, client_id="Iv1.example0000")
    ctx = ModContext(mod_dir=tmp, data_dir=tmp / "data", backups=store, mod_id="versions", connect=lambda: kompas)
    win = VersionsWindow(ctx, project, palette=DARK if dark else LIGHT, folder_label=r"C:\Проекты\Проект",
                         auto_kompas=False, credentials=creds if view_name != "login" else MemoryCredentialStore(),
                         provider_factory=factory, open_url=lambda url: None)
    win.wait_idle(20)
    if view_name == "header":
        iid = next(i for i, item in win.items.items() if item.path == "Втулка.m3d") if win.items else None
        if iid:
            win.tree.selection_set(iid)
        win.root.update()
        win.wait_idle(20)
        return win, (1180, 720)
    if view_name == "requests":
        win.show_page("requests")
        win._on_requests([
            PullRequest(12, "Втулка: длина 30", "dlina-30", "main", "ivan", "https://github.com/ivan/proekt/pull/12",
                        checks="success"),
            PullRequest(11, "Новая ось для привода", "os-privoda", "main", "petr",
                        "https://github.com/ivan/proekt/pull/11", checks="pending"),
            PullRequest(9, "Шайба из нержавейки", "shayba-nerzh", "main", "anna",
                        "https://github.com/ivan/proekt/pull/9", checks="", draft=True)], "GitHub, ivan/proekt")
        win.req_tree.selection_set("pr0")
        win.root.update()
        return win, (1180, 720)
    if view_name == "login":
        dialog = win.open_connect()
        dialog.next()
        return _DialogShot(win, dialog), (640, 600)
    if view_name == "repo":
        dialog = win.open_connect()
        dialog.next()                                    # вход уже есть: сразу шаг «Репозиторий»
        return _DialogShot(win, dialog), (640, 560)
    win.open_conflicts()
    for _ in range(5):
        win.root.update()
        win.wait_idle(20)
    dialog = next(d for d in win._dialogs)
    dialog.choose("Втулка.m3d", "both")
    for _ in range(5):
        win.root.update()
        win.wait_idle(20)
    return _DialogShot(win, dialog), (1040, 640)


def longest_legend_standard() -> str:
    """Стандарт с самой длинной расшифровкой чертежа (самое тесное место окна каталога)."""
    sys.path.insert(0, str(MOD_DIR))
    from mkga_components import drawing
    from mkga_components.catalog import load_catalog
    catalog = load_catalog(MOD_DIR / "data")
    shape_len = {shape_id: len(rows) for shape_id, rows in drawing.LEGENDS.items()}
    return max(sorted(catalog.standards), key=lambda i: shape_len.get(catalog.standards[i].shape, 0))


def scenarios() -> dict:
    longest = longest_legend_standard()
    out = {}
    for theme in ("light", "dark"):
        dark = theme == "dark"
        out[f"components-din912_{theme}"] = lambda dark=dark: _components("din-912", dark)
        out[f"components-longest_{theme}"] = lambda dark=dark: _components(longest, dark)
        for page in ("catalog", "installed", "history"):
            out[f"hub-{page}_{theme}"] = lambda page=page, dark=dark: _hub(page, dark)
        out[f"demo_{theme}"] = lambda dark=dark: _demo(dark)
        out[f"versions_{theme}"] = lambda dark=dark: _versions(dark)
        for view_name in ("header", "requests", "login", "repo", "conflicts"):
            out[f"versions-remote-{view_name}_{theme}"] = lambda v=view_name, dark=dark: _versions_remote(v, dark)
    return out


# --- снимок и сравнение ----------------------------------------------------------------------------------------------
def take_snapshot(build):
    """Открыть окно сценария на фиксированном размере и снять его.

    Возвращает (картинка, масштаб %, обрезанные виджеты). Если окно этого размера на экране не умещается, картинки нет:
    (None, масштаб %, [причина]).
    """
    from PIL import Image
    from mkga.ui import bench
    from mkga.ui.theme import screen_size

    win, (lw, lh) = build()
    try:
        root, t = win.root, win.theme
        win.fit_min_size()
        screen_w, screen_h = screen_size(root)
        w, h = t.px(lw), t.px(lh)
        min_w, min_h = root.minsize()
        if w > int(screen_w * 0.95) or h > int(screen_h * 0.92) or w < min_w or h < min_h or win.scrolling:
            return None, round(t.px(100)), [f"окну нужно не меньше {min_w}x{min_h} px, а на снимке {w}x{h} px "
                                            f"(экран {screen_w}x{screen_h})"]
        root.geometry(f"{w}x{h}+0+0")
        root.attributes("-topmost", True)               # окно поверх остальных: на снимок не попадёт чужое окно
        root.lift()
        for _ in range(8):
            root.update()
            time.sleep(0.03)
        time.sleep(0.4)                                  # отложенная перерисовка чертежа
        root.update()
        clipped = bench.find_clipped_widgets(root)
        path = Path(tempfile.mkdtemp(prefix="mkga-snap-")) / "shot.png"
        if not bench.grab(root, path):
            raise RuntimeError("снимок экрана не удался (нужна Windows с рабочим столом)")
        image = Image.open(path).convert("RGB")
        image.load()
        return image, round(t.px(100)), clipped
    finally:
        win.close()
        gc.collect()


def compare(actual, expected, scale: int):
    """Сравнить два снимка. Возвращает (описание отличия или None, картинка различий)."""
    from PIL import Image, ImageChops

    if actual.size != expected.size:
        return f"размер снимка {actual.size[0]}x{actual.size[1]}, эталон {expected.size[0]}x{expected.size[1]}", None
    diff = ImageChops.difference(actual, expected).convert("L").point(lambda v: 255 if v > PIXEL_DELTA else 0)
    changed = diff.histogram()[255]
    share = changed / (actual.size[0] * actual.size[1])
    block = max(1, round(BLOCK * scale / 100))
    cells = diff.resize((max(1, actual.size[0] // block), max(1, actual.size[1] // block)), Image.BOX)
    worst = cells.getextrema()[1] / 255.0
    problems = []
    if share > MAX_CHANGED_SHARE:
        problems.append(f"отличается {share * 100:.2f}% пикселей (допуск {MAX_CHANGED_SHARE * 100:.2f}%)")
    if worst > BLOCK_SHARE:
        cw = cells.size[0]
        values = list(cells.get_flattened_data() if hasattr(cells, "get_flattened_data") else cells.getdata())
        index = max(range(len(values)), key=values.__getitem__)
        problems.append(f"пятно отличия около x={index % cw * block}, y={index // cw * block} "
                        f"({worst * 100:.0f}% блока {block}x{block} px)")
    return ("; ".join(problems) or None), diff


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--only", help="часть имени сценария (например hub или dark)")
    ap.add_argument("--update", action="store_true", help="перезаписать эталоны этого масштаба экрана")
    args = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from mkga.console import ensure_utf8_output
    ensure_utf8_output()
    try:
        import PIL  # noqa: F401
    except ImportError:
        print("Нужен Pillow: pip install pillow (инструмент разработки)")
        return 2

    from PIL import Image
    failed, checked, skipped = [], 0, 0
    for name, build in scenarios().items():
        if args.only and args.only not in name:
            continue
        try:
            result = take_snapshot(build)
        except Exception as exc:                         # noqa: BLE001
            print(f"{name}: НЕ УДАЛОСЬ СНЯТЬ: {exc}")
            return 2
        image, scale, clipped = result
        base, _, theme_name = name.rpartition("_")
        target = SNAP_DIR / f"{base}_s{scale}_{theme_name}.png"
        if image is None:
            if target.exists() and not args.update:     # раньше умещалось, теперь нет: окно разрослось, это регресс
                failed.append(name)
                print(f"{name}: ОКНО БОЛЬШЕ НЕ УМЕЩАЕТСЯ в размер эталона: {clipped[0]}")
            else:
                print(f"{name}: окно этого размера не умещается на экране, пропущено")
                skipped += 1
            continue
        if clipped:
            failed.append(name)
            print(f"{name}: ОБРЕЗАНО")
            for line in clipped:
                print(f"    {line}")
        if args.update:
            SNAP_DIR.mkdir(parents=True, exist_ok=True)
            changed = not target.exists() or Image.open(target).convert("RGB").tobytes() != image.tobytes()
            image.save(target, optimize=True)
            print(f"{name}: эталон {'обновлён' if changed else 'без изменений'}: {target.relative_to(ROOT)}")
            continue
        if not target.exists():
            print(f"{name}: нет эталона для масштаба {scale}% ({target.name}), пропущено (создать: --update)")
            skipped += 1
            continue
        checked += 1
        problem, diff = compare(image, Image.open(target).convert("RGB"), scale)
        if problem:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            actual_path, diff_path = OUT_DIR / f"{target.stem}_actual.png", OUT_DIR / f"{target.stem}_diff.png"
            image.save(actual_path)
            if diff is not None:
                diff.save(diff_path)
            failed.append(name)
            print(f"{name}: ОТЛИЧАЕТСЯ от эталона: {problem}\n    снимок {actual_path.relative_to(ROOT)}"
                  + (f", разница {diff_path.relative_to(ROOT)}" if diff is not None else ""))
        else:
            print(f"{name}: ok")
    print(f"Проверено {checked}, пропущено {skipped}, с проблемами {len(set(failed))}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
