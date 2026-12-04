"""Защита от потери работы в GitCAD (проверка 04.12.2026, docs/GITCAD_AUDIT.md, баги 1-5).

Открытые в КОМПАС файлы (документ формы v25 и компоненты открытой сборки), сводки, не относящиеся к файлу, и
отмена получения, перехода в ветку и выбора версий: после неё работа коллеги не должна пропадать с сервера.
"""

import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from mkga.core import api5
from mkga.core import constants as C
from mkga.vcs import view
from mkga.vcs.git import VcsError
from mkga.vcs.sync import CONFLICTS, FAST_FORWARD, THEIRS, RejectedError, Sync
from tests.test_vcs_sync import SyncCase, requires_git


def parts(*children):
    return NS(Count=len(children), Part=lambda i: children[i])


def component(path, *children):
    return NS(FileName=str(path), Parts=parts(*children))


def v25_doc(path: Path, doc_type=C.ksDocumentPart, *children):
    """Документ, как его отдаёт КОМПАС v25: `FileName` пуст, `Path` это папка, файл целиком в `PathName`."""
    return NS(FileName=None, Path=str(path.parent) + "\\", PathName=str(path), Name=path.name,
              DocumentType=doc_type, TopPart=NS(Parts=parts(*children)))


def fake_kompas(*docs):
    return NS(app7=NS(Documents=NS(Count=len(docs), Item=lambda i: docs[i])))


class OpenFileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd() / "нет-такой-папки"

    def test_open_document_of_v25_is_recognised(self):
        k = fake_kompas(v25_doc(self.root / "Втулка.m3d"))
        self.assertEqual(api5.document_path(k.app7.Documents.Item(0)), self.root / "Втулка.m3d")
        self.assertTrue(api5.is_open(k, self.root / "Втулка.m3d"))
        self.assertFalse(api5.is_open(k, self.root / "Шайба.m3d"))

    def test_folder_in_path_attribute_gets_the_name(self):
        doc = NS(Path=str(self.root) + "\\", Name="Втулка.m3d")
        self.assertEqual(api5.document_path(doc).name, "Втулка.m3d")

    def test_components_of_an_open_assembly_are_in_use(self):
        inner = component(self.root / "узел" / "Узел.a3d", component(self.root / "узел" / "Ось.m3d"))
        k = fake_kompas(v25_doc(self.root / "Сборка.a3d", C.ksDocumentAssembly,
                                component(self.root / "Корпус.m3d"), inner))
        for name in ("Сборка.a3d", "Корпус.m3d", "узел/Узел.a3d", "узел/Ось.m3d"):
            self.assertTrue(api5.is_in_use(k, self.root / name), name)
        self.assertFalse(api5.is_open(k, self.root / "Корпус.m3d"))
        self.assertFalse(api5.in_use_checker(k)(self.root / "Лишняя.m3d"))


@requires_git
class StaleSummaryTests(SyncCase):
    def commit_with(self, data: bytes, volume):
        self.write(self.a, "Втулка.m3d", data)
        summarizer = None if volume is None else (lambda p: {"schema": 1, "volume_mm3": volume, "mass_g": 1.0})
        return self.a.commit("правка", summarizer)

    def test_commit_without_summary_drops_the_old_one(self):
        self.commit_with(b"v1", 100.0)
        commit = self.commit_with(b"v2", None)
        self.assertIsNone(view.stored_summary(self.a, commit, "Втулка.m3d"))
        self.assertFalse((self.a.folder / ".mkga/summaries/Втулка.m3d.json").exists())
        self.assertEqual(self.a.status().paths, [])
        item = view.commit_items(self.a, commit)[0]
        self.assertNotIn("Различий нет", view.summary_text(self.a, item))

    def test_summary_of_other_bytes_is_ignored(self):
        first = self.commit_with(b"v1", 100.0)
        self.assertEqual(view.stored_summary(self.a, first, "Втулка.m3d")["volume_mm3"], 100.0)
        self.write(self.a, "Втулка.m3d", b"changed by another git client")
        self.a._run("commit", "-q", "-m", "чужой клиент", "--", "Втулка.m3d")
        self.assertIsNone(view.stored_summary(self.a, "HEAD", "Втулка.m3d"))


