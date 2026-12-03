"""Тесты истории разговоров (mkga/ai/history.py, задача A09)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkga.ai import history
from mkga.ai.history import Conversation, HistoryError, HistoryStore, auto_title
from mkga.ai.messages import Usage, user_text


class HistoryTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.folder = self.root / "conversations"
        self.store = HistoryStore(self.folder)

    def tearDown(self):
        self._tmp.cleanup()


class SaveLoadTest(HistoryTestBase):
    def test_new_is_not_saved(self):
        conv = self.store.new(provider="DeepSeek", model="deepseek-v4-flash")
        self.assertTrue(conv.id)
        self.assertEqual(conv.provider, "DeepSeek")
        self.assertFalse((self.folder / f"{conv.id}.json").exists())

    def test_save_list_load(self):
        conv = self.store.new(provider="DeepSeek", model="deepseek-v4-flash")
        conv.title = "Деталь"
        conv.messages = [user_text("сделай втулку"), {"role": "assistant",
                                                      "content": [{"type": "text", "text": "Готово"}]}]
        conv.usage = Usage(100, 20, 5)
        conv.last_input_tokens = 120
        self.store.save(conv)

        path = self.folder / f"{conv.id}.json"
        self.assertTrue(path.is_file())
        self.assertEqual([p.name for p in self.folder.iterdir() if p.name.endswith(".tmp")], [])

        loaded = self.store.load(conv.id)
        self.assertEqual(loaded.id, conv.id)
        self.assertEqual(loaded.title, "Деталь")
        self.assertEqual(loaded.provider, "DeepSeek")
        self.assertEqual(loaded.model, "deepseek-v4-flash")
        self.assertEqual(loaded.usage.input_tokens, 100)
        self.assertEqual(loaded.usage.output_tokens, 20)
        self.assertEqual(loaded.usage.cache_read_tokens, 5)
        self.assertEqual(loaded.last_input_tokens, 120)
        self.assertEqual([m["role"] for m in loaded.messages], ["user", "assistant"])
        self.assertEqual(loaded.created, conv.created)

        infos = self.store.list()
        self.assertEqual(len(infos), 1)
        self.assertEqual(infos[0].id, conv.id)
        self.assertEqual(infos[0].title, "Деталь")
        self.assertEqual(infos[0].updated, conv.updated)

    def test_save_updates_updated(self):
        conv = self.store.new()
        with mock.patch.object(history, "_now", return_value="2024-01-01T10:00:00"):
            self.store.save(conv)
        first = self.store.load(conv.id).updated
        with mock.patch.object(history, "_now", return_value="2024-01-02T10:00:00"):
            self.store.save(conv)
        self.assertNotEqual(first, self.store.load(conv.id).updated)

    def test_list_title_from_first_message(self):
        conv = self.store.new()
        conv.messages = [user_text("  Сделай   валик 50 мм \nвторая строка")]
        self.store.save(conv)
        self.assertEqual(self.store.list()[0].title, "Сделай валик 50 мм")

    def test_rename_keeps_updated(self):
        conv = self.store.new()
        conv.title = "Старое"
        self.store.save(conv)
        before = self.store.load(conv.id).updated

        self.store.set_title(conv.id, "  Новое   имя ")
        after = self.store.load(conv.id)
        self.assertEqual(after.title, "Новое имя")
        self.assertEqual(after.updated, before)
        self.assertEqual(self.store.list()[0].title, "Новое имя")

    def test_delete_goes_to_recycle_bin(self):
        conv = self.store.new()
        conv.title = "Удаляемый"
        self.store.save(conv)
        path = self.folder / f"{conv.id}.json"
        recorded: list[Path] = []

        def fake_recycle(p):
            recorded.append(Path(p))
            Path(p).unlink()

        with mock.patch.object(history, "move_to_recycle_bin", fake_recycle):
            self.store.delete(conv.id)

        self.assertEqual(recorded, [path])
        self.assertFalse(path.exists())
        self.assertEqual(self.store.list(), [])

    def test_delete_missing_is_silent(self):
        with mock.patch.object(history, "move_to_recycle_bin") as fake:
            self.store.delete("20200101-000000-abcdef")
        fake.assert_not_called()


class BrokenFilesTest(HistoryTestBase):
    def test_broken_json_skipped_in_list_and_load_raises(self):
        good = self.store.new()
        good.title = "Живой"
        self.store.save(good)

        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "20240101-000000-badbad.json").write_text("{это не json", encoding="utf-8")
        (self.folder / "20240102-000000-list00.json").write_text("[]", encoding="utf-8")

        infos = self.store.list()
        self.assertEqual([i.id for i in infos], [good.id])
        with self.assertRaises(HistoryError):
            self.store.load("20240101-000000-badbad")

    def test_load_missing_raises(self):
        with self.assertRaises(HistoryError):
            self.store.load("20200101-000000-abcdef")

    def test_load_bad_id_raises(self):
        with self.assertRaises(HistoryError):
            self.store.load("../секрет")


class OrderTest(HistoryTestBase):
    def test_newest_first(self):
        first, second, third = self.store.new(), self.store.new(), self.store.new()
        stamps = ["2024-05-01T10:00:00", "2024-05-02T10:00:00", "2024-05-03T10:00:00"]
        with mock.patch.object(history, "_now", side_effect=stamps):
            for conv in (first, second, third):
                self.store.save(conv)
        self.assertEqual([i.id for i in self.store.list()], [third.id, second.id, first.id])


class AutoTitleTest(unittest.TestCase):
    def test_cases(self):
        self.assertEqual(auto_title(""), "")
        self.assertEqual(auto_title("   \n  \n"), "")
        self.assertEqual(auto_title("Привет"), "Привет")
        self.assertEqual(auto_title("  первая   строка \nвторая строка"), "первая строка")
        self.assertEqual(auto_title("\n\n  \nтекст после пустых строк"), "текст после пустых строк")
        self.assertEqual(auto_title("а" * 100), "а" * 60 + "…")
        self.assertEqual(len(auto_title("а" * 100)), 61)


class LargeFileTest(HistoryTestBase):
    def test_oldest_images_dropped_above_limit(self):
        conv = self.store.new()
        big_old = "A" * 2000
        big_new = "B" * 2000
        conv.messages = [
            {"role": "user", "content": [{"type": "text", "text": "старое"},
                                         {"type": "image", "mime": "image/png", "data": big_old}]},
            {"role": "user", "content": [{"type": "text", "text": "новое"},
                                         {"type": "image", "mime": "image/png", "data": big_new}]},
        ]
        with mock.patch.object(history, "MAX_FILE_BYTES", 3000):
            self.store.save(conv)

        path = self.folder / f"{conv.id}.json"
        text = path.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), 3000)
        self.assertIn("[картинка не сохранена]", text)
        self.assertNotIn(big_old, text)
        self.assertIn(big_new, text)
        # в памяти разговора картинки остаются нетронутыми
        self.assertEqual(conv.messages[0]["content"][1]["type"], "image")

        loaded = self.store.load(conv.id)
        self.assertEqual(loaded.messages[0]["content"][1], {"type": "text", "text": "[картинка не сохранена]"})

    def test_small_file_keeps_images(self):
        conv = self.store.new()
        conv.messages = [{"role": "user", "content": [{"type": "image", "mime": "image/png", "data": "QUJD"}]}]
        self.store.save(conv)
        text = (self.folder / f"{conv.id}.json").read_text(encoding="utf-8")
        self.assertIn("QUJD", text)
        self.assertNotIn("[картинка не сохранена]", text)


class NoApiKeyTest(HistoryTestBase):
    def test_api_key_never_reaches_conversation_file(self):
        fake_key = "sk-test-DEADBEEF-never-leak"
        # Провайдер с ключом лежит в папке данных, а не в разговоре (ключ вообще хранится в Credential Manager).
        (self.root / "providers.json").write_text(
            json.dumps({"schema": 1, "active": "DeepSeek",
                        "providers": [{"name": "DeepSeek", "kind": "openai_compatible",
                                       "model": "deepseek-v4-flash", "api_key": fake_key}]},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        conv = Conversation(id=history.new_id(), title="Тест", created="2024-01-01T10:00:00",
                            updated="2024-01-01T10:00:00", provider="DeepSeek",
                            model="deepseek-v4-flash",
                            messages=[user_text("покажи расход токенов")], usage=Usage(10, 2))
        self.store.save(conv)

        raw = (self.folder / f"{conv.id}.json").read_text(encoding="utf-8")
        self.assertNotIn(fake_key, raw)
        self.assertNotIn("sk-", raw)
        self.assertNotIn("api_key", raw)


if __name__ == "__main__":
    unittest.main()


