"""Replacing, downloading and deleting documents, and OCR approval, through the API.

The worker is driven by hand here, one workspace at a time. Runs on both databases.
"""

import hashlib
import uuid
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from sqlalchemy import select

from app.adapters.embeddings import current_space
from app.db.models import (
    AuditLog,
    Chunk,
    DeletionLedger,
    Document,
    DocumentVersion,
    OcrCache,
    OcrResult,
    Page,
    Role,
)
from app.db.session import Scope
from app.ingestion.worker import build_worker
from tests import samples
from tests.ingestion_support import ocr_ready
from tests.test_worker import ENGLISH_PAGE

ARABIC_PAGE = "يفتح المركز أبوابه في الثامنة صباحا من الأحد إلى الخميس. " * 4


@pytest.fixture
async def site(world, app, settings):
    operator = await world.operator()
    workspace_id, boss = await world.workspace(operator)
    services = app.state.services
    worker = build_worker(
        settings, services.database, services.files, services.vectors, box=services.box
    )
    return SimpleNamespace(
        world=world,
        operator=operator,
        workspace_id=workspace_id,
        boss=boss,
        services=services,
        worker=worker,
    )


def base(workspace_id) -> str:
    return f"/api/workspaces/{workspace_id}/documents"


async def upload(person, workspace_id, name, content, visibility="internal", document_id=None):
    if document_id:
        made = await person.http.post(
            f"{base(workspace_id)}/{document_id}/versions",
            json={"file_name": name, "no_patient_data": True},
        )
    else:
        made = await person.http.post(
            base(workspace_id),
            json={"file_name": name, "visibility": visibility, "no_patient_data": True},
        )
    assert made.status_code == 201, made.text
    ids = made.json()
    answer = await person.http.put(
        f"{base(workspace_id)}/{ids['document_id']}/versions/{ids['version_id']}/file",
        content=content,
    )
    assert answer.status_code == 200, answer.text
    return ids


async def process(site, workspace_id=None) -> None:
    workspace_id = uuid.UUID(str(workspace_id or site.workspace_id))
    while await site.worker.run_workspace(workspace_id):
        pass
    await site.worker.deleter.run_workspace(workspace_id)


async def found(site, text, workspace_id=None, role=Role.ADMIN):
    workspace_id = uuid.UUID(str(workspace_id or site.workspace_id))
    async with site.services.database.session(Scope(workspace_id)) as session:
        space = await current_space(session, site.worker.embedder)
        vector = (await site.worker.embedder.embed([text]))[0]
        hits = await site.services.vectors.search(
            session, workspace_id=workspace_id, role=role, space=space, vector=vector
        )
        return [hit.chunk.text for hit in hits]


async def rows(site, model, workspace_id=None, **where) -> list:
    workspace_id = uuid.UUID(str(workspace_id or site.workspace_id))
    async with site.services.database.session(Scope(workspace_id)) as session:
        query = select(model)
        for name, value in where.items():
            query = query.where(getattr(model, name) == value)
        return list(await session.scalars(query))


async def points(site, version_id, workspace_id=None) -> list:
    workspace_id = uuid.UUID(str(workspace_id or site.workspace_id))
    async with site.services.database.session(Scope(workspace_id)) as session:
        space = await current_space(session, site.worker.embedder)
    return await site.services.vectors.point_ids(workspace_id, space, uuid.UUID(str(version_id)))


# Replacement


