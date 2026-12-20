"""File checks, the sandbox they run in, and the two-step upload."""

import asyncio
import hashlib
import os
import sys
import time
import tracemalloc
import uuid
from datetime import UTC, datetime, timedelta

import psutil
import pytest
from sqlalchemy import select, update
from starlette.requests import ClientDisconnect

from app.adapters.files import LocalFileStore, storage_key
from app.api import documents
from app.db.models import AuditLog, DocumentVersion, IngestionJob
from app.db.session import Scope
from app.ingestion import sandbox
from app.ingestion.uploads import (
    UploadRejected,
    clean_name,
    expire_all_uploads,
    inspect,
    kind_of,
    receive,
)
from tests import samples

# File checks


@pytest.mark.parametrize("name", samples.HOSTILE)
async def test_hostile_files_are_rejected(tmp_path, name):
    kind, build, code = samples.HOSTILE[name]
    path = samples.write(tmp_path, build())
    with pytest.raises(UploadRejected) as caught:
        await inspect(path, kind, seconds=60, memory_mb=512)
    assert caught.value.code == code
    path.unlink()  # Fails on Windows if the check left the file open.


@pytest.mark.parametrize("name", samples.GOOD)
async def test_good_files_are_accepted(tmp_path, name):
    kind, build, pages = samples.GOOD[name]
    path = samples.write(tmp_path, build())
    assert await inspect(path, kind, seconds=60, memory_mb=512) == pages
    path.unlink()


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("../../etc/report.pdf", "report.pdf"),
        ("C:\\Users\\me\\report.pdf", "report.pdf"),
        ("re\u202efdp.pdf", "refdp.pdf"),
        ("a\x00b\n.pdf", "ab.pdf"),
        ("تقرير ٢٠٢٦.pdf", "تقرير ٢٠٢٦.pdf"),
    ],
)
def test_names_are_cleaned_for_display(given, shown):
    assert clean_name(given) == shown


@pytest.mark.parametrize("name", ["a.doc", "a.docm", "a.exe", "a", ".pdf", "a.pdf.exe"])
def test_other_file_types_are_refused(name):
    with pytest.raises(UploadRejected):
        kind_of(name)


# Sandbox


def children() -> set[int]:
    return {p.pid for p in psutil.Process().children(recursive=True)}


async def test_sandbox_stops_a_check_that_hangs():
    before, started = children(), time.monotonic()
    with pytest.raises(sandbox.SandboxFailure, match="timeout"):
        await sandbox.run(["-c", "import time; time.sleep(60)"], seconds=1, memory_mb=512)
    assert time.monotonic() - started < 15
    assert children() <= before


async def test_sandbox_stops_a_check_that_eats_memory():
    """Grows slowly, so the watchdog works the same way on every system."""
    code = (
        "import time\nkept = []\n"
        "for _ in range(400):\n    kept.append(bytearray(4_000_000))\n    time.sleep(0.02)\n"
    )
    before = children()
    with pytest.raises(sandbox.SandboxFailure, match="memory"):
        await sandbox.run(["-c", code], seconds=60, memory_mb=150)
    assert children() <= before


@pytest.mark.skipif(sys.platform != "linux", reason="setrlimit exists only on Linux")
async def test_linux_child_cannot_pass_its_own_limit():
    code = (
        "from app.ingestion.sandbox import limit_self\nlimit_self(300, 10)\n"
        "try:\n    bytearray(400_000_000)\nexcept MemoryError:\n    print('refused')\n"
    )
    assert (await sandbox.run(["-c", code], 30, 4096)).strip() == b"refused"


async def test_sandbox_child_gets_no_secrets(monkeypatch):
    monkeypatch.setenv("VR_MASTER_KEY", "must-not-leak")
    output = await sandbox.run(["-c", "import os; print(dict(os.environ))"], 30, 512)
    assert b"must-not-leak" not in output and b"VR_" not in output


async def test_sandbox_reports_a_crash(tmp_path):
    with pytest.raises(sandbox.SandboxFailure, match="crashed"):
        await sandbox.run(["-c", "raise SystemExit(3)"], 30, 512)
    path = samples.write(tmp_path, samples.pdf())
    with pytest.raises(UploadRejected) as caught:
        await inspect(path, "unknown-kind", 30, 512)
    assert caught.value.code == "file_too_complex"


# Streaming


async def blocks(count: int, size: int = 64 * 1024):
    for _ in range(count):
        yield b"x" * size


async def test_large_file_is_not_held_in_memory(tmp_path):
    target = tmp_path / "file"
    tracemalloc.start()
    try:
        received = await receive(blocks(800), target, 200 * 1024 * 1024, 5)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert received.size == target.stat().st_size == 800 * 64 * 1024
    assert peak < 5 * 1024 * 1024


async def test_silent_sender_is_cut_off(tmp_path):
    async def stalls():
        yield b"x"
        await asyncio.sleep(60)

    with pytest.raises(UploadRejected) as caught:
        await receive(stalls(), tmp_path / "file", 100, 0.05)
    assert caught.value.code == "upload_interrupted"


