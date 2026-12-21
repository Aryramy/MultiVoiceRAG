"""Every test runs on SQLite, and on PostgreSQL too when both addresses are set:

VR_TEST_PG_OWNER_URL  account that owns the tables and runs migrations
VR_TEST_PG_APP_URL    the app's restricted role

Tests use unique emails and workspaces, so they need no cleaning between runs.
"""

import base64
import os
import re
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pyotp
import pytest
from alembic import command
from alembic.config import Config

from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.cli import create_operator
from app.core.config import Settings
from app.core.crypto import build_box
from app.db.session import Database
from app.ingestion.worker import build_worker
from app.main import create_app
from tests.ingestion_support import delete_and_confirm

BACKEND = Path(__file__).resolve().parents[1]
PG_OWNER = os.environ.get("VR_TEST_PG_OWNER_URL")
PG_APP = os.environ.get("VR_TEST_PG_APP_URL")
PASSWORD = "correct-horse-battery"
ORIGIN = "http://127.0.0.1:3000"
# One for the whole run: the database is shared, and rotation reads every row in it.
MASTER_KEY = base64.b64encode(os.urandom(32)).decode()


def pytest_generate_tests(metafunc):
    if "db_kind" in metafunc.fixturenames:
        only_postgres = metafunc.definition.get_closest_marker("postgres")
        kinds = [] if only_postgres else ["sqlite"]
        if PG_OWNER and PG_APP:
            kinds.append("postgres")
        metafunc.parametrize("db_kind", kinds, scope="session")


def upgrade(url: str) -> None:
    os.environ["VR_MIGRATION_DATABASE_URL"] = url
    os.environ.setdefault("VR_DB_APP_ROLE", "voicerag_app")
    try:
        command.upgrade(Config(BACKEND / "alembic.ini"), "head")
    finally:
        del os.environ["VR_MIGRATION_DATABASE_URL"]


@pytest.fixture(scope="session")
def db_url(db_kind, tmp_path_factory) -> str:
    if db_kind == "postgres":
        upgrade(PG_OWNER)
        return PG_APP
    url = f"sqlite+aiosqlite:///{(tmp_path_factory.mktemp('db') / 'test.db').as_posix()}"
    upgrade(url)
    return url


@pytest.fixture(scope="session")
def sqlite_template(tmp_path_factory) -> Path:
    """Migrated once, copied for each test that needs a database of its own."""
    path = tmp_path_factory.mktemp("template") / "template.db"
    upgrade(f"sqlite+aiosqlite:///{path.as_posix()}")
    return path


@pytest.fixture
def own_database(db_kind, request, tmp_path) -> tuple[str, Path | None]:
    """Not async: preparing a database runs its own event loop."""
    if db_kind == "postgres":
        return request.getfixturevalue("db_url"), None
    database_file = tmp_path / "own.db"
    shutil.copyfile(request.getfixturevalue("sqlite_template"), database_file)
    return f"sqlite+aiosqlite:///{database_file.as_posix()}", database_file


@pytest.fixture
async def ingestion(own_database, tmp_path):
    """Worker, vector store and files. On SQLite the database is this test's own, so the test
    can check that its database and Qdrant files can be deleted afterwards, as Windows locks
    files that are still open."""
    url, database_file = own_database
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        run_worker=False,
        ingestion_batch_pages=2,
    )
    database = Database(url)
    files = build_files(settings)
    vectors = build_vector_store(settings)
    box = build_box(settings)
    worker = build_worker(settings, database, files, vectors, box=box)
    yield SimpleNamespace(
        settings=settings, database=database, files=files, vectors=vectors, worker=worker, box=box
    )
    await vectors.close()
    await database.close()
    paths = [settings.data_dir / "qdrant"]
    if database_file:
        paths += [database_file.with_name(database_file.name + end) for end in ("", "-wal", "-shm")]
    delete_and_confirm(*paths)


@pytest.fixture
def settings(db_url, tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        database_url=db_url,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        web_origins=[ORIGIN],
        attempts_per_address=10_000,
    )


@pytest.fixture
async def app(settings):
    app = create_app(settings)
    yield app
    await app.state.services.vectors.close()
    await app.state.services.database.close()


@pytest.fixture
def database(app):
    return app.state.services.database


class Person:
    """A browser with its own cookies."""

    def __init__(self, app, email: str) -> None:
        self.app = app
        self.email = email
        self.secret = ""
        self.recovery_codes: list[str] = []
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
        )

    async def login(self, password: str = PASSWORD) -> httpx.Response:
        return await self.http.post(
            "/api/auth/login", json={"email": self.email, "password": password}
        )

    async def turn_on_two_step(self) -> None:
        self.secret = (await self.http.post("/api/auth/two-step/setup")).json()["secret"]
        answer = await self.http.post(
            "/api/auth/two-step/enable", json={"code": pyotp.TOTP(self.secret).now()}
        )
        assert answer.status_code == 200, answer.text
        self.recovery_codes = answer.json()["recovery_codes"]


class World:
    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.people: list[Person] = []

    def person(self, name: str = "person") -> Person:
        person = Person(self.app, f"{name}-{uuid.uuid4().hex[:10]}@example.com")
        self.people.append(person)
        return person

    def mail_token(self, email: str) -> str:
        """The one-time token from the newest message to this address."""
        files = sorted(
            (self.settings.data_dir / "outbox").glob("*.txt"), key=lambda f: f.stat().st_mtime_ns
        )
        texts = [f.read_text(encoding="utf-8") for f in files]
        return re.search(r"#(\S+)", [t for t in texts if f"To: {email}\n" in t][-1]).group(1)

    def mail_count(self, email: str) -> int:
        files = (self.settings.data_dir / "outbox").glob("*.txt")
        return sum(f"To: {email}\n" in f.read_text(encoding="utf-8") for f in files)

    async def operator(self) -> Person:
        person = self.person("operator")
        assert await create_operator(self.settings, person.email)
        token = self.mail_token(person.email)
        answer = await person.http.post(
            "/api/auth/reset-password", json={"token": token, "password": PASSWORD}
        )
        assert answer.status_code == 204, answer.text
        assert (await person.login()).status_code == 204
        await person.turn_on_two_step()
        return person

    async def workspace(self, operator: Person, name: str = "Clinic") -> tuple[str, Person]:
        boss = self.person("admin")
        answer = await operator.http.post(
            "/api/operator/workspaces", json={"name": name, "admin_email": boss.email}
        )
        assert answer.status_code == 201, answer.text
        await self.accept(boss)
        await boss.turn_on_two_step()
        return answer.json()["id"], boss

    async def accept(self, person: Person) -> None:
        answer = await person.http.post(
            "/api/auth/invitation/accept",
            json={"token": self.mail_token(person.email), "password": PASSWORD},
        )
        assert answer.status_code == 204, answer.text

    async def join(self, boss: Person, workspace_id: str, role: str) -> Person:
        person = self.person(role)
        answer = await boss.http.post(
            f"/api/workspaces/{workspace_id}/invitations",
            json={"email": person.email, "role": role},
        )
        assert answer.status_code == 201, answer.text
        await self.accept(person)
        return person


@pytest.fixture
async def world(app, settings):
    world = World(app, settings)
    yield world
    for person in world.people:
        await person.http.aclose()
