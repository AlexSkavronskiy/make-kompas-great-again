"""Проверка отрисовки хаба со вкладками: разворот, размеры, переключение и закрытие вкладок (КОМПАС не нужен).

Хаб открывается из исходников на временных данных и фейковом КОМПАС, с модами из `mods/` во вкладках. На каждом шаге
сценария окно снимается дважды: сразу после действия (как его видит человек) и после принудительной полной
перерисовки всего окна (`RedrawWindow` со всеми дочерними окнами). Если снимки различаются, на экране остались
«хвосты» старой раскладки или недорисованные виджеты: это и есть поломка графики. Плюс счётчики GDI/USER процесса
(исчерпание даёт чёрные прямоугольники) и поиск обрезанных виджетов.

    python tools/check_tabs_render.py                      # тема из настроек, масштаб экрана как есть
    python tools/check_tabs_render.py --theme dark
    set MKGA_FAKE_SCREEN=2880x1800@100 & python tools/check_tabs_render.py   # шрифты и размеры как при 100%
    python tools/check_tabs_render.py --out build/render   # папка снимков (по умолчанию build/render-<время>)

Окно на экране 1-3 минуты, мышь и клавиатуру не трогать, поверх окна не должно быть других. Нужен Windows (снимки и
перерисовка через GDI). Pillow необязателен. Пишет только в папку --out и во временную папку.
Код выхода: 0 артефактов нет, 1 есть различия или рост GDI, 2 проверить не удалось.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TAB_MODS = ("components", "versions", "agent", "bom")


def gui_resources() -> dict:
    """GDI и USER объекты своего процесса (Windows), иначе пусто."""
    if sys.platform != "win32":
        return {}
    import ctypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    user32.GetGuiResources.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    h = kernel32.GetCurrentProcess()
    return {"gdi": user32.GetGuiResources(h, 0), "user": user32.GetGuiResources(h, 1),
            "gdi_peak": user32.GetGuiResources(h, 2), "user_peak": user32.GetGuiResources(h, 4)}


def force_redraw(root) -> None:
    """Полная перерисовка окна и всех дочерних окон силами Windows (на других системах только update)."""
    if sys.platform == "win32":
        import ctypes
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        # INVALIDATE | ERASE | ALLCHILDREN | FRAME. Без UPDATENOW: синхронная перерисовка из чужого потока
        # останавливала таймеры Tk до следующего события окна (ложные «Сторож: интерфейс не отвечает»).
        flags = 0x0001 | 0x0004 | 0x0080 | 0x0400
        ctypes.windll.user32.RedrawWindow(hwnd, None, None, flags)
    settle(root)


STALL = {"max_ms": 0.0}


def settle(root, seconds: float = 0.6) -> None:
    """Обработать события; самый долгий root.update() запоминается: зависание главного потока = недорисованное окно."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        t0 = time.perf_counter()
        root.update()
        STALL["max_ms"] = max(STALL["max_ms"], (time.perf_counter() - t0) * 1000)
        time.sleep(0.01)


def grab_rgb(root) -> tuple[int, int, bytes] | None:
    from mkga.ui import bench
    root.update()
    x, y, w, h = root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height()
    try:
        return bench._grab_gdi(x, y, w, h)
    except (AttributeError, OSError):
        return None


def diff_ratio(a: tuple[int, int, bytes], b: tuple[int, int, bytes]) -> tuple[float, bytes]:
    """Доля различающихся пикселей (порог 24 по сумме каналов) и картинка различий (красным)."""
    w, h, ra = a
    _, _, rb = b
    if a[:2] != b[:2]:
        return 1.0, b""
    n = w * h
    out = bytearray(ra)
    bad = 0
    for i in range(0, n * 3, 3):
        if abs(ra[i] - rb[i]) + abs(ra[i + 1] - rb[i + 1]) + abs(ra[i + 2] - rb[i + 2]) > 24:
            bad += 1
            out[i:i + 3] = b"\xff\x00\x00"
    return bad / n, bytes(out)


def save_png(path: Path, img: tuple[int, int, bytes]) -> None:
    from mkga.ui import bench
    path.write_bytes(bench._png_bytes(img[0], img[1], img[2]))


