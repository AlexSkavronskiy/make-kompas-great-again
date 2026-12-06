"""Замер скорости и проверка графики при изменении размера окон MKGA (без участия человека, КОМПАС не нужен).

Окна мода и хаба рисуют скруглённые элементы картинками темы; при перетаскивании рамки окно может «залипать»
или показывать битую графику. Скрипт открывает окно (фейковый КОМПАС, данные во временной папке), прогоняет
лесенку размеров от минимального до максимального и обратно (как при протягивании рамки), на каждом шаге
ждёт полной отрисовки и печатает время шага (медиана, p95, максимум). С `--shots` делает снимки окна (PNG).

Запуск (нужен Windows с дисплеем; окно видно на экране 10-20 секунд, мышь и клавиатуру не трогать):

    python tools/bench_resize.py                          # каталог комплектующих, хаб, демо из исходников
    python tools/bench_resize.py components --shots build/bench
    python tools/bench_resize.py hub --limit-ms 150       # свой порог для p95
    python tools/bench_resize.py --exe build/dist/MKGA/MKGA.exe   # то же для СОБРАННОГО exe

`--exe` важен: пункты меню КОМПАС запускают именно собранный exe, а он не обновляется сам. Если правки в
`mkga/ui` не отражены в замере exe, значит, exe собран раньше: `python tools/build_exe.py`.

Код выхода: 0 всё в пороге, 1 какой-то шаг медленнее порога, 2 не удалось замерить.
Подробности и как читать снимки: docs/TESTING_UI.md.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGETS = ("components", "hub", "demo")
DEFAULT_LIMIT_MS = 250.0   # порог p95 шага. Экран 2880x1800 (200%): сейчас каталог 90-180 мс, хаб 100-210 мс; до ускорения было 700-1100 мс


def _open_target(target: str) -> None:
    """Открыть окно цели из исходников (mainloop подменён режимом замера через MKGA_BENCH_RESIZE)."""
    sys.path.insert(0, str(ROOT))
    tmp = Path(tempfile.mkdtemp(prefix="mkga-bench-"))
    if target == "hub":
        from mkga.ui.hub import run_hub
        (tmp / "mods").mkdir()
        os.environ.setdefault("MKGA_LOG_DIR", str(tmp / "logs"))   # журнал хаба во временную папку, не в настоящую
        run_hub(str(ROOT / "registry" / "registry.json"), tmp / "mods")
    elif target == "demo":
        from mkga.ui.demo import run_demo
        run_demo(fake_kompas=True, dark=False)
    elif target == "components":
        from mkga.core.fake import FakeDocument, make_fake_kompas
        from mkga.runner import ModContext, run_mod_dir
        mod_dir = ROOT / "mods" / "components"
        ctx = ModContext(mod_dir=mod_dir, data_dir=tmp / "data",
                         connect=lambda: make_fake_kompas(documents=[FakeDocument("Фейк.m3d")]))
        run_mod_dir(mod_dir, ctx)
    else:
        raise SystemExit(f"неизвестная цель {target}")


def _measure(target: str, steps: int, shots: Path | None, exe: Path | None) -> dict:
    """Один замер в отдельном процессе (чистый Tk на каждую цель)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", MKGA_BENCH_RESIZE=target, MKGA_BENCH_STEPS=str(steps),
               MKGA_NO_UPDATE_CHECK="1", MKGA_BENCH_T0=repr(time.time()))
    if shots:
        env["MKGA_BENCH_SHOTS"] = str(shots)
    if exe:
        cmd = [str(exe)] if target == "hub" else [str(exe), "run", target]
    else:
        cmd = [sys.executable, str(Path(__file__).resolve()), "--open", target]
    out = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    for line in reversed(out.stdout.splitlines()):
        if line.startswith("BENCH_RESULT "):
            return json.loads(line[len("BENCH_RESULT "):])
    hint = ("\nexe, видимо, собран до появления режима замера: пересоберите `python tools/build_exe.py`."
            if exe else "")
    raise RuntimeError("нет результата замера." + hint + "\n" + (out.stdout + out.stderr)[-1500:])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("targets", nargs="*", help="components, hub, demo (по умолчанию все)")
    ap.add_argument("--steps", type=int, default=24, help="шагов в одну сторону (по умолчанию 24; 0: только первый кадр)")
    ap.add_argument("--limit-ms", type=float, default=DEFAULT_LIMIT_MS, help="порог для p95 шага, мс")
    ap.add_argument("--shots", type=Path, help="папка для снимков окна (Pillow необязателен, без него снимок через GDI)")
    ap.add_argument("--exe", type=Path, help="замерить собранный MKGA.exe вместо исходников")
    ap.add_argument("--open", help=argparse.SUPPRESS)   # внутренний: открыть одну цель в этом процессе
    args = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    from mkga.console import ensure_utf8_output
    ensure_utf8_output()

    if args.open:
        _open_target(args.open)
        return 0

    targets = args.targets or list(TARGETS)
    bad = [t for t in targets if t not in TARGETS]
    if bad:
        ap.error(f"неизвестные цели {bad}; доступны {', '.join(TARGETS)}")
    failed = False
    for target in targets:
        if args.exe and target == "demo":              # демо не мод и не окно хаба: в exe его не запустить командой run
            print(f"{target:11s} для exe не замеряется (только из исходников)")
            continue
        try:
            res = _measure(target, args.steps, args.shots, args.exe)
        except Exception as exc:                       # noqa: BLE001 - сообщаем и выходим с кодом 2
            print(f"{target}: НЕ УДАЛОСЬ ЗАМЕРИТЬ: {exc}")
            return 2
        if "first_frame_ms" in res:
            print(f"{target:11s} первый кадр {res['first_frame_ms']} мс: тема {res['theme_ms']}, построение {res['build_ms']}, "
                  f"первый update {res['first_update_ms']}; от запуска процесса {res.get('since_launch_ms', '?')} мс")
        if args.steps <= 0:
            continue
        slow = res["p95_ms"] > args.limit_ms
        failed |= slow or bool(res.get("clipped"))
        print(f"{target:11s} экран {res['screen']} масштаб {res['dpi_scale']}: минимум окна {res.get('min_size', '?')}, "
              f"нужно содержимому {res.get('req_size', '?')}; шаг медиана {res['median_ms']} мс, "
              f"p95 {res['p95_ms']} мс, максимум {res['max_ms']} мс (порог p95 {args.limit_ms:g}) "
              f"{'МЕДЛЕННО' if slow else 'ok'}")
        for line in res.get("clipped", []):
            print(f"            ОБРЕЗАНО {line}")
        for shot in res.get("shots", []):
            print(f"            снимок: {shot}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
