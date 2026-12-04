"""Регресс: на Windows в CI вывод русского текста в трубу падал с UnicodeEncodeError (cp1252)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mkga import __version__

ROOT = Path(__file__).resolve().parent.parent


def run(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONIOENCODING="cp1252")  # как в консоли GitHub Actions на Windows
    return subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True)


class ConsoleEncodingTests(unittest.TestCase):
    def test_validate_registry_prints_russian_into_pipe(self):
        r = run("tools/validate_registry.py")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("записей".encode("utf-8"), r.stdout)

    def test_release_notes_prints_russian_into_pipe(self):
        # шаг «Release notes» в release.yml падал на печати «Записано:» в cp1252
        with tempfile.TemporaryDirectory() as tmp:
            r = run("tools/release_notes.py", __version__, "--out", str(Path(tmp) / "notes.md"))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))

    def test_cli_prints_russian_into_pipe(self):
        r = run("-m", "mkga", "check", "mods")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("Нарушений".encode("utf-8"), r.stdout)

    def test_help_into_null_device_does_not_crash(self):
        # NUL на Windows отвечает isatty() == True, но кодировка у него системная: «→» из справки не влезает
        env = dict(os.environ, PYTHONIOENCODING="cp1251")
        r = subprocess.run([sys.executable, "-m", "mkga", "--help"], cwd=ROOT, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))

    def test_ensure_utf8_output_survives_streams_without_reconfigure(self):
        import io
        from unittest import mock
        from mkga.console import ensure_utf8_output
        with mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", None):
            ensure_utf8_output()  # не падает


if __name__ == "__main__":
    unittest.main()
