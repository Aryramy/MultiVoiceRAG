"""Operator commands.

python -m app.cli create-operator you@example.com
    No password is typed or printed. The operator gets a link to choose one.
python -m app.cli rotate-keys
    After changing the master key, re-encrypt what the old one protected.
python -m app.cli replay-deletions
    After restoring a backup, carry out every entry of the deletion ledger again, so nothing
    deleted since the backup comes back. Stop the API first: embedded Qdrant allows one process.
python -m app.cli fetch-embedding-model
    Downloads the embedding model's files from their pinned revision, checking each hash. Not
    needed on the laptop, which uses fake embeddings.
python -m app.cli reindex [--read-files]
    Moves saved passages into the current embedding space and collection layout, with no
    parsing or OCR. Needed once after upgrading to Phase 4. Stop the API first.
    With --read-files the stored PDF and Word files are read again before, without OCR. Needed
    once for documents saved before tables were read row by row.
"""

import argparse
import asyncio
import secrets

from fastapi_users.exceptions import UserAlreadyExists
from sqlalchemy import select

from app.adapters.embedding_models import MODELS
from app.adapters.embeddings import build_embedder
from app.adapters.files import build_files
from app.adapters.mailer import build_mailer
from app.adapters.model_files import fetch_model
from app.adapters.vector_store import build_vector_store
from app.adapters.verifier_models import VERIFIERS
from app.core.config import Settings
from app.core.crypto import build_box
from app.core.rotation import Result, rotate
from app.core.users import NewUser, UserManager
from app.db.models import Workspace
from app.db.session import Database, Scope
from app.ingestion.deletion import Deleter
from app.ingestion.reindex import Moved, reindex
from app.ingestion.reread import Reread, reread


async def create_operator(settings: Settings, email: str) -> bool:
    database = Database(settings.database_url)
    try:
        async with database.session() as session:
            manager = UserManager(session, settings, build_mailer(settings))
            account = NewUser(
                email=email,
                password=secrets.token_urlsafe(48),
                is_superuser=True,
                is_verified=True,
            )
            try:
                user = await manager.create(account)
            except UserAlreadyExists:
                return False
            await manager.forgot_password(user)
            return True
    finally:
        await database.close()


async def rotate_keys(settings: Settings) -> Result:
    database = Database(settings.database_url)
    try:
        return await rotate(database, build_box(settings))
    finally:
        await database.close()


async def replay_deletions(settings: Settings) -> int:
    """Every ledger entry again, one workspace at a time so row-level security stays on."""
    database = Database(settings.database_url)
    vectors = build_vector_store(settings)
    try:
        async with database.session(Scope(operator=True)) as session:
            workspaces = (await session.scalars(select(Workspace.id))).all()
        deleter = Deleter(database, build_files(settings), vectors)
        return sum([await deleter.run_workspace(w, replay=True) for w in workspaces])
    finally:
        await vectors.close()
        await database.close()


async def reindex_passages(settings: Settings, read_files: bool) -> tuple[Reread | None, Moved]:
    database = Database(settings.database_url)
    vectors = build_vector_store(settings)
    try:
        read = await reread(database, build_files(settings), settings) if read_files else None
        return read, await reindex(database, vectors, build_embedder(settings))
    finally:
        await vectors.close()
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create-operator").add_argument("email")
    again = commands.add_parser(
        "reindex", help="Cut saved pages again and move passages into the current search layout"
    )
    again.add_argument(
        "--read-files", action="store_true", help="Read the stored PDF and Word files again before"
    )
    commands.add_parser("rotate-keys", help="Re-encrypt secrets with the current master key")
    commands.add_parser("replay-deletions", help="Repeat every deletion after a restore")
    commands.add_parser(
        "fetch-embedding-model",
        help="Download the embedding model's files (about 2.3 GB) into VR_EMBEDDING_MODEL_DIR",
    )
    commands.add_parser(
        "fetch-verifier-model",
        help="Download the entailment model's files into VR_EMBEDDING_MODEL_DIR",
    )
    args = parser.parse_args()
    settings = Settings()
    if args.command == "fetch-embedding-model":
        directory = settings.embedding_model_dir or settings.data_dir / "models"
        spec = MODELS[settings.embedding_model]
        print(f"Model files are in {fetch_model(directory, spec, print)}.")
        return
    if args.command == "fetch-verifier-model":
        directory = settings.embedding_model_dir or settings.data_dir / "models"
        spec = VERIFIERS[settings.verifier_model]
        print(f"Model files are in {fetch_model(directory, spec, print)}.")
        return
    if args.command == "reindex":
        read, moved = asyncio.run(reindex_passages(settings, args.read_files))
        if read:
            print(f"Files with changed text: {read.versions}. Pages: {read.pages}.")
            if read.left:
                print(f"Files to upload again, because they could not be read again: {read.left}.")
        print(f"Versions moved: {moved.versions}. Passages: {moved.passages}.")
        print(f"Versions cut again: {moved.recut}. Passages: {moved.before} to {moved.after}.")
        return
    if args.command == "replay-deletions":
        print(f"Deletions repeated: {asyncio.run(replay_deletions(settings))}.")
        return
    if args.command == "rotate-keys":
        result = asyncio.run(rotate_keys(settings))
        print(f"Re-encrypted: {result.rotated}. Still on an old key: {result.failed}.")
        if result.failed:
            raise SystemExit("Keep the old master keys: some values could not be read.")
        return
    if not asyncio.run(create_operator(settings, args.email)):
        raise SystemExit("That email already has an account.")
    where = "by email" if settings.hosted else f"to {settings.data_dir / 'outbox'}"
    print(f"Operator created. The link to choose a password was sent {where}.")


if __name__ == "__main__":
    main()
