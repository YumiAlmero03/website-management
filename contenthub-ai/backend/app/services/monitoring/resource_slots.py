"""App-owned process slots for the single-host aaPanel deployment."""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

Resource = Literal["ai", "playwright"]


def _try_lock(path: Path, *, create: bool) -> int | None:
    flags = os.O_RDWR | os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT
    fd = os.open(path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except OSError:
        os.close(fd)
        raise
    return fd


@contextmanager
def resource_slot(root: Path, resource: Resource, limit: int) -> Iterator[bool]:
    directory = root / "runtime"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for index in range(limit):
        fd = _try_lock(directory / f"contenthub-{resource}-{index}.lock", create=True)
        if fd is not None:
            try:
                yield True
            finally:
                os.close(fd)
            return
    yield False


def occupied_slots(root: Path, resource: Resource, limit: int) -> int:
    count = 0
    for index in range(limit):
        try:
            fd = _try_lock(
                root / "runtime" / f"contenthub-{resource}-{index}.lock", create=False
            )
        except FileNotFoundError:
            continue
        if fd is None:
            count += 1
        else:
            os.close(fd)
    return count
