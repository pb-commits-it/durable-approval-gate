"""The kill-test harness's teardown, on any system: no BaseException may escape it into pytest."""

from __future__ import annotations

import asyncio

import pytest

from tests.killtest.teardown import stop_all


class Stub:
    def __init__(self, error: BaseException | None = None) -> None:
        self._conn: object | None = object()
        self.error = error
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True
        if self.error is not None:
            raise self.error
        self._conn = None

    def close(self) -> None:
        self._conn = None


async def test_a_cancelled_error_from_stop_is_this_tests_error_and_the_rest_still_stop() -> None:
    broken, failing, fine, closed = Stub(asyncio.CancelledError()), Stub(RuntimeError("x")), Stub(), Stub()
    closed._conn = None
    errors = await stop_all([broken, failing, fine, closed])
    assert errors == ["teardown: CancelledError from stop(): CancelledError()", "teardown: RuntimeError: x"]
    assert broken.stopped and failing.stopped and fine.stopped and not closed.stopped
    assert broken._conn is None and failing._conn is None  # closed even though stop() failed


async def test_cancelling_the_teardown_itself_is_passed_on() -> None:
    started = asyncio.Event()

    class Slow(Stub):
        async def stop(self) -> None:
            started.set()
            await asyncio.sleep(3600)

    task = asyncio.create_task(stop_all([Slow()]))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
