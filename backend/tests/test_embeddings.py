"""The local embedding model's code, tested without the model: a stand-in session and tokenizer,
and a stand-in server for the download. The real model runs only in the benchmark workflow."""

import asyncio
import dataclasses
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from app.adapters import embedding_models, embeddings, model_files
from app.adapters.embedding_models import BGE_M3, MODELS, ModelSpec, RemoteFile
from app.adapters.embeddings import (
    FakeEmbedder,
    LocalOnnxEmbedder,
    ModelNotInstalled,
    build_embedder,
)
from app.core.config import EmbeddingBackend, Settings
from tests.conftest import MASTER_KEY

APP = Path(embeddings.__file__).parents[1]


def settings_for(backend: EmbeddingBackend, tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        database_url="sqlite+aiosqlite:///:memory:",
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        embedding_backend=backend,
    )


# Choosing and guarding the backend


def test_the_backend_is_chosen_by_setting(tmp_path):
    assert isinstance(build_embedder(settings_for(EmbeddingBackend.FAKE, tmp_path)), FakeEmbedder)
    local = build_embedder(settings_for(EmbeddingBackend.LOCAL, tmp_path))
    assert isinstance(local, LocalOnnxEmbedder)
    assert (local.provider, local.model, local.dimension) == ("local", "bge-m3", 1024)


def test_every_backend_stays_on_this_machine(tmp_path):
    """A model run here makes no outside call, so it needs no Permit and `strict_local_only`
    never blocks it. An embedder that did call out would have to take a Permit from the gate, so
    no backend may have another provider name until it does."""
    for backend in EmbeddingBackend:
        assert build_embedder(settings_for(backend, tmp_path)).provider in {"fake", "local"}


def test_embedding_code_cannot_reach_the_network_or_the_providers():
    for name in ("embeddings.py", "embedding_models.py", "verifiers.py", "verifier_models.py"):
        source = (APP / "adapters" / name).read_text(encoding="utf-8")
        assert not re.search(r"httpx|requests|urllib|socket|app\.providers|safe_http", source), name


def test_only_the_cli_downloads_models():
    users = [
        path.relative_to(APP).as_posix()
        for path in APP.rglob("*.py")
        if "model_files" in path.read_text(encoding="utf-8") and path.name != "model_files.py"
    ]
    # The embedder and verifier only check that files are present. The worker and the API never
    # download.
    assert sorted(users) == ["adapters/embeddings.py", "adapters/verifiers.py", "cli.py"]
    for name in ("embeddings.py", "verifiers.py"):
        assert "fetch_model" not in (APP / "adapters" / name).read_text(encoding="utf-8")


def test_models_are_pinned_and_open_source():
    for spec in MODELS.values():
        assert re.fullmatch(r"[0-9a-f]{40}", spec.revision), spec.name
        assert spec.license == "MIT"
        assert all(f.sha256 is None or len(f.sha256) == 64 for f in spec.files)
        assert {spec.model_file, spec.tokenizer_file} <= {f.name for f in spec.files}
        assert spec.url(spec.files[0]).startswith(f"https://huggingface.co/{spec.repo}/resolve/")


async def test_a_missing_model_is_reported_not_guessed(tmp_path):
    embedder = LocalOnnxEmbedder(BGE_M3, tmp_path)
    with pytest.raises(ModelNotInstalled):
        await embedder.embed(["text"])
    assert await embedder.embed([]) == []


# Running the model, with stand-ins


class FakeTokenizer:
    """Every text becomes as many tokens as it has characters, all carrying that length. Takes
    the arguments the real compiled tokenizer (tokenizers 1.0) takes."""

    def encode_batch(self, texts, padding=None, truncation=None):
        assert padding is None and truncation is None
        return [SimpleNamespace(ids=[len(t)] * len(t)) for t in texts]

    def token_to_id(self, token):
        return 1 if token == "<pad>" else None


class SpecialTokenizer(FakeTokenizer):
    """Like the real ones: a start token (0) first and an end token (2) last."""

    def encode_batch(self, texts, padding=None, truncation=None):
        return [SimpleNamespace(ids=[0, *[7] * len(t), 2]) for t in texts]