async def test_a_replacement_takes_over_only_when_it_is_complete(site):
    ws, boss = site.workspace_id, site.boss
    first = await upload(boss, ws, "hours.txt", ENGLISH_PAGE.encode())
    await process(site)
    document = f"{base(ws)}/{first['document_id']}"

    second = await upload(
        boss, ws, "hours-2026.md", ARABIC_PAGE.encode(), document_id=first["document_id"]
    )
    again = await boss.http.post(
        f"{document}/versions", json={"file_name": "third.txt", "no_patient_data": True}
    )
    assert (again.status_code, again.json()["detail"]) == (409, "replacement_in_progress")
    # Until the new version is ready, the old one answers.
    assert any("clinic opens" in text for text in await found(site, ENGLISH_PAGE))

    await process(site)
    old, new = (
        (await rows(site, DocumentVersion, id=uuid.UUID(first["version_id"])) or [None])[0],
        (await rows(site, DocumentVersion, id=uuid.UUID(second["version_id"])))[0],
    )
    assert new.state == "searchable"
    # The replaced version went through the deletion ledger: row, file, text and vectors.
    assert old is None
    assert await rows(site, Page, version_id=uuid.UUID(first["version_id"])) == []
    assert await points(site, first["version_id"]) == []
    key = f"{ws}/{first['version_id']}"
    assert not site.services.files.local_path(key).exists()
    assert all("clinic opens" not in text for text in await found(site, ENGLISH_PAGE))

    listed = (await boss.http.get(document)).json()
    # The title stays; only the file changed.
    assert (listed["title"], listed["kind"], listed["version_id"]) == (
        "hours.txt",
        "md",
        second["version_id"],
    )
    download = await boss.http.get(f"{document}/file")
    assert download.content == ARABIC_PAGE.encode()


async def test_a_replacement_needs_the_patient_data_confirmation(site):
    ws, boss = site.workspace_id, site.boss
    first = await upload(boss, ws, "hours.txt", ENGLISH_PAGE.encode())
    answer = await boss.http.post(
        f"{base(ws)}/{first['document_id']}/versions",
        json={"file_name": "new.txt", "no_patient_data": False},
    )
    assert (answer.status_code, answer.json()["detail"]) == (422, "patient_data_not_confirmed")


# Downloads


async def test_downloads_follow_role_and_visibility(site):
    ws, boss = site.workspace_id, site.boss
    files = {}
    for visibility in ("public", "internal", "admin_only"):
        content = f"{visibility} {ENGLISH_PAGE}".encode()
        ids = await upload(boss, ws, f"ملف {visibility}.txt", content, visibility)
        files[visibility] = (ids, content)
    await process(site)
    staff = await site.world.join(boss, ws, "staff")
    client = await site.world.join(boss, ws, "client")
    may_see = {
        boss: {"public", "internal", "admin_only"},
        staff: {"public", "internal"},
        client: {"public"},
    }
    for person, visible in may_see.items():
        for visibility, (ids, content) in files.items():
            answer = await person.http.get(f"{base(ws)}/{ids['document_id']}/file")
            if visibility in visible:
                assert answer.status_code == 200, (person.email, visibility)
                assert answer.content == content
            else:
                assert (answer.status_code, answer.json()["detail"]) == (404, "not_found")

    ids, content = files["public"]
    answer = await client.http.get(f"{base(ws)}/{ids['document_id']}/file")
    name = "ملف public.txt"
    assert answer.headers["content-disposition"] == (
        f"attachment; filename=\"___ public.txt\"; filename*=UTF-8''{quote(name, safe='')}"
    )
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["content-type"].startswith("text/plain")
    # Only admins may name a version, and only of a document they can reach.
    named = f"{base(ws)}/{ids['document_id']}/file?version_id={ids['version_id']}"
    assert (await staff.http.get(named)).status_code == 404
    assert (await boss.http.get(named)).content == content


async def test_another_workspace_sees_nothing(site):
    ws, boss = site.workspace_id, site.boss
    ids = await upload(boss, ws, "hours.txt", ENGLISH_PAGE.encode(), "public")
    await process(site)
    other_ws, stranger = await site.world.workspace(site.operator, "Other")
    document = f"{base(ws)}/{ids['document_id']}"
    for method, path, body in [
        ("GET", f"{document}/file", None),
        ("DELETE", document, None),
        ("POST", f"{document}/versions", {"file_name": "x.txt", "no_patient_data": True}),
        ("GET", f"{document}/versions/{ids['version_id']}/ocr", None),
    ]:
        answer = await stranger.http.request(method, path, json=body)
        assert answer.status_code == 404, (method, path)
    # Their own workspace's address with this document's ID finds nothing either.
    theirs = await stranger.http.get(f"{base(other_ws)}/{ids['document_id']}/file")
    assert theirs.status_code == 404
    assert (await boss.http.get(f"{document}/file")).status_code == 200


# Deletion