def build_app(tmp: Path, theme: str | None, mods_from: Path | None = None, real_kompas: bool = False):
    from mkga.runner import open_in_tab
    from mkga.ui import browser
    mods = tmp / "mods"
    mods.mkdir()
    source = mods_from or ROOT / "mods"
    for mod in TAB_MODS:
        if (source / mod).is_dir():
            shutil.copytree(source / mod, mods / mod)
    app = browser.BrowserApp(registry="file:///nonexistent", mods_dir=mods, tabs_path=tmp / "tabs.json",
                             data_root=tmp / "data", fake_kompas=not real_kompas, open_in_tab_fn=open_in_tab,
                             loader=lambda _r: [], bundled=[], log_dir=tmp / "log", start_watchdog=False,
                             theme_name=theme, launcher=lambda *a, **k: None)
    app.start()
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--theme", choices=("light", "dark"), default="light")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--mods-from", type=Path, default=None,
                        help="взять моды из этой папки (копией), например %%APPDATA%%\\MKGA\\mods")
    parser.add_argument("--real-kompas", action="store_true", help="подключаться к запущенному КОМПАС, а не к фейку")
    parser.add_argument("--threshold", type=float, default=0.002, help="допустимая доля различий (0.2%)")
    args = parser.parse_args(argv)
    out = args.out or ROOT / "build" / f"render-{time.strftime('%Y%m%d-%H%M%S')}-{args.theme}"
    out.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="mkga-render-"))
    os.environ.setdefault("MKGA_NO_UPDATE_CHECK", "1")
    report: list[dict] = []
    failures = 0
    try:
        app = build_app(tmp, args.theme, args.mods_from, args.real_kompas)
    except Exception as e:  # noqa: BLE001
        print(f"Не удалось открыть хаб: {e}")
        return 2
    win = app.main_window
    root = win.root
    # Сторож как в настоящем хабе: зависание главного потока больше 2 с печатается сразу, со стеком
    from mkga.ui.browser import _main_thread_stack
    stalls: list[str] = []

    def on_stall(owner):
        text = f"СТОРОЖ: интерфейс не отвечает (COM: {owner or 'свободен'}){_main_thread_stack(12)}"
        stalls.append(text)
        print(text, flush=True)

    app._on_stall = on_stall
    app.start_watchdog()
    root.geometry("+40+40")
    settle(root, 1.5)
    start_res = gui_resources()

    def step(name: str) -> None:
        nonlocal failures
        settle(root)
        before = grab_rgb(root)
        force_redraw(root)
        after = grab_rgb(root)
        res = gui_resources()
        entry = {"step": name, "size": f"{root.winfo_width()}x{root.winfo_height()}",
                 "stall_ms": round(STALL["max_ms"]), **res}
        STALL["max_ms"] = 0.0
        if before is not None and after is not None:
            ratio, diff = diff_ratio(before, after)
            entry["diff"] = round(ratio, 5)
            if ratio > args.threshold:
                failures += 1
                save_png(out / f"{len(report):02d}-{name}-seen.png", before)
                save_png(out / f"{len(report):02d}-{name}-redrawn.png", after)
                if diff:
                    save_png(out / f"{len(report):02d}-{name}-diff.png", (before[0], before[1], diff))
            elif len(report) % 4 == 0:
                save_png(out / f"{len(report):02d}-{name}.png", after)
        report.append(entry)
        print(json.dumps(entry, ensure_ascii=False), flush=True)

    def tabs():
        return list(app.model.windows[0].tabs)

    def select(tab) -> None:
        win._on_strip_select(tab.id)
        app._sync_all()

    def maximize(on: bool) -> None:
        if sys.platform == "win32":
            root.state("zoomed" if on else "normal")
        elif on:
            root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight() - 60}+0+0")
        else:
            root.geometry("1240x740+40+40")

    step("home")
    for mod in TAB_MODS:
        if (tmp / "mods" / mod).is_dir():
            app.open_mod(mod)
            opened = any(t.target == mod for t in tabs())
            step(f"open-{mod}" if opened else f"open-{mod}-NOT-IN-TAB")
    win.fit_min_size()        # как mainloop настоящего хаба: именно здесь окно уходило в прокрутку (11.12.2026)
    step("fit-min-size" + ("-SCROLLING" if win.scrolling else ""))
    if win.scrolling:
        failures += 1
    for rnd in range(2):
        maximize(True)
        step(f"max{rnd}")
        for tab in tabs():
            select(tab)
            step(f"max{rnd}-{tab.target or tab.kind}")
        maximize(False)
        step(f"restore{rnd}")
        for tab in tabs():
            select(tab)
            step(f"restore{rnd}-{tab.target or tab.kind}")
    # протягивание рамки на каждой вкладке
    for tab in tabs():
        select(tab)
        for i, (w, h) in enumerate(((900, 600), (1500, 900), (1100, 700), (1800, 1000))):
            root.geometry(f"{w}x{h}")
            settle(root, 0.15)
        step(f"resize-{tab.target or tab.kind}")
    # разворот на одной вкладке, переключение на другую, сворачивание обратно
    for tab in tabs():
        select(tab)
        maximize(True)
        settle(root, 0.3)
        others = [t for t in tabs() if t.id != tab.id]
        if others:
            select(others[0])
        maximize(False)
        step(f"max-switch-restore-{tab.target or tab.kind}")
    # колесо мыши над каждой вкладкой
    for tab in tabs():
        select(tab)
        for _ in range(3):
            root.event_generate("<MouseWheel>", delta=-120, x=20, y=20)
        step(f"wheel-{tab.target or tab.kind}")
    # закрыть и открыть вкладки
    for tab in [t for t in tabs() if t.kind != "home"]:
        win.close_tab(tab.id)
        app._sync_all()
        step(f"close-{tab.target}")
    for mod in TAB_MODS:
        if (tmp / "mods" / mod).is_dir():
            app.open_mod(mod)
    maximize(True)
    step("reopen-max")
    end_res = gui_resources()
    app.close()
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
    if app.watchdog is not None:
        app.watchdog.stop()
    summary = {"stalls": len(stalls), "failures": failures, "steps": len(report), "gui_start": start_res, "gui_end": end_res,
               "out": str(out)}
    (out / "report.json").write_text(json.dumps({"summary": summary, "steps": report}, ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    print("ИТОГ", json.dumps(summary, ensure_ascii=False))
    grew = bool(start_res) and end_res.get("gdi", 0) > max(2000, start_res.get("gdi", 0) * 4)
    return 1 if failures or grew else 0


if __name__ == "__main__":
    raise SystemExit(main())
