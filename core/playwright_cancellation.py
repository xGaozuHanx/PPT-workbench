"""Interrupt synchronous Playwright waits on the owning event loop."""

from __future__ import annotations

import threading


class BrowserCancellation:
    """Bridge a task's threading.Event to its own browser connection.

    Playwright's synchronous API cannot be called from the monitoring thread.
    Only scheduling crosses threads; the asynchronous close runs on Playwright's
    existing event loop, including while sync goto/request calls are waiting.
    The private implementation access is isolated here and covered by a local
    browser integration test.
    """

    def __init__(self, context, browser, stop_event) -> None:
        self.context = context
        self.browser = browser
        self._done = threading.Event()
        self._context_impl = context._impl_obj
        self._browser_impl = browser._impl_obj
        self._loop = self._browser_impl._loop
        self._stop_event = stop_event
        threading.Thread(target=self._watch, daemon=True).start()

    def disarm(self) -> None:
        self._done.set()

    def _watch(self) -> None:
        while not self._done.wait(0.1):
            if self._stop_event.is_set():
                try:
                    self._loop.call_soon_threadsafe(self._schedule_close)
                except RuntimeError:
                    pass  # The owner has already stopped Playwright.
                return

    def _schedule_close(self) -> None:
        if self._done.is_set():
            return
        self._done.set()
        self._loop.create_task(self._close())

    async def _close(self) -> None:
        try:
            await self._context_impl.close(reason="任务已手动停止")
        except Exception:
            pass
        try:
            await self._browser_impl.close(reason="任务已手动停止")
        except Exception:
            pass