async def scan_with_ocr(site, workspace_id, boss, content):
    """Upload a scan, approve its OCR through the API, and process it."""
    ids = await upload(boss, workspace_id, "scan.pdf", content)
    await process(site, workspace_id)
    address = f"{base(workspace_id)}/{ids['document_id']}/versions/{ids['version_id']}/ocr"
    estimate = (await boss.http.get(address)).json()
    assert estimate["blocked"] is None, estimate
    approved = await boss.http.post(
        f"{address}/approve", json={"expected_pages": estimate["to_bill"]}
    )
    assert approved.status_code == 200, approved.text
    await process(site, workspace_id)
    return ids


async def test_deletion_removes_file_text_vectors_and_ocr_cache(site):
    ws, boss = site.workspace_id, site.boss
    workspace_id = uuid.UUID(ws)
    other_ws, other_boss = await site.world.workspace(site.operator, "Other")
    for each in (workspace_id, uuid.UUID(other_ws)):
        await ocr_ready(site.services.database, site.services.box, each)
    content = samples.scan_pdf(3, {1: ENGLISH_PAGE[:120]})
    ids = await scan_with_ocr(site, ws, boss, content)
    await scan_with_ocr(site, other_ws, other_boss, content)
    version_id = uuid.UUID(ids["version_id"])
    key = f"{ws}/{version_id}"
    assert site.services.files.local_path(key).exists()
    assert len(await rows(site, OcrCache)) == 2
    assert await points(site, version_id)
    assert await found(site, "Simulated text of scanned page 2")

    answer = await boss.http.delete(f"{base(ws)}/{ids['document_id']}")
    assert answer.status_code == 204
    # Search access and downloads end at once, before the ledger has done anything.
    assert all("scanned page" not in text for text in await found(site, "scanned page 2"))
    assert (await boss.http.get(f"{base(ws)}/{ids['document_id']}/file")).status_code == 404
    assert ids["document_id"] not in {d["id"] for d in (await boss.http.get(base(ws))).json()}
    assert (await boss.http.delete(f"{base(ws)}/{ids['document_id']}")).status_code == 404

    await process(site)
    assert not site.services.files.local_path(key).exists()
    assert await points(site, version_id) == []
    for model in (Page, Chunk, OcrCache, DocumentVersion, Document):
        assert await rows(site, model) == [], model.__name__
    ledger = await rows(site, DeletionLedger)
    assert {e.target_type for e in ledger} == {"document", "version"}
    assert all(e.completed_at and e.attempts == 0 for e in ledger)
    assert (await boss.http.get(f"{base(ws)}/deletions")).json() == []
    audit = await rows(site, AuditLog, action="document.deleted")
    assert [a.target_id for a in audit] == [uuid.UUID(ids["document_id"])]

    # The other workspace's copy of the same file, and its cache, are untouched.
    assert len(await rows(site, OcrCache, workspace_id=other_ws)) == 2
    assert await rows(site, Page, workspace_id=other_ws)


async def test_the_ocr_cache_stays_while_another_version_has_the_same_file(site):
    ws, boss = site.workspace_id, site.boss
    await ocr_ready(site.services.database, site.services.box, uuid.UUID(ws))
    content = samples.scan_pdf(2, {1: ENGLISH_PAGE[:120]})
    first = await scan_with_ocr(site, ws, boss, content)
    second = await scan_with_ocr(site, ws, boss, content)
    sha = hashlib.sha256(content).hexdigest()
    assert [c.file_sha256 for c in await rows(site, OcrCache)] == [sha]

    await boss.http.delete(f"{base(ws)}/{first['document_id']}")
    await process(site)
    assert len(await rows(site, OcrCache)) == 1
    await boss.http.delete(f"{base(ws)}/{second['document_id']}")
    await process(site)
    assert await rows(site, OcrCache) == []


