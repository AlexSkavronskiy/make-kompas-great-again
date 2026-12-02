"""ЖИВАЯ проверка различий версий A07 на настоящем КОМПАС: две версии одной детали в git-репозитории.

    $env:MKGA_LIVE_KOMPAS = "1"; python -m unittest tests.test_live_versions -v

Пропускается без MKGA_LIVE_KOMPAS=1 (нужны запущенный КОМПАС и git). Образец A02 «Втулка» строится с длиной 20 и 30
во временной папке-проекте, обе версии фиксируются со сводками. Проверяется:

- различие сводок даёт изменение объёма ровно по формуле pi/4*(D^2-d^2)*L (допуск рецепта 1e-6);
- картинки «было» и «стало» снимаются из байтов версий (рабочий файл не открывается) и различаются;
- логика окна (`mkga.vcs.view`) показывает то же самое по файлу на диске и по фиксации.

Документы пользователя не трогаются: число открытых документов до и после одинаково, запись только во временную папку.
"""

import json
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LIVE = os.environ.get("MKGA_LIVE_KOMPAS") == "1"
ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "docs" / "recipes" / "01-bushing.mkga.json"
PNG = b"\x89PNG\r\n\x1a\n"


def bushing_volume(D: float, d: float, L: float) -> float:
    return math.pi / 4 * (D ** 2 - d ** 2) * L


@unittest.skipUnless(LIVE, "живая проверка: задайте MKGA_LIVE_KOMPAS=1 и запустите КОМПАС")
class LiveVersionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from mkga.core.kompas import connect
        from mkga.vcs.git import find_git
        if find_git() is None:
            raise unittest.SkipTest("git не найден")
        cls.k = connect()

    def setUp(self):
        from mkga.core.safe_io import BackupStore
        from mkga.vcs.repo import Repo
        self.count = self.k.app7.Documents.Count
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / "gitconfig").write_text("", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                                           "MKGA_HOME": str(self.tmp / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.store = BackupStore(self.tmp / "store", trash=lambda p: shutil.move(str(p), str(self.tmp / "trash")))
        self.project = self.tmp / "Проект"
        self.repo = Repo(self.project).init(store=self.store)
        self.work = self.tmp / "work"

    def tearDown(self):
        self.assertEqual(self.k.app7.Documents.Count, self.count)    # тест не оставил документов

    def save_version(self, length: float) -> None:
        """Образец «Втулка» с длиной `length`: деталь и рецепт в проект, через сессию отката."""
        from mkga.core import recipe
        text = SAMPLE.read_text(encoding="utf-8").replace('"L": 20', f'"L": {length:g}')
        result = recipe.build(recipe.evaluate(recipe.parse(text)), self.k)
        try:
            with self.store.begin("live-versions", f"Втулка L={length:g}") as session:
                result.part.save_as(session, self.project / "Втулка.m3d")
                session.write_text(self.project / "Втулка.mkga.json", text)
        finally:
            result.close()

    def summarizer(self, path: Path) -> dict:
        from mkga.vcs.view import summarize_file
        return summarize_file(self.k, path, self.work)

    def test_two_versions_differ_by_formula_and_by_picture(self):
        from mkga.vcs import view
        from mkga.vcs.diff import diff_summaries, render_versions

        params = json.loads(SAMPLE.read_text(encoding="utf-8"))["params"]
        D, d = params["D"], params["d"]
        self.save_version(20)
        first = self.repo.commit("Втулка L=20", summarizer=self.summarizer)
        self.save_version(30)
        second = self.repo.commit("Втулка L=30", summarizer=self.summarizer)

        old = view.stored_summary(self.repo, first, "Втулка.m3d")
        new = view.stored_summary(self.repo, second, "Втулка.m3d")
        self.assertAlmostEqual(old["volume_mm3"], bushing_volume(D, d, 20), delta=1e-6 * bushing_volume(D, d, 20))
        self.assertAlmostEqual(new["volume_mm3"], bushing_volume(D, d, 30), delta=1e-6 * bushing_volume(D, d, 30))
        changes = {c.field: c for c in diff_summaries(old, new)}
        self.assertIn("volume_mm3", changes)
        self.assertIn("bbox_mm", changes)
        self.assertAlmostEqual(changes["volume_mm3"].after - changes["volume_mm3"].before,
                               bushing_volume(D, d, 10), delta=1e-6 * bushing_volume(D, d, 30))

        images = render_versions(self.k, [("v1.m3d", self.repo.file_bytes(first, "Втулка.m3d")),
                                          ("v2.m3d", self.repo.file_bytes(second, "Втулка.m3d"))], self.work)
        self.assertEqual(len(images), 2)
        self.assertTrue(all(image.startswith(PNG) for image in images))
        self.assertNotEqual(images[0], images[1])                     # длина 20 и 30 выглядят по-разному
        self.assertEqual(list(self.work.iterdir()), [])               # временные копии удалены

        # Логика окна: файл из фиксации (по сохранённым сводкам) и изменение на диске (живое чтение).
        item = next(i for i in view.commit_items(self.repo, second) if i.path == "Втулка.m3d")
        self.assertIn("Различия:", view.summary_text(self.repo, item, None, self.work))
        self.assertIn('+    "L": 30,', view.recipe_text(self.repo, item).splitlines())
        self.save_version(40)
        work = next(i for i in view.working_items(self.repo.status()) if i.path == "Втулка.m3d")
        text = view.summary_text(self.repo, work, self.k, self.work)
        self.assertIn("объём", text)
        self.assertNotIn("Сравнить сводки нельзя", text)
        before, after = view.version_images(self.repo, work, self.k, self.work)
        self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main()