class FakeSession:
    def __init__(self, names):
        self.names, self.calls = names, []

    def run(self, _, feed):
        self.calls.append(feed)
        ids = feed["input_ids"].astype(np.float32)
        # Token t of text b is [ids, ids+1, ids+2, ids+3].
        hidden = ids[:, :, None] + np.arange(4, dtype=np.float32)
        return [hidden if name == "last_hidden_state" else hidden[:, 0] for name in self.names]


def embedder_with(pooling: str, names=("last_hidden_state",), batch_size=2):
    spec = dataclasses.replace(BGE_M3, dimension=4, pooling=pooling)
    embedder = LocalOnnxEmbedder(spec, Path("."), batch_size=batch_size)
    session = FakeSession(list(names))
    embedder._loaded = (session, FakeTokenizer(), ["input_ids", "attention_mask"], list(names))
    return embedder, session


def close(found, expected):
    np.testing.assert_allclose(found, expected, rtol=1e-5)


def unit(vector):
    vector = np.array(vector, dtype=np.float64)
    return (vector / np.linalg.norm(vector)).tolist()


async def test_results_come_back_in_order_whatever_the_batching():
    embedder, session = embedder_with("cls")
    texts = ["a" * 9, "b", "c" * 5, "d" * 3, "e" * 7]
    vectors = await embedder.embed(texts)
    close(vectors, [unit([len(t) + k for k in range(4)]) for t in texts])
    # Five texts in batches of two, shortest together: only the last batch has padding.
    assert [f["input_ids"].shape for f in session.calls] == [(2, 3), (2, 7), (1, 9)]
    assert all(f["attention_mask"].dtype == np.int64 for f in session.calls)


async def test_long_texts_are_cut_but_keep_their_closing_token():
    embedder, session = embedder_with("cls", batch_size=8)
    embedder._max_tokens = 4
    assert embedder._truncate([5, 6, 7, 8, 9, 2]) == [5, 6, 7, 2]
    assert embedder._truncate([5, 6, 2]) == [5, 6, 2]
    await embedder.embed(["a" * 50, "b" * 2])
    assert session.calls[0]["input_ids"].shape == (2, 4)


async def test_mean_pooling_ignores_padding():
    embedder, _ = embedder_with("mean", batch_size=8)
    short, long = "ab", "abcdef"
    vectors = await embedder.embed([short, long])
    # Both texts carry their own length in every token, so the average is that length.
    close(vectors, [unit([2 + k for k in range(4)]), unit([6 + k for k in range(4)])])


async def test_a_model_that_already_pools_is_used_as_it_is():
    embedder, _ = embedder_with("cls", names=("dense_vecs", "colbert_vecs"))
    close(await embedder.embed(["abc"]), [unit([3 + k for k in range(4)])])


async def test_a_wrong_dimension_is_an_error_not_a_silent_mix():
    embedder, _ = embedder_with("cls")
    embedder.dimension = 1024
    embedder.spec = dataclasses.replace(embedder.spec, dimension=1024)
    with pytest.raises(ValueError, match="1024"):
        await embedder.embed(["abc"])


async def test_queries_and_passages_use_their_own_prefix():
    spec = dataclasses.replace(
        BGE_M3, dimension=4, passage_prefix="passage: ", query_prefix="query: "
    )
    embedder = LocalOnnxEmbedder(spec, Path("."))
    embedder._loaded = (
        FakeSession(["last_hidden_state"]),
        FakeTokenizer(),
        ["input_ids", "attention_mask"],
        ["last_hidden_state"],
    )
    close(await embedder.embed(["x"]), [unit([10 + k for k in range(4)])])
    close(await embedder.embed_queries(["x"]), [unit([8 + k for k in range(4)])])


# Downloading

