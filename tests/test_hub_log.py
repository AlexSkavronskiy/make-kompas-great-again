"""Журнал хаба в файле (T06): папка по переменной окружения, дозапись, ротация 1 МБ x 5. Настоящую папку не трогаем."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.hub_log import MAX_BYTES, MAX_FILES, LogFile, default_log_dir


class HubLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "logs"

    def tearDown(self):
        self._tmp.cleanup()

    def test_limits(self):
        self.assertEqual((MAX_BYTES, MAX_FILES), (1024 * 1024, 5))

    def test_folder_override(self):
        with mock.patch.dict(os.environ, {"MKGA_LOG_DIR": str(self.dir)}):
            self.assertEqual(default_log_dir(), self.dir)
        env = {k: v for k, v in os.environ.items() if k != "MKGA_LOG_DIR"}
        with mock.patch.dict(os.environ, {**env, "MKGA_HOME": str(self.dir.parent)}, clear=True):
            self.assertEqual(default_log_dir(), self.dir.parent / "logs")
        env.pop("MKGA_HOME", None)
        with mock.patch.dict(os.environ, {**env, "LOCALAPPDATA": "L", "XDG_DATA_HOME": "X"}, clear=True):
            self.assertEqual(default_log_dir().parts[-2:], ("MKGA", "logs"))

    def test_lines_are_appended_with_time(self):
        log = LogFile(self.dir, clock=lambda: 1_700_000_000.0)
        self.assertFalse(self.dir.exists())                  # папка создаётся только при первой записи
        log.write("первая\nвторая")
        log.write("[mod] третья")
        lines = log.path().read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[0], r"^\d\d:\d\d:\d\d первая$")
        self.assertTrue(lines[2].endswith("[mod] третья"))
        self.assertRegex(log.path().name, r"^hub-\d{4}-\d\d-\d\d\.log$")

    def test_rotation_keeps_at_most_max_files_of_max_bytes(self):
        log = LogFile(self.dir, max_bytes=200, max_files=3)
        for i in range(60):
            log.write(f"строка {i:03d} " + "x" * 20)
        files = log.files()
        self.assertEqual(len(files), 3)
        self.assertTrue(all(p.stat().st_size <= 200 for p in files))
        self.assertEqual(files[-1], log.path())              # текущий файл самый новый
        self.assertIn("строка 059", log.path().read_text(encoding="utf-8"))
        (self.dir / "other.txt").write_text("чужой файл", encoding="utf-8")
        for i in range(20):
            log.write("y" * 50)
        self.assertTrue((self.dir / "other.txt").exists())    # удаляются только свои журналы

    def test_new_day_prunes_old_days(self):
        day = [1_700_000_000.0]
        log = LogFile(self.dir, max_files=2, clock=lambda: day[0])
        for _ in range(4):
            log.write("день")
            day[0] += 86400
        self.assertEqual(len(log.files()), 2)

    def test_write_error_does_not_raise(self):
        blocker = Path(self._tmp.name) / "file"
        blocker.write_text("x", encoding="utf-8")
        log = LogFile(blocker / "logs")                      # родитель это файл: создать папку нельзя
        log.write("строка")
        self.assertTrue(log.error)
        log.write("ещё")                                     # после ошибки запись отключена, без исключений


if __name__ == "__main__":
    unittest.main()
