import threading
import unittest

from core.task_control import TaskAlreadyRunningError, TaskManager


class TaskControlTests(unittest.TestCase):
    def test_cancelled_task_event_is_not_reused_by_next_task(self):
        manager = TaskManager(global_limit=8)
        first = manager.begin("registration", 4)
        manager.cancel_active()
        self.assertTrue(first.cancel_event.is_set())
        self.assertEqual(first.state, "cancelling")

        manager.finish(first.job_id)
        second = manager.begin("paylink", 8)

        self.assertIsNot(first.cancel_event, second.cancel_event)
        self.assertFalse(second.cancel_event.is_set())

    def test_rejects_replacement_until_cancelled_task_finishes(self):
        manager = TaskManager(global_limit=8)
        manager.begin("registration", 4)
        manager.cancel_active()

        with self.assertRaises(TaskAlreadyRunningError):
            manager.begin("paylink", 4)

    def test_stale_done_cannot_finish_new_task(self):
        manager = TaskManager(global_limit=8)
        first = manager.begin("registration", 4)
        manager.finish(first.job_id)
        second = manager.begin("paylink", 4)

        self.assertIsNone(manager.finish(first.job_id))
        self.assertIs(manager.active, second)

    def test_parallelism_respects_global_limit_and_weight(self):
        manager = TaskManager(global_limit=32)
        context = manager.begin("paylink", 100)

        self.assertEqual(context.worker_limit, 32)
        self.assertEqual(context.parallelism(requested=100), 32)
        self.assertEqual(context.parallelism(requested=100, weight=4), 8)

    def test_context_cancel_is_thread_safe(self):
        manager = TaskManager(global_limit=4)
        context = manager.begin("registration", 4)
        threads = [threading.Thread(target=context.cancel) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertTrue(context.cancel_event.is_set())
        self.assertEqual(context.state, "cancelling")


if __name__ == "__main__":
    unittest.main()
