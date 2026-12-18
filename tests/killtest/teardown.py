"""Stopping the matrix's coordinators at the end of a test without breaking the rest of the session.

pytest's teardown only collects ``Exception``s. A ``CancelledError`` (a ``BaseException``) escaping a fixture's
teardown skips the remaining finalizers, so ``tmp_path`` is never released and every later test in the process gets
the same directory and the same state. So a ``CancelledError`` that comes out of ``stop()`` is recorded as that
test's teardown error, unless this task itself is being cancelled, which is passed on as it should be.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Protocol


class Stoppable(Protocol):
    @property
    def _conn(self) -> object | None: ...

    async def stop(self) -> None: ...

    def close(self) -> None: ...


async def stop_all(coordinators: Iterable[Stoppable]) -> list[str]:
    """Stop each coordinator that is still open; return one line per failure instead of raising."""
    errors: list[str] = []
    for c in coordinators:
        if c._conn is None:
            continue
        try:
            await c.stop()
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            errors.append(f"teardown: CancelledError from stop(): {exc!r}")
        except Exception as exc:
            errors.append(f"teardown: {type(exc).__name__}: {exc}")
        finally:
            if c._conn is not None:
                c.close()  # stop() failed before closing; don't leave the connection open
    return errors
