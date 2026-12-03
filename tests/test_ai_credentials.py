"""Тесты хранилища ключей API (mkga/ai/credentials.py).

Проверяем контракт KeyStore на памяти, отсутствие ключа в текстах ошибок и ``repr``,
а в Windows — настоящий оборот «запись/чтение/удаление» в Диспетчере учётных данных
с уникальным префиксом ``MKGA-test-<uuid>/`` и обязательной уборкой за собой.
"""

from __future__ import annotations

import os
import threading
import unittest
import uuid

from mkga.ai.credentials import (
    KeyStore,
    KeyStoreError,
    MemoryKeyStore,
    WindowsKeyStore,
    default_store,
)


def _new_key() -> str:
    return "sk-" + uuid.uuid4().hex


class MemoryKeyStoreTest(unittest.TestCase):
    """Контракт хранилища на памяти процесса."""

    BAD_NAMES = ["", "   ", "\t", "a\nb", "a\x00b", "a" * 101, None, 5, b"DeepSeek"]

    def setUp(self) -> None:
        self.store = MemoryKeyStore()

    # --- имена ---------------------------------------------------------------------------
    def test_target_name(self) -> None:
        self.assertEqual(self.store.prefix, "MKGA/")
        self.assertEqual(self.store._target("DeepSeek"), "MKGA/DeepSeek")

    def test_bad_names_rejected(self) -> None:
        for name in self.BAD_NAMES:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.store.get(name)
                with self.assertRaises(ValueError):
                    self.store.set(name, _new_key())
                with self.assertRaises(ValueError):
                    self.store.delete(name)
                with self.assertRaises(ValueError):
                    self.store.has(name)
        # ровно 100 символов — ещё можно
        name = "п" * 100
        self.store.set(name, "k")
        self.assertEqual(self.store.get(name), "k")

    # --- оборот --------------------------------------------------------------------------
    def test_set_get_has_delete(self) -> None:
        key = _new_key()
        self.assertIsNone(self.store.get("DeepSeek"))
        self.assertFalse(self.store.has("DeepSeek"))

        self.store.set("DeepSeek", key)
        self.assertTrue(self.store.has("DeepSeek"))
        self.assertEqual(self.store.get("DeepSeek"), key)
        self.assertIsNone(self.store.get("Other"))

        # перезапись
        other = _new_key()
        self.store.set("DeepSeek", other)
        self.assertEqual(self.store.get("DeepSeek"), other)

        self.assertTrue(self.store.delete("DeepSeek"))
        self.assertFalse(self.store.delete("DeepSeek"))
        self.assertIsNone(self.store.get("DeepSeek"))
        self.assertFalse(self.store.has("DeepSeek"))

    def test_empty_key_deletes(self) -> None:
        self.store.set("DeepSeek", _new_key())
        self.store.set("DeepSeek", "")
        self.assertFalse(self.store.has("DeepSeek"))
        self.assertIsNone(self.store.get("DeepSeek"))
        # повторное удаление пустым ключом — без ошибки
        self.store.set("DeepSeek", "")
        self.assertFalse(self.store.has("DeepSeek"))

    def test_unicode_key(self) -> None:
        key = "ключ-🔑-ünïcode"
        self.store.set("P", key)
        self.assertEqual(self.store.get("P"), key)

    def test_provider_name_is_trimmed(self) -> None:
        key = _new_key()
        self.store.set("  DeepSeek  ", key)
        self.assertEqual(self.store.get("DeepSeek"), key)
        self.assertTrue(self.store.has(" DeepSeek "))

    def test_too_long_key(self) -> None:
        limit = KeyStore.MAX_BLOB
        self.assertEqual(limit, 2560)
        # ровно предел — можно
        exact = "k" * limit
        self.store.set("P", exact)
        self.assertEqual(self.store.get("P"), exact)
        # на байт больше — понятная ошибка без ключа
        too_long = "k" * (limit + 1)
        with self.assertRaises(KeyStoreError) as ctx:
            self.store.set("P", too_long)
        self.assertNotIn(too_long, str(ctx.exception))
        self.assertNotIn(too_long, repr(ctx.exception))
        self.assertEqual(self.store.get("P"), exact)

    def test_set_non_str_key(self) -> None:
        with self.assertRaises(ValueError):
            self.store.set("DeepSeek", b"sk-123")  # type: ignore[arg-type]

    # --- секрет не утекает ----------------------------------------------------------------
    def test_repr_hides_key(self) -> None:
        key = _new_key()
        self.store.set("DeepSeek", key)
        text = repr(self.store)
        self.assertNotIn(key, text)
        self.assertNotIn("sk-", text)

    def test_get_error_without_key(self) -> None:
        store = _BrokenReadStore()
        with self.assertRaises(KeyStoreError) as ctx:
            store.get("DeepSeek")
        self.assertNotIn("sk-", str(ctx.exception))

    def test_write_error_hides_key(self) -> None:
        """Сломанное хранилище подставляет ключ в текст ошибки — наружу он не выходит."""
        key = _new_key()
        for store in (_LeakyOsErrorStore(), _LeakyKeyStoreErrorStore()):
            with self.subTest(store=type(store).__name__):
                with self.assertRaises(KeyStoreError) as ctx:
                    store.set("DeepSeek", key)
                message = str(ctx.exception)
                self.assertNotIn(key, message)
                self.assertNotIn(key, repr(ctx.exception))
                self.assertNotIn(key, " ".join(str(a) for a in ctx.exception.args))
                self.assertIsNone(ctx.exception.__cause__)
                self.assertTrue(message.strip())

    # --- потоки ---------------------------------------------------------------------------
    def test_threads(self) -> None:
        errors: list[BaseException] = []

        def worker(number: int) -> None:
            try:
                for step in range(40):
                    name = f"P{number}"
                    value = f"key-{number}-{step}"
                    self.store.set(name, value)
                    self.assertEqual(self.store.get(name), value)
            except BaseException as exc:  # noqa: BLE001 - собираем и проверяем в основном потоке
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        for number in range(4):
            self.assertEqual(self.store.get(f"P{number}"), f"key-{number}-39")

    def test_clear(self) -> None:
        self.store.set("A", "k1")
        self.store.set("B", "k2")
        self.store.clear()
        self.assertFalse(self.store.has("A"))
        self.assertFalse(self.store.has("B"))