async def test_versions_on_their_way_can_be_deleted_but_not_the_searchable_one(site):
    ws, boss = site.workspace_id, site.boss
    first = await upload(boss, ws, "hours.txt", ENGLISH_PAGE.encode())
    await process(site)
    document = f"{base(ws)}/{first['document_id']}"
    searchable = await boss.http.delete(f"{document}/versions/{first['version_id']}")
    assert (searchable.status_code, searchable.json()["detail"]) == (409, "version_is_searchable")

    second = await upload(
        boss, ws, "new.txt", ARABIC_PAGE.encode(), document_id=first["document_id"]
    )
    assert (
        await boss.http.delete(f"{document}/versions/{second['version_id']}")
    ).status_code == 204
    # The cancelled version is gone from view and never processed.
    assert (await boss.http.get(document)).json()["version_id"] == first["version_id"]
    await process(site)
    assert await rows(site, DocumentVersion, id=uuid.UUID(second["version_id"])) == []
    assert not site.services.files.local_path(f"{ws}/{second['version_id']}").exists()
    assert any("clinic opens" in text for text in await found(site, ENGLISH_PAGE))
    # With it gone, a new replacement may start.
    third = await boss.http.post(
        f"{document}/versions", json={"file_name": "third.txt", "no_patient_data": True}
    )
    assert third.status_code == 201


async def test_reservations_are_cancelled_by_deletion(site):
    ws, boss = site.workspace_id, site.boss
    made = await boss.http.post(
        base(ws), json={"file_name": "late.txt", "visibility": "public", "no_patient_data": True}
    )
    ids = made.json()
    assert (await boss.http.delete(f"{base(ws)}/{ids['document_id']}")).status_code == 204
    answer = await boss.http.put(
        f"{base(ws)}/{ids['document_id']}/versions/{ids['version_id']}/file",
        content=ENGLISH_PAGE.encode(),
    )
    assert answer.status_code == 410
    await process(site)
    assert await rows(site, Document) == []


# OCR through the API


async def test_only_admins_estimate_approve_or_skip_ocr(site):
    ws, boss = site.workspace_id, site.boss
    await ocr_ready(site.services.database, site.services.box, uuid.UUID(ws))
    ids = await upload(boss, ws, "scan.pdf", samples.scan_pdf(2, {1: ENGLISH_PAGE[:120]}))
    await process(site)
    staff = await site.world.join(boss, ws, "staff")
    address = f"{base(ws)}/{ids['document_id']}/versions/{ids['version_id']}/ocr"
    assert (await staff.http.get(address)).status_code == 403
    assert (
        await staff.http.post(f"{address}/approve", json={"expected_pages": 1})
    ).status_code == 403
    assert (await staff.http.post(f"{address}/skip")).status_code == 403

    estimate = (await boss.http.get(address)).json()
    assert (estimate["pages"], estimate["to_bill"], estimate["month_left"]) == (1, 1, 2000)
    wrong = await boss.http.post(f"{address}/approve", json={"expected_pages": 5})
    assert (wrong.status_code, wrong.json()["detail"]) == (409, "estimate_changed")
    skipped = await boss.http.post(f"{address}/skip")
    assert skipped.status_code == 200, skipped.text
    await process(site)
    document = (await boss.http.get(f"{base(ws)}/{ids['document_id']}")).json()
    assert document["state"] == "searchable"
    assert await rows(site, AuditLog, action="document.ocr_declined")


async def test_strict_mode_refuses_ocr_approval(site):
    ws, boss = site.workspace_id, site.boss
    await ocr_ready(site.services.database, site.services.box, uuid.UUID(ws))
    ids = await upload(boss, ws, "scan.pdf", samples.scan_pdf(2, {1: ENGLISH_PAGE[:120]}))
    await process(site)
    changed = await site.operator.http.patch(
        f"/api/operator/workspaces/{ws}", json={"strict_local_only": True}
    )
    assert changed.status_code == 204
    address = f"{base(ws)}/{ids['document_id']}/versions/{ids['version_id']}/ocr"
    assert (await boss.http.get(address)).json()["blocked"] == "strict_local_only"
    answer = await boss.http.post(f"{address}/approve", json={"expected_pages": 1})
    assert (answer.status_code, answer.json()["detail"]) == (403, "strict_local_only")


# What the screen shows