async def test_two_uploads_cannot_share_a_file(tmp_path):
    (tmp_path / "file").write_bytes(b"first")
    with pytest.raises(FileExistsError):
        await receive(blocks(1), tmp_path / "file", 10**6, 5)
    assert (tmp_path / "file").read_bytes() == b"first"


async def test_storage_accepts_only_generated_keys(tmp_path):
    store = LocalFileStore(tmp_path)
    for key in ("../x", "a/b", f"{uuid.uuid4()}/../../x", f"{uuid.uuid4()}/{uuid.uuid4()}/x"):
        with pytest.raises(ValueError):
            await store.delete(key)


# The API


@pytest.fixture
async def clinic(world):
    workspace_id, boss = await world.workspace(await world.operator())
    return workspace_id, boss


def body(**changes) -> dict:
    return {"file_name": "a.txt", "visibility": "internal", "no_patient_data": True} | changes


async def reserve(person, workspace_id, **changes):
    return await person.http.post(f"/api/workspaces/{workspace_id}/documents", json=body(**changes))


def address(workspace_id, reservation) -> str:
    ids = reservation.json()
    return (
        f"/api/workspaces/{workspace_id}/documents/{ids['document_id']}"
        f"/versions/{ids['version_id']}/file"
    )


def on_disk(settings) -> list[str]:
    return [p.name for p in (settings.data_dir / "documents").rglob("*") if p.is_file()]


async def test_upload_is_stored_checked_and_queued(clinic, settings, database):
    workspace_id, boss = clinic
    content = samples.pdf(3)
    made = await reserve(boss, workspace_id, file_name="../Report.pdf", visibility="admin_only")
    assert made.status_code == 201, made.text
    answer = await boss.http.put(address(workspace_id, made), content=content)
    assert answer.status_code == 200, answer.text
    out = answer.json()
    assert (out["title"], out["state"], out["page_count"], out["size_bytes"], out["error"]) == (
        "Report.pdf",
        "queued",
        3,
        len(content),
        None,
    )
    version_id = made.json()["version_id"]
    key = storage_key(workspace_id, version_id)
    assert (settings.data_dir / "documents" / "files" / key).read_bytes() == content
    assert on_disk(settings) == [version_id]

    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        version = await session.scalar(select(DocumentVersion))
        job = await session.scalar(select(IngestionJob))
        actions = set(await session.scalars(select(AuditLog.action)))
    assert version.file_sha256 == hashlib.sha256(content).hexdigest()
    assert (job.version_id, job.state, job.total_pages) == (version.id, "queued", 3)
    assert {
        "document.no_patient_data_confirmed",
        "document.upload_reserved",
        "document.uploaded",
    } <= actions

    listed = (await boss.http.get(f"/api/workspaces/{workspace_id}/documents")).json()
    assert listed == [out]


async def test_patient_data_confirmation_is_required(clinic):
    workspace_id, boss = clinic
    answer = await reserve(boss, workspace_id, no_patient_data=False)
    assert (answer.status_code, answer.json()["detail"]) == (422, "patient_data_not_confirmed")
    missing = body()
    del missing["no_patient_data"]
    url = f"/api/workspaces/{workspace_id}/documents"
    assert (await boss.http.post(url, json=missing)).status_code == 422
    assert (await boss.http.post(url, json=body(visibility="everyone"))).status_code == 422
    assert (await boss.http.get(url)).json() == []


async def test_only_admins_of_the_workspace_can_upload(world, clinic):
    workspace_id, boss = clinic
    made = await reserve(boss, workspace_id)
    url = f"/api/workspaces/{workspace_id}/documents"
    for role in ("staff", "client"):
        person = await world.join(boss, workspace_id, role)
        assert (await reserve(person, workspace_id)).status_code == 403
        assert (await person.http.get(url)).status_code == 403
        upload = await person.http.put(address(workspace_id, made), content=b"x")
        assert upload.status_code == 403

    other_id, other_boss = await world.workspace(await world.operator(), "Other")
    assert (await reserve(other_boss, workspace_id)).status_code == 404
    for target in (workspace_id, other_id):
        upload = await other_boss.http.put(address(target, made), content=b"x")
        assert upload.status_code == 404
    document_id = made.json()["document_id"]
    read = await other_boss.http.get(f"/api/workspaces/{other_id}/documents/{document_id}")
    assert read.status_code == 404


async def test_reservation_belongs_to_the_admin_who_made_it(world, clinic):
    workspace_id, boss = clinic
    second = await world.join(boss, workspace_id, "admin")
    await second.turn_on_two_step()
    made = await reserve(boss, workspace_id)
    assert (await second.http.put(address(workspace_id, made), content=b"x")).status_code == 404
    assert (await boss.http.put(address(workspace_id, made), content=b"hi")).status_code == 200


async def test_reservation_works_once(clinic, settings):
    workspace_id, boss = clinic
    made = await reserve(boss, workspace_id)
    url = address(workspace_id, made)
    answers = await asyncio.gather(*(boss.http.put(url, content=b"hello") for _ in range(4)))
    assert sorted(a.status_code for a in answers) == [200, 409, 409, 409]
    again = await boss.http.put(url, content=b"replaced")
    assert (again.status_code, again.json()["detail"]) == (409, "upload_used")
    stored = settings.data_dir / "documents" / "files"
    assert (stored / storage_key(workspace_id, made.json()["version_id"])).read_bytes() == b"hello"


