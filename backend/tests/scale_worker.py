"""The worker process of the 1,000-page test: works every waiting job of one workspace, then
prints one line of JSON with the time taken and its peak memory. Started by test_scale.py as its
own process, so the memory it uses is its own and can be limited and measured.

Run as a script (`python -I scale_worker.py <workspace id>`); it needs only the `app` package.
"""

import asyncio
import json
import sys
import threading
import time
import uuid
from pathlib import Path

WATCH_SECONDS = 0.002


class ParserWatch(threading.Thread):
    """The highest memory a file parser held by itself, in megabytes. Linux only.

    `RUSAGE_CHILDREN` cannot tell: a new process starts as a copy of the worker, and the kernel
    keeps the worker's size as the child's mark when the parser's program replaces the copy. The
    mark in /proc starts again with the new program. It only rises, so reading it often misses at
    most what is added in the last moment."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.peak, self.readings, self.done = 0.0, 0, threading.Event()

    def run(self) -> None:
        own = Path("/proc/self/cmdline").read_bytes()
        while not self.done.wait(WATCH_SECONDS):
            for listed in Path("/proc/self/task").glob("*/children"):
                try:
                    for pid in listed.read_text().split():
                        self._read(Path("/proc") / pid, own)
                except OSError:
                    continue

    def _read(self, process: Path, own: bytes) -> None:
        command = (process / "cmdline").read_bytes()
        # Still the copy of the worker, or already gone.
        if command in (own, b""):
            return
        # Read after the check, so this is never the copy.
        for line in (process / "status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                self.peak = max(self.peak, int(line.split()[1]) / 1024)
                self.readings += 1


def peak_mb() -> tuple[float, float]:
    """The highest memory this process held, and the kernel's mark for the processes it started
    (see `ParserWatch`), in megabytes."""
    try:
        import resource

        # Linux counts kilobytes. Children: the largest one, not the sum.
        scale = 1024 if sys.platform != "darwin" else 1024 * 1024
        own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        return own / scale, child / scale
    except ImportError:
        import psutil

        # Windows keeps the peak of this process only.
        return psutil.Process().memory_info().peak_wset / 1048576, 0.0


async def main(workspace_id: uuid.UUID) -> dict:
    from app.adapters.files import build_files
    from app.adapters.vector_store import build_vector_store
    from app.core.config import Settings
    from app.db.session import Database
    from app.ingestion.worker import build_worker

    settings = Settings()
    database = Database(settings.database_url)
    vectors = build_vector_store(settings)
    worker = build_worker(settings, database, build_files(settings), vectors)
    watch = ParserWatch()
    if sys.platform == "linux":
        watch.start()
    started, jobs = time.monotonic(), 0
    try:
        while await worker.run_workspace(workspace_id):
            jobs += 1
    finally:
        await vectors.close()
        await database.close()
    watch.done.set()
    own, child = peak_mb()
    return {
        "jobs": jobs,
        "seconds": round(time.monotonic() - started, 1),
        "worker_peak_mb": round(own, 1),
        "parser_peak_mb": round(watch.peak, 1),
        "parser_readings": watch.readings,
        "children_mark_mb": round(child, 1),
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(uuid.UUID(sys.argv[1])))))
