"""Тесты `ModContext.store()` и проверка, что окна GitCAD не берут `ctx.backups` напрямую.

Ошибка была такой: окно вызывало `ctx.backups.begin(...)`, а `ModContext.backups` по умолчанию `None`
(хранилище создавалось только внутри `ModContext.session()`). Теперь его создаёт `ctx.store()`,
и окно получает хранилище через него же.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from mkga.core.safe_io import BackupStore
from mkga.runner import ModContext

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = (ROOT / "mods" / "versions" / "mkga_versions" / "ui.py",
           ROOT / "mods" / "versions" / "mkga_versions" / "remote_ui.py")
#: Как нельзя брать хранилище в коде окна: только `ctx.store()`.
FORBIDDEN = ("ctx.backups.", ", ctx.backups", "(ctx.backups", "store=ctx.backups")


def make_ctx(tmp_path: Path) -> ModContext:
    """Контекст мода без хранилища (как при запуске из хаба: `backups` не передан)."""
    return ModContext(mod_dir=tmp_path, data_dir=tmp_path / "d", mod_id="versions")


def test_store_creates_backup_store_and_keeps_it(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    assert ctx.backups is None
    store = ctx.store()
    assert isinstance(store, BackupStore)
    assert ctx.store() is store                        # второй вызов: тот же объект
    assert ctx.backups is store                        # сессии отката идут через него же


def test_store_uses_mkga_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    with mock.patch.dict(os.environ, {"MKGA_HOME": str(home)}):
        ctx = make_ctx(tmp_path)
        store = ctx.store()
        assert Path(store.root) == home / "backups"


def test_windows_use_store_not_backups() -> None:
    for path in WINDOWS:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines()
                 if not line.lstrip().startswith("#")]
        text = "\n".join(lines)
        for bad in FORBIDDEN:
            assert bad not in text, f"{path.name}: остался {bad!r}, нужно ctx.store()"