async def test_oversized_stream_is_cut_off_early(app, clinic, settings):
    workspace_id, boss = clinic
    app.state.services.settings.max_upload_bytes = 1_000_000
    made = await reserve(boss, workspace_id)
    assert made.json()["max_bytes"] == 1_000_000
    sent = 0

    async def endless():
        nonlocal sent
        while True:
            sent += 64 * 1024
            yield b"x" * (64 * 1024)

    async with asyncio.timeout(20):
        answer = await boss.http.put(address(workspace_id, made), content=endless())
    assert (answer.status_code, answer.json()["detail"]) == (413, "file_too_large")
    assert sent < 1_200_000
    assert on_disk(settings) == []
    # The reservation is spent, so the limit cannot be probed again and again with it.
    assert (await boss.http.put(address(workspace_id, made), content=b"x")).status_code == 409


async def test_declared_size_is_checked_before_reading(app, clinic):
    workspace_id, boss = clinic
    app.state.services.settings.max_upload_bytes = 10
    made = await reserve(boss, workspace_id)
    answer = await boss.http.put(address(workspace_id, made), content=b"x" * 11)
    assert answer.status_code == 413
    assert (await boss.http.put(address(workspace_id, made), content=b"fine")).status_code == 200


async def test_rejected_file_leaves_nothing_behind(clinic, settings, database):
    workspace_id, boss = clinic
    made = await reserve(boss, workspace_id, file_name="a.docx")
    content = samples.docx(document=samples.XXE)
    answer = await boss.http.put(address(workspace_id, made), content=content)
    assert (answer.status_code, answer.json()["detail"]) == (422, "docx_unsafe_xml")
    assert on_disk(settings) == []
    shown = (await boss.http.get(f"/api/workspaces/{workspace_id}/documents")).json()[0]
    assert (shown["state"], shown["error"]) == ("rejected", "docx_unsafe_xml")
    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        assert await session.scalar(select(IngestionJob)) is None
        assert "document.rejected" in set(await session.scalars(select(AuditLog.action)))


async def test_broken_connection_ends_the_upload(clinic, settings, monkeypatch):
    workspace_id, boss = clinic
    made = await reserve(boss, workspace_id)

    async def broken(_chunks, path, *_):
        path.write_bytes(b"half")
        raise ClientDisconnect

    monkeypatch.setattr(documents, "receive", broken)
    answer = await boss.http.put(address(workspace_id, made), content=b"x")
    assert answer.json()["detail"] == "upload_interrupted"
    assert on_disk(settings) == []


async def test_admin_who_loses_the_role_meanwhile_cannot_finish(world, clinic, settings):
    workspace_id, boss = clinic
    second = await world.join(boss, workspace_id, "admin")
    await second.turn_on_two_step()
    made = await reserve(second, workspace_id)
    members = f"/api/workspaces/{workspace_id}/members"
    ids = {m["email"]: m["id"] for m in (await boss.http.get(members)).json()}

    async def slow():
        yield b"first half"
        gone = await boss.http.delete(f"{members}/{ids[second.email]}")
        assert gone.status_code == 204
        yield b"second half"

    answer = await second.http.put(address(workspace_id, made), content=slow())
    assert (answer.status_code, answer.json()["detail"]) == (403, "not_allowed")
    assert on_disk(settings) == []


async def test_expired_reservation_is_refused_and_cleaned_up(app, clinic, settings, database):
    workspace_id, boss = clinic
    scope = Scope(uuid.UUID(workspace_id))
    late, crashed = await reserve(boss, workspace_id), await reserve(boss, workspace_id)
    crashed_id = uuid.UUID(crashed.json()["version_id"])
    files = app.state.services.files
    async with database.session(scope) as session:
        past = datetime.now(UTC) - timedelta(minutes=1)
        await session.execute(update(DocumentVersion).values(upload_expires_at=past))
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == crashed_id)
            .values(state="receiving")
        )
        await session.commit()
    files.quarantine_path(crashed_id).write_bytes(b"left over")

    answer = await boss.http.put(address(workspace_id, late), content=b"x")
    assert (answer.status_code, answer.json()["detail"]) == (410, "upload_expired")
    await expire_all_uploads(database, files)
    assert on_disk(settings) == []
    async with database.session(scope) as session:
        assert set(await session.scalars(select(DocumentVersion.state))) == {"expired"}


async def test_logs_hold_no_names_or_content(clinic, caplog):
    workspace_id, boss = clinic
    # Everything the app itself logs. Database drivers stay at their normal level.
    caplog.set_level("DEBUG", logger="app")
    for content in (b"private words", b"private\x00words"):
        made = await reserve(boss, workspace_id, file_name="secret-title.txt")
        await boss.http.put(address(workspace_id, made), content=content)
    assert "secret-title" not in caplog.text
    assert "private" not in caplog.text
    assert os.fspath(made.json()["version_id"]) in caplog.text