class _BrokenReadStore(MemoryKeyStore):
    """Хранилище, у которого сломалось чтение."""

    def _read(self, target: str) -> bytes | None:
        raise OSError("Диспетчер учётных данных недоступен")


class _LeakyOsErrorStore(MemoryKeyStore):
    """Сломанная запись: ключ попадает в текст OSError."""

    def _write(self, target: str, data: bytes) -> None:
        raise OSError(13, f"Отказано в доступе при записи {data.decode('utf-8')}")


class _LeakyKeyStoreErrorStore(MemoryKeyStore):
    """Сломанная запись: ключ попадает в текст KeyStoreError."""

    def _write(self, target: str, data: bytes) -> None:
        raise KeyStoreError(f"сбой записи ключа {data.decode('utf-8')}")


class DefaultStoreTest(unittest.TestCase):
    """Хранилище процесса — синглтон, в Windows настоящее."""

    def test_singleton(self) -> None:
        first = default_store()
        self.assertIs(first, default_store())
        if os.name == "nt":
            self.assertIsInstance(first, WindowsKeyStore)
        else:
            self.assertIsInstance(first, MemoryKeyStore)
        self.assertNotIn("sk-", repr(first))


@unittest.skipUnless(os.name == "nt", "Диспетчер учётных данных Windows есть только в Windows")
class WindowsKeyStoreTest(unittest.TestCase):
    """Настоящая запись в Диспетчере учётных данных с уникальным префиксом и уборкой."""

    def setUp(self) -> None:
        self.store = WindowsKeyStore(prefix=f"MKGA-test-{uuid.uuid4()}/")
        self.providers: list[str] = []

    def tearDown(self) -> None:
        # удаляем даже если тест упал
        for provider in self.providers:
            try:
                self.store.delete(provider)
            except KeyStoreError:
                pass

    def _remember(self, provider: str) -> str:
        self.providers.append(provider)
        return provider

    def test_round_trip(self) -> None:
        provider = self._remember("Пробный")
        key = _new_key()

        self.assertIsNone(self.store.get(provider))
        self.assertFalse(self.store.has(provider))
        self.assertFalse(self.store.delete(provider))

        self.store.set(provider, key)
        self.assertTrue(self.store.has(provider))
        self.assertEqual(self.store.get(provider), key)

        # другая копия хранилища с тем же префиксом видит ту же запись
        second = WindowsKeyStore(prefix=self.store.prefix)
        self.assertEqual(second.get(provider), key)

        # перезапись
        other = _new_key()
        self.store.set(provider, other)
        self.assertEqual(self.store.get(provider), other)

        self.assertTrue(self.store.delete(provider))
        self.assertFalse(self.store.delete(provider))
        self.assertIsNone(self.store.get(provider))
        self.assertFalse(self.store.has(provider))

    def test_empty_key_deletes(self) -> None:
        provider = self._remember("Пустой")
        self.store.set(provider, _new_key())
        self.assertTrue(self.store.has(provider))
        self.store.set(provider, "")
        self.assertFalse(self.store.has(provider))

    def test_unicode_key(self) -> None:
        provider = self._remember("Юникод")
        key = "ключ-🔑-ünïcode"
        self.store.set(provider, key)
        self.assertEqual(self.store.get(provider), key)

    def test_too_long_key_not_written(self) -> None:
        provider = self._remember("Длинный")
        too_long = "k" * (KeyStore.MAX_BLOB + 1)
        with self.assertRaises(KeyStoreError) as ctx:
            self.store.set(provider, too_long)
        self.assertNotIn(too_long, str(ctx.exception))
        self.assertFalse(self.store.has(provider))

    def test_repr_hides_key(self) -> None:
        provider = self._remember("Репр")
        key = _new_key()
        self.store.set(provider, key)
        self.assertNotIn(key, repr(self.store))
        self.assertNotIn(key, repr(WindowsKeyStore(prefix=self.store.prefix)))

    def test_bad_names_rejected(self) -> None:
        for name in ["", "   ", "a\nb", None]:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.store.get(name)
                withself = None  # noqa: F841 - намеренно ничего


if __name__ == "__main__":
    unittest.main()
