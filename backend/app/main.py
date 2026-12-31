"""API application."""

import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.adapters.embeddings import Embedder, build_embedder
from app.adapters.files import build_files
from app.adapters.mailer import build_mailer
from app.adapters.vector_store import build_vector_store
from app.api.activity import router as activity_router
from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.deps import Services
from app.api.documents import router as document_router
from app.api.ocr import router as ocr_router
from app.api.preset import router as preset_router
from app.api.providers import router as provider_router
from app.api.voice import router as voice_router
from app.api.voice_worker import router as voice_worker_router
from app.api.workspaces import operator_router
from app.api.workspaces import router as workspace_router
from app.core.config import Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.db.session import Database
from app.ingestion.uploads import expire_all_uploads
from app.ingestion.worker import build_worker
from app.rag.judges import build_judges
from app.rag.models import build_answer_models
from app.rag.pipeline import Pipeline
from app.voice.local_speech import build_speaker
from app.voice.sessions import VoiceSessions
from app.voice.speech import build_voices

log = logging.getLogger(__name__)


async def _warm(embedder: Embedder) -> None:
    """Loads the search model, so that the first question after a start does not wait for it."""
    started = time.monotonic()
    try:
        await embedder.embed_queries(["ready"])
    except Exception as error:
        # Said again, with its reason, by whatever needs the model.
        log.error("Search model not loaded: %s", type(error).__name__)
    else:
        log.info("Search model ready: ms=%d", int((time.monotonic() - started) * 1000))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    # The app's own lines, such as the router's choice and its time: ids, counts and codes only.
    logging.basicConfig(format="%(asctime)s %(message)s")
    logging.getLogger("app").setLevel(logging.INFO)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.database_url)
    files = build_files(settings)
    # Opened on first use. One per process: embedded Qdrant allows no second one.
    vectors = build_vector_store(settings)
    check_slot = asyncio.Semaphore(1)
    box = build_box(settings)
    http = SafeClient(settings.allow_private_endpoints)
    # One embedder for the API and its worker: a real model takes about 2 GB.
    embedder = build_embedder(settings)
    answers = build_answer_models(settings, box, http)
    judges = build_judges(settings, box, http)
    pipeline = Pipeline(
        database,
        vectors,
        embedder,
        answers,
        judges,
        full_doc_chars=settings.full_doc_chars,
        files=files,
    )

    speaker = build_speaker(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if speaker is not None:
            # Before anything else, so that missing files stop the start with a clear reason.
            await speaker.load()
        await expire_all_uploads(database, files)
        # Beside the start, which does not wait for it.
        warming = asyncio.create_task(_warm(embedder))
        stop = asyncio.Event()
        task = None
        if settings.run_worker:
            worker = build_worker(
                settings, database, files, vectors, check_slot, box, http, embedder=embedder
            )
            task = asyncio.create_task(worker.run(stop))
        yield
        stop.set()
        warming.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await warming
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await vectors.close()
        await database.close()

    docs = None if settings.hosted else "/api/docs"
    schema = None if settings.hosted else "/api/openapi.json"
    app = FastAPI(
        title="VoiceRAG", lifespan=lifespan, docs_url=docs, redoc_url=None, openapi_url=schema
    )
    app.state.services = Services(
        settings=settings,
        database=database,
        mailer=build_mailer(settings),
        box=box,
        http=http,
        files=files,
        vectors=vectors,
        embedder=embedder,
        pipeline=pipeline,
        voices=build_voices(settings, box, http, speaker),
        voice_sessions=VoiceSessions(database, settings),
        check_slot=check_slot,
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Browsers send Origin with every change, so another site cannot use a visitor's cookie.
        origin = request.headers.get("origin")
        changing = request.method not in {"GET", "HEAD", "OPTIONS"}
        if changing and origin is not None and origin not in settings.web_origins:
            return JSONResponse({"detail": "wrong_origin"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # The default answer repeats the input, which may be a password.
        fields = [".".join(str(part) for part in item["loc"][1:]) for item in error.errors()]
        return JSONResponse({"detail": "invalid_input", "fields": fields}, status_code=422)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(workspace_router)
    app.include_router(operator_router)
    app.include_router(activity_router)
    app.include_router(preset_router)
    app.include_router(provider_router)
    app.include_router(document_router)
    app.include_router(ocr_router)
    app.include_router(chat_router)
    app.include_router(voice_router)
    app.include_router(voice_worker_router)
    return app