@requires_git
class UndoneHistoryTests(SyncCase):
    def setUp(self):
        super().setUp()
        self.b = self.clone_b()
        self.sb = Sync(self.b)
        self.write(self.a, "Крышка.m3d", b"colleague part")
        self.write(self.a, "Втулка.m3d", b"colleague change")
        self.a.commit("коллега")
        self.sa.push()

    def server_files(self) -> bytes:
        return self.a._run("ls-remote", str(self.server))

    def test_undone_pull_returns_history_too(self):
        old = self.b._head()
        result = self.sb.pull(self.store)
        self.assertEqual(result.kind, FAST_FORWARD)
        self.assertTrue(self.store.undo(result.session_id).ok)
        self.assertEqual(self.b.status().paths, [])
        self.assertEqual(self.b._head(), old)
        with self.assertRaisesRegex(VcsError, "нечего фиксировать"):
            self.b.commit("после отмены")
        again = self.sb.pull(self.store)
        self.assertEqual(again.kind, FAST_FORWARD)
        self.assertEqual((self.b.folder / "Крышка.m3d").read_bytes(), b"colleague part")

    def test_push_after_undone_pull_and_own_work_cannot_remove_colleagues_work(self):
        result = self.sb.pull(self.store)
        self.store.undo(result.session_id)
        self.write(self.b, "Своя.m3d", b"mine")
        self.b.commit("моя")
        server = self.server_files()
        with self.assertRaises(RejectedError):
            self.sb.push()
        self.assertEqual(self.server_files(), server)

    def test_own_commit_before_undo_is_kept_and_commit_warns_once(self):
        result = self.sb.pull(self.store)
        self.write(self.b, "Своя.m3d", b"mine")
        self.b.commit("моя")
        head = self.b._head()
        self.store.undo(result.session_id)
        self.assertIn("Крышка.m3d", self.b.status().deleted)
        with self.assertRaisesRegex(VcsError, "Крышка.m3d"):
            self.b.commit("не глядя")
        self.assertEqual(self.b._head(), head)
        self.b.commit("удаляю намеренно")
        self.assertNotEqual(self.b._head(), head)

    def test_restoring_the_received_files_clears_the_warning(self):
        result = self.sb.pull(self.store)
        self.write(self.b, "Своя.m3d", b"mine")
        self.b.commit("моя")
        self.store.undo(result.session_id)
        for name in ("Крышка.m3d", "Втулка.m3d"):
            with self.store.begin("versions", f"вернуть {name}") as session:
                self.b.restore(name, "HEAD", session=session)
        self.write(self.b, "Своя.m3d", b"mine 2")
        self.b.commit("дальше работаю")

    def conflict(self):
        self.write(self.b, "Втулка.m3d", b"my change")
        self.b.commit("моя втулка")
        mine = self.b._head()
        result = self.sb.pull(self.store)
        self.assertEqual(result.kind, CONFLICTS)
        return mine, result

    def test_undone_conflict_pull_leaves_no_merge(self):
        mine, result = self.conflict()
        self.assertTrue(self.store.undo(result.session_id).ok)
        self.assertEqual(self.b.status().paths, [])
        self.assertFalse(self.sb.merging())
        self.assertEqual(self.b._head(), mine)
        self.assertEqual(self.sb.pull(self.store).kind, CONFLICTS)

    def test_undone_choice_and_pull(self):
        mine, result = self.conflict()
        self.sb.resolve_conflicts({"Втулка.m3d": THEIRS}, self.store)
        choice = self.store.sessions()[0].id
        self.assertTrue(self.store.undo(choice).ok)
        self.b.status()
        self.assertEqual(self.b._head(), mine)
        self.assertTrue(self.store.undo(result.session_id).ok)
        self.assertEqual(self.b.status().paths, [])
        self.assertEqual((self.b.folder / "Втулка.m3d").read_bytes(), b"my change")
        self.assertFalse((self.b.folder / "Крышка.m3d").exists())

    def test_undone_branch_switch_returns_to_the_branch(self):
        self.sb.create_branch("proba")
        self.write(self.b, "Втулка.m3d", b"branch version")
        self.b.commit("ветка")
        result = self.sb.switch_branch("main", self.store)
        self.assertTrue(self.store.undo(result.session_id).ok)
        self.assertEqual(self.b.status().paths, [])
        self.assertEqual(self.b._branch(), "proba")


if __name__ == "__main__":
    unittest.main()
