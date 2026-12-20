"""Opens untrusted files in a separate Python process with a time and memory limit.

On Linux the child also limits itself with setrlimit (see `limit_self`), which is exact.
Windows has no such call, so there the parent watches memory instead. It looks many times a
second, so a very sudden spike can pass the limit briefly before the child is stopped.
"""

import asyncio
import os
import subprocess
import sys
import time

import psutil

POLL_SECONDS = 0.05


class SandboxFailure(Exception):
    """`reason` is timeout, memory or crashed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def limit_self(memory_mb: int, seconds: int) -> None:
    """Called by the child before it opens the file. Does nothing except on Linux."""
    if sys.platform != "linux":
        return
    import resource  # Does not exist on Windows.

    size = memory_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (size, size))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


async def run(arguments: list[str], seconds: float, memory_mb: int) -> bytes:
    """What the child printed. Raises SandboxFailure if it was stopped or failed."""
    return await asyncio.to_thread(_run, arguments, seconds, memory_mb)


def _run(arguments: list[str], seconds: float, memory_mb: int) -> bytes:
    # The app's environment holds keys, so the child gets almost none of it.
    environment = {k: os.environ[k] for k in ("SYSTEMROOT", "LANG") if k in os.environ}
    child = subprocess.Popen(  # noqa: S603 - fixed program; arguments are ours
        [sys.executable, "-I", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=environment,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = time.monotonic() + seconds
    try:
        while True:
            try:
                output, _ = child.communicate(timeout=POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    raise SandboxFailure("timeout") from None
                if _memory(child.pid) > memory_mb * 1024 * 1024:
                    raise SandboxFailure("memory") from None
    finally:
        _stop(child)
    if child.returncode != 0:
        raise SandboxFailure("crashed")
    return output


def _tree(pid: int) -> list[psutil.Process]:
    """The process and everything it started. A .venv Python on Windows starts the real one."""
    try:
        parent = psutil.Process(pid)
        return [*parent.children(recursive=True), parent]
    except psutil.Error:
        return []


def _memory(pid: int) -> int:
    total = 0
    for process in _tree(pid):
        try:
            total += process.memory_info().rss
        except psutil.Error:
            continue
    return total


def _stop(child: subprocess.Popen) -> None:
    if child.poll() is None:
        processes = _tree(child.pid)
        for process in processes:
            try:
                process.kill()
            except psutil.Error:
                continue
        # Wait for all of them: Windows keeps the file locked until they are gone.
        psutil.wait_procs(processes, timeout=10)
        child.wait(timeout=10)
    if child.stdout:
        child.stdout.close()
