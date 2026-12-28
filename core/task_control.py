from __future__ import annotations

"""Task-scoped cancellation and bounded concurrency for GUI background jobs."""

from dataclasses import dataclass, field
from datetime import datetime
import queue
import threading
import time
import uuid


DEFAULT_GLOBAL_TASK_CONCURRENCY = 32


class TaskCancelledError(RuntimeError):
    status = "已停止"

    def __init__(self, message: str = "任务已手动停止") -> None:
        super().__init__(message)


def check_task_cancelled(stop_event) -> None:
    if stop_event is not None and stop_event.is_set():
        raise TaskCancelledError()


def wait_for_task(stop_event, seconds: float) -> None:
    """Wait between attempts, waking immediately when this task is cancelled."""
    check_task_cancelled(stop_event)
    if stop_event is None:
        time.sleep(seconds)
    elif stop_event.wait(seconds):
        raise TaskCancelledError()
    check_task_cancelled(stop_event)


def run_cancellable(callback, stop_event):
    """Cancel waiting for bounded, pure network IO; never pass Playwright calls.

    An in-flight socket request keeps its original timeout in a daemon thread.
    Its result is discarded after cancellation and cannot resume the task.
    """
    check_task_cancelled(stop_event)
    if stop_event is None:
        return callback()
    results = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            result = callback()
        except BaseException as exc:
            results.put((False, exc))
        else:
            results.put((True, result))

    threading.Thread(target=run, daemon=True).start()
    while True:
        check_task_cancelled(stop_event)
        try:
            succeeded, result = results.get(timeout=0.1)
        except queue.Empty:
            continue
        check_task_cancelled(stop_event)
        if succeeded:
            return result
        raise result


class TaskAlreadyRunningError(RuntimeError):
    pass


@dataclass
class TaskContext:
    job_id: str
    kind: str
    cancel_event: threading.Event
    worker_limit: int
    state: str = "running"
    started_at: str = field(default_factory=lambda: datetime.now().astimezone().isoformat(timespec="seconds"))
    finished_at: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def cancel(self) -> bool:
        with self._lock:
            if self.state == "finished":
                return False
            self.state = "cancelling"
            self.cancel_event.set()
            return True

    def finish(self) -> bool:
        with self._lock:
            if self.state == "finished":
                return False
            self.state = "finished"
            self.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
            return True

    def parallelism(self, *, requested: int | None = None, weight: int = 1) -> int:
        unit_weight = max(1, int(weight or 1))
        capacity = max(1, self.worker_limit // unit_weight)
        if requested is None:
            return capacity
        return max(1, min(capacity, int(requested or 1)))


class TaskManager:
    def __init__(self, global_limit: int = DEFAULT_GLOBAL_TASK_CONCURRENCY) -> None:
        self.global_limit = max(1, int(global_limit or 1))
        self._active: TaskContext | None = None
        self._lock = threading.RLock()

    @property
    def active(self) -> TaskContext | None:
        with self._lock:
            return self._active

    def begin(self, kind: str, requested_concurrency: int = 1) -> TaskContext:
        with self._lock:
            if self._active is not None and self._active.state != "finished":
                raise TaskAlreadyRunningError(
                    f"task {self._active.kind} ({self._active.job_id}) is still {self._active.state}"
                )
            worker_limit = min(self.global_limit, max(1, int(requested_concurrency or 1)))
            context = TaskContext(
                job_id=uuid.uuid4().hex[:12],
                kind=str(kind or "background"),
                cancel_event=threading.Event(),
                worker_limit=worker_limit,
            )
            self._active = context
            return context

    def cancel_active(self) -> TaskContext | None:
        with self._lock:
            context = self._active
        if context is not None:
            context.cancel()
        return context

    def finish(self, job_id: str = "") -> TaskContext | None:
        with self._lock:
            context = self._active
            if context is None or (job_id and context.job_id != job_id):
                return None
            context.finish()
            self._active = None
            return context
