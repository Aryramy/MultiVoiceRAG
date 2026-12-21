"""The worker process of the 1,000-page test: works every waiting job of one workspace, then
prints one line of JSON with the time taken and its peak memory. Started by test_scale.py as its
own process, so the memory it uses is its own and can be limited and measured.

Run as a script (`python -I scale_worker.py <workspace id>`); it needs only the `app` package.
"""

import asyncio
import json
import sys
import time
import uuid


def peak_mb() -> tuple[float, float]:
    """The highest memory this process and the processes it started (the file parser) held, in
    megabytes, from the operating system's own high-water marks."""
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
    started, jobs = time.monotonic(), 0
    try:
        while await worker.run_workspace(workspace_id):
            jobs += 1
    finally:
        await vectors.close()
        await database.close()
    own, child = peak_mb()
    return {
        "jobs": jobs,
        "seconds": round(time.monotonic() - started, 1),
        "worker_peak_mb": round(own, 1),
        "parser_peak_mb": round(child, 1),
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main(uuid.UUID(sys.argv[1])))))
