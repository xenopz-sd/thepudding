#!/usr/bin/env python3
"""The cluster-wide mutation lock of the consumer apply entry point (manifest-apply-entrypoint AP-LOCK-01 to AP-LOCK-08).

One advisory ``flock`` on ``.apply-state/consumer-apply.lock`` per control node. Because the kernel drops the lock when the holding
process ends, a crash or ``kill -9`` leaves no stale lock. The holder writes ``{slug, action, since}`` into the lock file (non-secret)
so a second caller can say who holds it.

* The same slug asks again: fail at once with ``lock_held`` (a second apply of one slug is redundant).
* A different slug asks: wait up to ``timeout`` seconds, then ``lock_timeout``.
* The lock descriptor is inheritable, so the launcher passes it to the playbook (``pass_fds``). The lock then lives until the
  playbook exits even when the launcher is killed (B-10).

The lock protects ONE control node (AP-LOCK-06). It does not protect two control nodes that point at one cluster.
"""
from __future__ import annotations
import argparse
import fcntl
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
__all__ = ["LOCK_NAME", "LockError", "ApplyLock", "read_holder", "probe", "main"]
LOCK_NAME = "consumer-apply.lock"
POLL_SECONDS = 1.0


class LockError(Exception):
    """The lock was not obtained. ``code`` is ``lock_held`` or ``lock_timeout``; ``context`` is the holder (slug, action, since)."""

    def __init__(self, code: str, context: dict[str, Any]):
        super().__init__(f"{code}: held by {context.get('holder_slug')} ({context.get('holder_action')}) since {context.get('since')}")
        self.code = code
        self.context = context


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_holder(state_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """The holder written in the lock file, as ``{holder_slug, holder_action, since}``. Unknown values are ``unknown``."""
    unknown = {"holder_slug": "unknown", "holder_action": "unknown", "since": "unknown"}
    try:
        data = json.loads((Path(state_dir) / LOCK_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return unknown
    if not isinstance(data, dict):
        return unknown
    return {"holder_slug": str(data.get("slug", "unknown"))[:63], "holder_action": str(data.get("action", "unknown"))[:32],
            "since": str(data.get("since", "unknown"))[:32]}


class ApplyLock:
    """Take the lock with :meth:`acquire`; release with :meth:`release` or by leaving the ``with`` block."""

    def __init__(self, state_dir: str | os.PathLike[str], slug: str, action: str,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.state_dir = Path(state_dir)
        self.slug = slug
        self.action = action
        self._sleep = sleep
        self._clock = clock
        self._fd: int | None = None

    def fileno(self) -> int:
        if self._fd is None:
            raise RuntimeError("the lock is not held")
        return self._fd

    def _try(self, fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def acquire(self, timeout: float = 900.0) -> "ApplyLock":
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.state_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = self._clock() + max(timeout, 0)
        try:
            while not self._try(fd):
                holder = read_holder(self.state_dir)
                if holder["holder_slug"] == self.slug:
                    raise LockError("lock_held", holder)
                if self._clock() >= deadline:
                    raise LockError("lock_timeout", holder)
                self._sleep(POLL_SECONDS)
        except BaseException:
            os.close(fd)
            raise
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"slug": self.slug, "action": self.action, "since": _now()}).encode("utf-8"), 0)
        os.set_inheritable(fd, True)
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.ftruncate(self._fd, 0)
            except OSError:
                pass
            os.close(self._fd)  # closing the descriptor releases the flock
            self._fd = None

    def __enter__(self) -> "ApplyLock":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def probe(state_dir: str | os.PathLike[str]) -> dict[str, Any] | None:
    """One non-blocking attempt (AP-LOCK-08): ``None`` when the lock is free, else the holder. Never keeps the lock."""
    path = Path(state_dir) / LOCK_NAME
    if not path.exists():
        return None
    fd = os.open(path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return read_holder(state_dir)
        return None
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    """``check``: exit 0 when the lock is free, 6 when another process holds it (used by a direct playbook run, AP-LOCK-08)."""
    parser = argparse.ArgumentParser(prog="consumer_apply_lock", description="Probe the consumer apply lock without taking it.")
    parser.add_argument("command", choices=["check"])
    parser.add_argument("--state-dir", default=str(Path(__file__).resolve().parents[2] / ".apply-state"))
    args = parser.parse_args(argv)
    holder = probe(args.state_dir)
    if holder is None:
        return 0
    print(json.dumps({"code": "lock_held", "context": holder}))
    return 6


if __name__ == "__main__":
    sys.exit(main())
