"""Shared low-level filesystem durability and thread helpers (fixture)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio


def fsync_dir(path: Path | str) -> None:
    try:
        dir_fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def atomic_write_text(path: Path | str, text: str, mode: int = 0o600, *, fsync: bool = True) -> None:
    """Atomically write ``text`` to ``path`` at ``mode`` perms."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass

    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        os.replace(tmp, path)
        if fsync:
            fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def to_daemon_thread(func: Any, *args: Any) -> asyncio.Future[Any]:
    """Run blocking ``func(*args)`` in a DAEMON thread; return an awaitable Future."""
    import asyncio
    import threading

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Any] = loop.create_future()

    def _deliver(result: Any, exc: BaseException | None) -> None:
        if fut.cancelled() or fut.done():
            return
        if exc is not None:
            fut.set_exception(exc)
        else:
            fut.set_result(result)

    def _runner() -> None:
        try:
            result, exc = func(*args), None
        except BaseException as err:
            result, exc = None, err
        if fut.cancelled() or fut.done() or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(_deliver, result, exc)
        except RuntimeError:
            pass

    threading.Thread(target=_runner, name="tallybar-worker", daemon=True).start()
    return fut
