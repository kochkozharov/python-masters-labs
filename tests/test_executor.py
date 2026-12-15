import asyncio
import unittest

from lab_review.executor import Executor, QueueFull


class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_jobs_limit_three(self):
        started = asyncio.Queue()
        release = asyncio.Semaphore(0)

        async def analyze(number):
            started.put_nowait(number)
            await release.acquire()
            return number

        async with Executor(3, 20) as executor:
            jobs = [executor.submit(str(i), lambda i=i: analyze(i), 5) for i in range(20)]
            seen = set()
            for batch in (3, 3, 3, 3, 3, 3, 2):
                for _ in range(batch):
                    seen.add(await asyncio.wait_for(started.get(), 1))
                self.assertTrue(started.empty())
                self.assertLessEqual(len(executor.running), 3)
                for _ in range(batch):
                    release.release()
            results = await asyncio.gather(*jobs)
        self.assertEqual(seen, set(range(20)))
        self.assertEqual([result.value for result in results], list(range(20)))
        self.assertFalse(executor.running)

    async def test_full_queue_and_cancel(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def block():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async with Executor(1, 1) as executor:
            running = executor.submit("running", block, 5)
            await asyncio.wait_for(started.wait(), 1)
            queued = executor.submit("queued", block, 5)
            with self.assertRaises(QueueFull):
                executor.submit("extra", block, 5)
            self.assertTrue(executor.cancel("queued"))
            self.assertEqual((await queued).status, "cancelled")
            self.assertTrue(executor.cancel("running"))
            self.assertEqual((await running).status, "cancelled")
        self.assertTrue(stopped.is_set())

    async def test_timeout_and_error_do_not_drop_success(self):
        stopped = asyncio.Event()

        async def block():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def fail():
            raise ValueError("ошибка адаптера")

        async def success():
            return 42

        async with Executor(2, 3) as executor:
            jobs = [
                executor.submit("timeout", block, .05),
                executor.submit("fail", fail, 1),
                executor.submit("success", success, 1),
            ]
            timeout, failure, valid = await asyncio.gather(*jobs)
        self.assertTrue(stopped.is_set())
        self.assertEqual(timeout.error_code, "timeout")
        self.assertEqual(failure.error_code, "analyzer_error")
        self.assertEqual(valid.value, 42)


def child_wait():
    import time

    time.sleep(20)


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_reaps_child(self):
        import multiprocessing

        from lab_review.process import run_process

        before = {child.pid for child in multiprocessing.active_children()}
        async with Executor(1, 1) as executor:
            job = executor.submit("subprocess", lambda: run_process(child_wait), .1)
            self.assertEqual((await job).error_code, "timeout")
        self.assertEqual({child.pid for child in multiprocessing.active_children()}, before)
