"""Обновление самого хаба (проверка релизов, скачивание, замена папки программы): общее для старого хаба и хаба со вкладками.

Окно задаёт `self._update_ops` (`updater.UpdateOps` или None, тогда обновления выключены: тесты, снимки), регистрирует
сообщения `update_found` и `update_prepared` и показывает найденную версию своими `_show_update` и `_hide_update`.
После успешной подготовки вызывается `_close_for_update()`: окно закрывается, скрипт замены открывает новую версию.
"""

from __future__ import annotations

import os
import threading
from tkinter import messagebox

from .. import __version__, updater
from ..release_stage import label as stage_label


class HubUpdateMixin:
    """Проверка и установка обновлений хаба (см. docstring модуля)."""

    _update_ops = None
    _update_release = None

    def _show_update(self, release: "updater.Release") -> None:
        self._update_release = release

    def _hide_update(self) -> None:
        self._update_release = None

    def _close_for_update(self) -> None:
        self.update_started = True
        self.close()

    def check_updates_now(self) -> None:
        """Кнопка «Проверить обновления»: проверить сразу, даже если версия была пропущена."""
        if self._update_ops is None:
            self.log("Проверка обновлений выключена в этом запуске.", tag="muted")
            return
        self.log("Проверяю обновления…", tag="muted")
        self._check_updates(force=True)

    def _start_update_logic(self, state: dict | None) -> None:
        """При запуске: показать найденное раньше и, если пора и не отключено, проверить заново (раз в сутки, в фоне)."""
        if self._update_ops is None:
            return
        cached = (state or {}).get("update") or updater.release_from_dict(self.ctx.settings.get("update_release") or {})
        if cached is not None and updater.is_newer(cached.version, __version__):
            self._show_update(cached)
        if os.environ.get("MKGA_NO_UPDATE_CHECK"):         # замеры и снимки окон: без обращения к сети
            return
        if self.ctx.settings.get("auto_update_check", True) and updater.due(self.ctx.settings.get("last_update_check")):
            self._check_updates(force=False)

    def _check_updates(self, force: bool) -> None:
        if self._update_ops is None:
            return
        if force:
            self.set_status("Проверяю обновления…")
        ops = self._update_ops

        def work() -> None:
            try:
                self.post("update_found", ops.check(), "", force)
            except updater.UpdateError as e:
                self.post("update_found", None, str(e), force)
            except Exception as e:  # noqa: BLE001  проверка обновлений не должна ронять хаб
                self.post("update_found", None, f"Не удалось проверить обновления: {type(e).__name__}: {e}", force)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_found(self, release: "updater.Release | None", error: str, force: bool) -> None:
        if error:
            self.log(error, tag="error" if force else "muted")
            if force:
                self.set_status("Обновления: не удалось проверить")
            return
        import time
        self.ctx.settings.set("last_update_check", time.time())
        if release is None:
            self.ctx.settings.set("update_release", {})
            self._hide_update()
            if force:
                self.log(f"Установлена последняя версия: {stage_label(__version__)}.", tag="ok")
                self.set_status("Обновлений нет")
            return
        self.ctx.settings.set("update_release", updater.release_to_dict(release))
        if force or self.ctx.settings.get("skipped_update") != release.version:
            self._show_update(release)
            self.log(f"Доступна новая версия: {stage_label(release.version)} (у вас {stage_label(__version__)}).", tag="ok")

    def _skip_update(self) -> None:
        if self._update_release is not None:
            self.ctx.settings.set("skipped_update", self._update_release.version)
            self.log(f"Версия {stage_label(self._update_release.version)} пропущена: напоминать не будем (кнопка «Проверить "
                     "обновления» покажет её снова).", tag="muted")
        self._hide_update()

    def _update_clicked(self) -> None:
        release, ops = self._update_release, self._update_ops
        if release is None or ops is None or self._busy:
            return
        target = ops.app_dir()
        if target is None:
            messagebox.showinfo("Обновление", "Вы запускаете хаб из исходников, обновить его на месте нельзя.\n\n"
                                f"Обновите репозиторий (git pull) или скачайте релиз: {release.page_url or 'GitHub'}",
                                parent=self.root)
            return
        problem = ops.can_replace(target)
        if problem:
            messagebox.showwarning("Обновление", problem, parent=self.root)
            return
        if self._warn_blocking(target):
            return
        size = f"{release.zip_size / 1048576:.0f} МБ" if release.zip_size else "около 20 МБ"
        notes = updater.short_notes(release.notes)
        text = (f"Установить MKGA {stage_label(release.version)} (сейчас {stage_label(__version__)})?\n\n"
                + (f"{notes}\n\n" if notes else "")
                + f"Будет скачано {size} с GitHub, проверена контрольная сумма, затем хаб закроется и откроется уже в новой "
                  "версии. Ваши моды, настройки и свои детали не затрагиваются (они лежат в %APPDATA%\\MKGA). Прежняя версия "
                  f"останется в папке «{target.name}.old».\n\nЕсли к КОМПАС подключён ИИ-агент (Claude, Codex и др.), его связь "
                  "с MKGA перезапустится: клиент подключится к новой версии сам или после своего перезапуска.")
        if not messagebox.askyesno("Обновление MKGA", text, parent=self.root):
            return
        self._set_busy(True)
        self.set_status("Скачиваю обновление…")
        self.log(f"Обновление до {stage_label(release.version)}: скачиваю и проверяю…", tag="muted")
        last = [0.0]

        def progress(done: int, total: int) -> None:
            import time
            if time.monotonic() - last[0] > 0.3:       # не засыпаем очередь сообщений
                last[0] = time.monotonic()
                self.set_status(f"Скачиваю обновление: {done * 100 // total}%" if total else "Скачиваю обновление…")

        def work() -> None:
            try:
                self.post("update_prepared", ops.prepare(release, target, progress), "")
            except updater.UpdateError as e:
                self.post("update_prepared", None, str(e))
            except Exception as e:  # noqa: BLE001
                self.post("update_prepared", None, f"Обновление не удалось: {type(e).__name__}: {e}")

        threading.Thread(target=work, daemon=True).start()

    def _on_update_prepared(self, prepared: "updater.Prepared | None", error: str) -> None:
        self._set_busy(False)
        if prepared is None:
            self.log(error, tag="error")
            self.log("Установленная версия не изменена.", tag="muted")
            self.set_status("Обновление не удалось")
            return
        target = self._update_ops.app_dir()
        if target is not None and self._warn_blocking(target):      # окно мода могли открыть, пока шло скачивание
            self.log("Обновление скачано, но не установлено: закройте окна модов и нажмите «Обновить» снова.", tag="muted")
            self.set_status("Обновление ждёт закрытия окон модов")
            return
        try:
            log_path = self._update_ops.apply(prepared)
        except updater.UpdateError as e:
            self.log(str(e), tag="error")
            self.log("Установленная версия не изменена.", tag="muted")
            self.set_status("Обновление не удалось")
            return
        self.log(f"Обновление скачано и проверено. Хаб закрывается и откроется заново (журнал замены: {log_path}).", tag="ok")
        self._close_for_update()

    def _warn_blocking(self, target) -> bool:
        """Открыты окна модов из папки программы: сказать об этом сейчас, пока хаб виден. Иначе хаб закрылся бы, а замена
        ждала бы эти окна минутами, и человек не понимал бы, почему программа не открывается (06.12.2026)."""
        blocking = getattr(self._update_ops, "blocking", None)
        try:
            found = blocking(target) if blocking else []
        except Exception:  # noqa: BLE001 (проверка вспомогательная: при сбое замена сама дождётся окон)
            found = []
        if not found:
            return False
        messagebox.showwarning("Обновление", f"Открыты окна модов MKGA ({len(found)}). Закройте их и нажмите «Обновить» "
                               "снова: пока они открыты, программу нельзя заменить.", parent=self.root)
        return True
