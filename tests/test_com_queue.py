"""Общий COM-поток хаба (mkga/com_thread.py): фейки, без pywin32 и без дисплея."""

from __future__ import annotations

import threading
import time
import unittest
from concurrent import futures

import mkga.com_thread as com_module
from mkga.com_thread import ComProxy, SharedComThread, Watchdog, get_com_thread
from mkga.core.fake import FakeDocument, make_fake_kompas


def wait_until(predicate, timeout: float = 2.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("условие не выполнилось за отведённое время")


class SharedComThreadTests(unittest.TestCase):
    def setUp(self):
        self.com = SharedComThread()
        self.addCleanup(self.com.shutdown)

    def test_submit_result_exception_and_same_thread(self):
        main_id = threading.get_ident()
        thread_ids = []

        def first():
            thread_ids.append(threading.get_ident())
            return 4

        self.assertEqual(self.com.submit(first, owner="a").result(timeout=2), 4)
        with self.assertRaises(ZeroDivisionError):
            self.com.submit(lambda: 1 / 0, owner="a").result(timeout=2)
        self.assertEqual(self.com.submit(lambda: "после ошибки", owner="a").result(timeout=2),
                         "после ошибки")
        self.assertEqual(len(thread_ids), 1)
        self.assertNotEqual(thread_ids[0], main_id)

    def test_kompas_factory_called_once_on_com_thread(self):
        fake = object()
        calls = []

        def factory():
            calls.append(threading.get_ident())
            return fake

        com = SharedComThread(kompas_factory=factory)
        self.addCleanup(com.shutdown)

        def twice():
            return com.kompas() is fake, com.kompas() is fake

        self.assertEqual(com.call(twice, "tab"), (True, True))
        self.assertEqual(calls, [com.call(threading.get_ident, "tab")])
        with self.assertRaises(RuntimeError):
            com.kompas()  # из главного потока напрямую нельзя

    def test_fake_kompas_is_used_inside_com_thread(self):
        com = SharedComThread(
            kompas_factory=lambda: make_fake_kompas(documents=[FakeDocument("Деталь.m3d")]))
        self.addCleanup(com.shutdown)
        self.assertEqual(com.call(lambda: com.kompas().version, "tab"), (24, 0, 3, 0))
        self.assertEqual(com.call(lambda: com.kompas().active_document.Name, "tab"), "Деталь.m3d")

    def test_call_from_com_thread_runs_directly(self):
        # Если бы call() ставил задачу в очередь из самого COM-потока, этот тест завис бы.
        result = self.com.submit(lambda: self.com.call(lambda: 40 + 2, "tab"), owner="tab")
        self.assertEqual(result.result(timeout=2), 42)

    def test_call_timeout_cancels_not_started_task(self):
        started, release = threading.Event(), threading.Event()
        ran = []

        def blocker():
            started.set()
            release.wait(2)

        running = self.com.submit(blocker, owner="blocker")
        self.assertTrue(started.wait(2))
        try:
            with self.assertRaises(futures.TimeoutError):
                self.com.call(lambda: ran.append("выполнилось"), "tab", timeout=0.05)
        finally:
            release.set()
        running.result(timeout=2)
        self.assertEqual(ran, [])

    def test_cancel_owner_cancels_only_queued_tasks(self):
        started, release = threading.Event(), threading.Event()
        ran = []

        def running():
            started.set()
            release.wait(2)
            ran.append("running")

        running_future = self.com.submit(running, owner="a")
        self.assertTrue(started.wait(2))
        first = self.com.submit(lambda: ran.append("a1"), owner="a")
        second = self.com.submit(lambda: ran.append("a2"), owner="a")
        other = self.com.submit(lambda: ran.append("b"), owner="b")
        self.assertEqual(self.com.busy_owner(), "a")

        self.assertEqual(self.com.cancel_owner("a"), 2)  # выполняемая задача не отменяется
        self.assertTrue(first.cancelled())
        self.assertTrue(second.cancelled())
        self.assertFalse(running_future.cancelled())
        self.assertEqual(self.com.cancel_owner("нет такой"), 0)

        release.set()
        running_future.result(timeout=2)
        other.result(timeout=2)
        self.assertEqual(ran, ["running", "b"])

    def test_busy_owner_is_cleared_before_future_is_done(self):
        started, release = threading.Event(), threading.Event()

        def work():
            started.set()
            release.wait(2)

        future = self.com.submit(work, owner="catalog")
        self.assertTrue(started.wait(2))
        self.assertEqual(self.com.busy_owner(), "catalog")
        release.set()
        future.result(timeout=2)
        self.assertIsNone(self.com.busy_owner())

    def test_shutdown_is_idempotent_and_rejects_new_tasks(self):
        com = SharedComThread()
        queued = com.submit(lambda: 7, owner="a")
        com.shutdown()
        com.shutdown()
        self.assertFalse(com.is_alive())
        self.assertEqual(queued.result(timeout=0), 7)
        with self.assertRaises(RuntimeError):
            com.submit(lambda: None, owner="a")


class SingletonTests(unittest.TestCase):
    def test_get_com_thread_reuses_instance_and_recreates_after_shutdown(self):
        first = get_com_thread()
        self.assertIs(get_com_thread(), first)
        first.shutdown()
        second = get_com_thread()
        try:
            self.assertIsNot(second, first)
            self.assertIs(get_com_thread(), second)
        finally:
            second.shutdown()


class FakeChild:
    def __init__(self, name: str):
        self.Name = name
        self.Value = 42


class FakeRoot:
    """Подставной COM-объект: запоминает потоки, в которых трогали атрибуты и методы."""

    def __init__(self):
        self._title = "корень"
        self.Child = FakeChild("дочерний")
        self.thread_ids: list[int] = []

    @property
    def Title(self):
        self.thread_ids.append(threading.get_ident())
        return self._title

    @Title.setter
    def Title(self, value):
        self.thread_ids.append(threading.get_ident())
        self._title = value

    def Add(self, a, b):
        self.thread_ids.append(threading.get_ident())
        return a + b

    def GetChild(self):
        self.thread_ids.append(threading.get_ident())
        return self.Child

    def Pair(self):
        self.thread_ids.append(threading.get_ident())
        return [1, self.Child]

    def Describe(self, obj):
        self.thread_ids.append(threading.get_ident())
        return obj.Name


class ComProxyTests(unittest.TestCase):
    def setUp(self):
        self.com = SharedComThread()
        self.addCleanup(self.com.shutdown)
        self.root = FakeRoot()
        self.proxy = ComProxy(lambda: self.root, owner="tab", thread=self.com)

    def test_methods_and_properties_run_on_com_thread(self):
        self.assertEqual(self.proxy.Add(2, 3), 5)
        self.assertEqual(self.proxy.Title, "корень")
        self.proxy.Title = "новый"
        self.assertEqual(self.root._title, "новый")
        com_id = self.com.call(threading.get_ident, "tab")
        self.assertEqual(set(self.root.thread_ids), {com_id})

    def test_com_objects_are_wrapped_and_plain_collections_stay_data(self):
        child = self.proxy.GetChild()
        self.assertIsInstance(child, ComProxy)
        self.assertEqual(child.Name, "дочерний")
        self.assertEqual(child.Value, 42)

        pair = self.proxy.Pair()
        self.assertEqual(pair[0], 1)
        self.assertIsInstance(pair[1], ComProxy)
        self.assertEqual(pair[1].Name, "дочерний")

    def test_proxy_argument_is_unwrapped(self):
        child = self.proxy.GetChild()
        self.assertEqual(self.proxy.Describe(child), "дочерний")

    def test_proxy_over_fake_kompas_and_mod_context(self):
        com = SharedComThread(
            kompas_factory=lambda: make_fake_kompas(documents=[FakeDocument("Активна.m3d")]))
        self.addCleanup(com.shutdown)
        proxy = ComProxy(com.kompas, owner="catalog", thread=com)
        self.assertEqual(proxy.version, (24, 0, 3, 0))
        doc = proxy.active_document
        self.assertIsInstance(doc, ComProxy)
        self.assertEqual(doc.Name, "Активна.m3d")


class WatchdogTests(unittest.TestCase):
    def test_reports_stall_once_with_busy_owner_and_rearms_after_ping(self):
        calls = []
        watchdog = Watchdog(threshold=0.08, busy_owner=lambda: "catalog",
                            on_stall=lambda owner: calls.append((owner, threading.get_ident())))
        try:
            watchdog.ping()
            wait_until(lambda: len(calls) == 1)
            self.assertEqual(calls[0][0], "catalog")
            self.assertNotEqual(calls[0][1], threading.get_ident())  # сообщение из фонового потока
            self.assertTrue(watchdog.stalled)

            time.sleep(0.2)
            self.assertEqual(len(calls), 1)  # не повторяем, пока главный поток молчит

            watchdog.ping()
            wait_until(lambda: len(calls) == 2)
            self.assertEqual(calls[1][0], "catalog")
        finally:
            watchdog.stop()

    def test_stall_without_com_work_reports_none(self):
        calls = []
        watchdog = Watchdog(threshold=0.05, busy_owner=lambda: None,
                            on_stall=calls.append)
        try:
            watchdog.ping()
            wait_until(lambda: calls == [None])
        finally:
            watchdog.stop()

    def test_stop_prevents_report(self):
        calls = []
        watchdog = Watchdog(threshold=0.01, busy_owner=lambda: "x", on_stall=calls.append)
        watchdog.stop()
        watchdog.ping()  # после stop() поток не запускается
        time.sleep(0.05)
        self.assertEqual(calls, [])

    def test_default_owner_comes_from_shared_com_thread(self):
        com = SharedComThread()
        old = com_module._shared_thread
        com_module._shared_thread = com
        started, release = threading.Event(), threading.Event()
        calls = []

        def work():
            started.set()
            release.wait(2)

        running = com.submit(work, owner="tab-42")
        self.assertTrue(started.wait(2))
        watchdog = Watchdog(threshold=0.05, on_stall=calls.append)
        try:
            watchdog.ping()
            wait_until(lambda: calls == ["tab-42"])
        finally:
            watchdog.stop()
            release.set()
            running.result(timeout=2)
            com_module._shared_thread = old
            com.shutdown()


if __name__ == "__main__":
    unittest.main()