CONTENT = {"big.bin": b"0123456789" * 50, "small.json": b"{}"}
SPEC = ModelSpec(
    name="tiny",
    repo="example/tiny",
    revision="a" * 40,
    license="MIT",
    dimension=4,
    pooling="cls",
    passage_prefix="",
    query_prefix="",
    model_file="big.bin",
    tokenizer_file="small.json",
    files=(
        RemoteFile(
            "onnx/big.bin", len(CONTENT["big.bin"]), hashlib.sha256(CONTENT["big.bin"]).hexdigest()
        ),
        RemoteFile("onnx/small.json", 2, None),
    ),
)


class Server:
    def __init__(self, content=None, status=200):
        self.content, self.status, self.requested = content or CONTENT, status, []

    def transport(self):
        def answer(request: httpx.Request) -> httpx.Response:
            self.requested.append(str(request.url))
            name = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(self.status, content=self.content.get(name, b""))

        return httpx.MockTransport(answer)


def test_download_checks_and_installs_each_file(tmp_path):
    server = Server()
    folder = model_files.fetch_model(tmp_path, SPEC, transport=server.transport())
    assert (folder / "big.bin").read_bytes() == CONTENT["big.bin"]
    assert server.requested == [
        f"https://huggingface.co/example/tiny/resolve/{'a' * 40}/onnx/big.bin",
        f"https://huggingface.co/example/tiny/resolve/{'a' * 40}/onnx/small.json",
    ]
    assert model_files.is_complete(tmp_path, SPEC)
    # A second run finds everything and asks for nothing.
    again = Server()
    model_files.fetch_model(tmp_path, SPEC, transport=again.transport())
    assert again.requested == []


@pytest.mark.parametrize(
    "content",
    [
        {"big.bin": b"x" * 500, "small.json": b"{}"},  # Right size, wrong hash.
        {"big.bin": CONTENT["big.bin"][:-1], "small.json": b"{}"},  # Cut short.
    ],
)
def test_a_bad_download_leaves_no_file_that_looks_complete(tmp_path, content):
    with pytest.raises(model_files.DownloadFailed):
        model_files.fetch_model(tmp_path, SPEC, transport=Server(content).transport())
    assert list((tmp_path / "tiny").iterdir()) == []
    assert not model_files.is_complete(tmp_path, SPEC)


def test_a_server_error_is_reported(tmp_path):
    with pytest.raises(model_files.DownloadFailed, match="503"):
        model_files.fetch_model(tmp_path, SPEC, transport=Server(status=503).transport())
    assert list((tmp_path / "tiny").iterdir()) == []


def test_pinned_modules_import_without_the_optional_packages():
    """The laptop does not install onnxruntime or tokenizers; importing the adapters must work."""
    assert asyncio.iscoroutinefunction(embeddings.LocalOnnxEmbedder.embed)
    assert embedding_models.BGE_M3.dimension == 1024


async def test_long_arabic_and_english_keep_both_special_tokens_and_a_matching_mask():
    embedder, session = embedder_with("cls", batch_size=8)
    embedder._max_tokens = 16
    arabic = "يفتح المركز أبوابه في الثامنة صباحا. " * 40
    english = "The clinic opens at eight in the morning. " * 40
    short = "ok"
    for text in (arabic, english, short):
        tokens = embedder._encode(SpecialTokenizer(), [text])[0]
        assert tokens[0] == 0 and tokens[-1] == 2, text[:10]
        assert len(tokens) <= 16
    embedder._loaded = (
        session,
        SpecialTokenizer(),
        ["input_ids", "attention_mask"],
        ["last_hidden_state"],
    )
    await embedder.embed([arabic, english, short])
    for feed in session.calls:
        ids, mask = feed["input_ids"], feed["attention_mask"]
        for row in range(len(ids)):
            real = ids[row][mask[row] == 1]
            # Mask covers exactly the real tokens, starts at the start token, ends at the end
            # token, and everything after it is padding.
            assert real[0] == 0 and real[-1] == 2
            assert mask[row].sum() == len(real) == int((ids[row] != 1).sum())
            assert (mask[row][len(real) :] == 0).all()
        assert ids.shape[1] <= 16