async def test_the_list_reports_real_page_progress(site):
    ws, boss = site.workspace_id, site.boss
    await ocr_ready(site.services.database, site.services.box, uuid.UUID(ws))
    ids = await upload(boss, ws, "scan.pdf", samples.scan_pdf(4, {1: ENGLISH_PAGE[:120]}))
    address = f"{base(ws)}/{ids['document_id']}"

    queued = (await boss.http.get(address)).json()
    assert (queued["state"], queued["page_count"], queued["pages_read"]) == ("queued", 4, 0)

    await process(site)
    paused = (await boss.http.get(address)).json()
    # Four pages read, three of them scans that wait for the admin's approval.
    assert (paused["state"], paused["pages_read"], paused["ocr_waiting"], paused["ocr_low"]) == (
        "awaiting_ocr",
        4,
        3,
        0,
    )
    assert paused["error"] == "ocr_needed"

    estimate = (await boss.http.get(f"{address}/versions/{ids['version_id']}/ocr")).json()
    await boss.http.post(
        f"{address}/versions/{ids['version_id']}/ocr/approve",
        json={"expected_pages": estimate["to_bill"]},
    )
    # Approved but not claimed yet: the version still says it waits for OCR, and the screen has
    # to know that the approval went through, or it would offer the approval again.
    approved = (await boss.http.get(address)).json()
    assert (approved["state"], approved["ocr_approved"], approved["ocr_waiting"]) == (
        "awaiting_ocr",
        True,
        3,
    )
    assert paused["ocr_approved"] is False
    await process(site)
    done = (await boss.http.get(address)).json()
    assert done["ocr_approved"] is False
    assert (done["state"], done["pages_read"], done["ocr_waiting"], done["error"]) == (
        "searchable",
        4,
        0,
        None,
    )
    listed = (await boss.http.get(base(ws))).json()
    assert [(row["pages_read"], row["ocr_waiting"]) for row in listed] == [(4, 0)]


async def test_low_confidence_pages_are_counted_for_the_admin(site):
    ws, boss = site.workspace_id, site.boss
    await ocr_ready(site.services.database, site.services.box, uuid.UUID(ws))
    site.worker.ocr.ocr.confidence = OcrResult.LOW
    ids = await scan_with_ocr(site, ws, boss, samples.scan_pdf(3, {1: ENGLISH_PAGE[:120]}))
    listed = (await boss.http.get(f"{base(ws)}/{ids['document_id']}")).json()
    assert (listed["state"], listed["ocr_low"]) == ("searchable", 2)
    estimate = await boss.http.get(
        f"{base(ws)}/{ids['document_id']}/versions/{ids['version_id']}/ocr"
    )
    assert estimate.json()["low_confidence_pages"] == [2, 3]


async def test_staff_and_clients_are_refused_by_every_admin_route_not_just_hidden(site):
    """The documents screen shows admins only, but the API is what decides. Every route the
    screen uses, and the OCR model settings, answer 403 to staff and to clients, and nothing
    they try changes anything."""
    ws, boss = site.workspace_id, site.boss
    ids = await upload(boss, ws, "hours.txt", ENGLISH_PAGE.encode())
    await process(site)
    document, version = ids["document_id"], ids["version_id"]
    one = f"{base(ws)}/{document}"
    attempts = [
        ("get", base(ws), None),
        ("get", f"{base(ws)}/deletions", None),
        ("post", base(ws), {"file_name": "x.txt", "visibility": "public", "no_patient_data": True}),
        ("post", f"{one}/versions", {"file_name": "x.txt", "no_patient_data": True}),
        ("delete", one, None),
        ("delete", f"{one}/versions/{version}", None),
        ("put", f"{one}/versions/{version}/file", None),
        ("get", f"{one}/versions/{version}/ocr", None),
        ("post", f"{one}/versions/{version}/ocr/approve", {"expected_pages": 1}),
        ("post", f"{one}/versions/{version}/ocr/skip", None),
        ("get", f"/api/workspaces/{ws}/ocr", None),
        ("put", f"/api/workspaces/{ws}/ocr", {"provider": "openai", "model": "x"}),
    ]
    for role in ("staff", "client"):
        person = await site.world.join(boss, ws, role)
        for method, address, body in attempts:
            call = getattr(person.http, method)
            answer = await (call(address, json=body) if body is not None else call(address))
            assert answer.status_code == 403, (role, method, address, answer.status_code)
    after = await boss.http.get(base(ws))
    assert [d["id"] for d in after.json()] == [document]
    assert not (await boss.http.get(f"{base(ws)}/deletions")).json()
