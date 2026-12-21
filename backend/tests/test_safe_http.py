"""Attacks on admin-supplied endpoints. A failure here blocks release."""

import asyncio
import datetime
import ssl

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.core.safe_http import SafeClient, Unreachable, UnsafeEndpoint

KEY = "sk-test-0123456789"
HEADERS = {"Authorization": f"Bearer {KEY}"}
PUBLIC = "93.184.216.34"


def resolves_to(*addresses):
    async def resolver(host, port):
        return list(addresses)

    return resolver


class Recorder:
    """Stands in for the network and remembers what would have been sent."""

    def __init__(self, answer: httpx.Response | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = answer

    def transport(self) -> httpx.MockTransport:
        def handle(request):
            self.requests.append(request)
            return self.answer or httpx.Response(200, stream=httpx.ByteStream(b"{}"))

        return httpx.MockTransport(handle)


def client(*addresses, allow_private=False, answer=None, **options):
    recorder = Recorder(answer)
    safe = SafeClient(
        allow_private,
        resolver=resolves_to(*addresses),
        transport=recorder.transport(),
        **options,
    )
    return safe, recorder


BLOCKED = {
    "private 10": "10.0.0.5",
    "private 172": "172.16.3.4",
    "private 192": "192.168.1.1",
    "carrier nat": "100.64.0.1",
    "loopback": "127.0.0.1",
    "loopback other": "127.9.9.9",
    "loopback v6": "::1",
    "unspecified": "0.0.0.0",
    "unspecified v6": "::",
    "this network": "0.1.2.3",
    "link local": "169.254.10.10",
    "link local v6": "fe80::1",
    "link local zoned": "fe80::1%12",
    "unique local v6": "fd12:3456::1",
    "site local v6": "fec0::1",
    "metadata": "169.254.169.254",
    "metadata ecs": "169.254.170.2",
    "metadata azure": "168.63.129.16",
    "metadata alibaba": "100.100.100.200",
    "metadata v6": "fd00:ec2::254",
    "mapped loopback": "::ffff:127.0.0.1",
    "mapped metadata": "::ffff:169.254.169.254",
    "mapped private": "::ffff:10.0.0.1",
    "6to4 private": "2002:0a00:0001::1",
    "nat64 loopback": "64:ff9b::7f00:1",
    "compatible loopback": "::7f00:1",
    "multicast": "224.0.0.1",
    "broadcast": "255.255.255.255",
    "documentation": "203.0.113.5",
}


@pytest.mark.parametrize("address", BLOCKED.values(), ids=BLOCKED.keys())
async def test_addresses_that_are_not_public_are_blocked(address):
    safe, sent = client(address)
    with pytest.raises(UnsafeEndpoint):
        await safe.get("https://endpoint.example/v1/models", HEADERS)
    assert sent.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/v1",
        "https://[::1]/v1",
        "https://[::ffff:169.254.169.254]/v1",
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/v1",
        "https://2130706433/v1",
    ],
)
async def test_literal_and_disguised_addresses_are_blocked_by_the_real_resolver(url):
    sent = Recorder()
    safe = SafeClient(transport=sent.transport())
    with pytest.raises((UnsafeEndpoint, Unreachable)):
        await safe.get(url, HEADERS)
    assert sent.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "http://endpoint.example/v1",
        "ftp://endpoint.example/v1",
        "file:///etc/passwd",
        "https://user:pass@endpoint.example/v1",
        "https://endpoint.example/v1?next=1",
        "https://endpoint.example/v1#part",
        "https://",
        "not a url",
    ],
)
async def test_unsafe_urls_are_refused(url):
    safe, sent = client(PUBLIC)
    with pytest.raises(UnsafeEndpoint):
        await safe.get(url, HEADERS)
    assert sent.requests == []


async def test_one_private_answer_among_public_ones_blocks_the_name():
    safe, sent = client(PUBLIC, "10.0.0.1")
    with pytest.raises(UnsafeEndpoint):
        await safe.get("https://endpoint.example/v1", HEADERS)
    assert sent.requests == []


async def test_dns_rebinding_cannot_change_the_address_after_the_check():
    """A name that answers differently the second time is only ever asked once."""
    answers = [[PUBLIC], ["127.0.0.1"]]
    asked = []

    async def rebinding(host, port):
        asked.append(host)
        return answers[min(len(asked), 2) - 1]

    sent = Recorder()
    safe = SafeClient(resolver=rebinding, transport=sent.transport())
    await safe.get("https://endpoint.example:8443/v1/models", HEADERS)
    request = sent.requests[0]
    assert asked == ["endpoint.example"]
    assert request.url.host == PUBLIC and request.url.port == 8443
    assert request.headers["host"] == "endpoint.example:8443"
    assert request.extensions["sni_hostname"] == "endpoint.example"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_redirects_are_refused_not_followed(status):
    answer = httpx.Response(status, headers={"Location": "https://169.254.169.254/"})
    safe, sent = client(PUBLIC, answer=answer)
    with pytest.raises(UnsafeEndpoint) as error:
        await safe.get("https://endpoint.example/v1", HEADERS)
    assert error.value.code == "endpoint_redirect"
    assert len(sent.requests) == 1


async def test_large_and_compressed_answers_are_refused():
    big = httpx.Response(200, stream=httpx.ByteStream(b"x" * 101))
    safe, _ = client(PUBLIC, answer=big, max_bytes=100)
    with pytest.raises(Unreachable):
        await safe.get("https://endpoint.example/v1", HEADERS)
    packed = httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b""))
    safe, _ = client(PUBLIC, answer=packed)
    with pytest.raises(Unreachable):
        await safe.get("https://endpoint.example/v1", HEADERS)


async def test_a_slow_name_or_server_times_out():
    async def slow(host, port):
        await asyncio.sleep(5)
        return [PUBLIC]

    with pytest.raises(Unreachable):
        await SafeClient(resolver=slow, seconds=0.05).get("https://endpoint.example/v1", HEADERS)


async def test_library_errors_do_not_carry_the_key():
    def explode(request):
        raise RuntimeError(f"Illegal header value {request.headers['authorization']}")

    safe = SafeClient(resolver=resolves_to(PUBLIC), transport=httpx.MockTransport(explode))
    with pytest.raises(Unreachable) as error:
        await safe.get("https://endpoint.example/v1", HEADERS)
    assert KEY not in str(error.value)
    assert error.value.__cause__ is None and error.value.__suppress_context__


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.9", "fd12::1", "::1"])
async def test_private_addresses_work_only_when_the_instance_allows_them(address):
    safe, sent = client(address, allow_private=True)
    status, _ = await safe.get("https://models.internal/v1", HEADERS)
    assert status == 200 and len(sent.requests) == 1


@pytest.mark.parametrize(
    "address", ["169.254.169.254", "fd00:ec2::254", "168.63.129.16", "fe80::1", "0.0.0.0"]
)
async def test_metadata_stays_blocked_when_private_addresses_are_allowed(address):
    safe, sent = client(address, allow_private=True)
    with pytest.raises(UnsafeEndpoint):
        await safe.get("https://models.internal/v1", HEADERS)
    assert sent.requests == []


async def test_a_post_gets_the_same_checks_and_is_sent_to_the_checked_address():
    safe, sent = client(PUBLIC)
    status, body = await safe.post("https://endpoint.example/v1/chat", HEADERS, b'{"a": 1}')
    assert (status, body) == (200, b"{}")
    [request] = sent.requests
    assert request.method == "POST" and request.content == b'{"a": 1}'
    assert request.url.host == PUBLIC and request.headers["host"] == "endpoint.example"

    blocked, nothing = client("169.254.169.254")
    with pytest.raises(UnsafeEndpoint):
        await blocked.post("https://endpoint.example/v1/chat", HEADERS, b"{}")
    answer = httpx.Response(307, headers={"Location": "https://169.254.169.254/"})
    redirected, once = client(PUBLIC, answer=answer)
    with pytest.raises(UnsafeEndpoint):
        await redirected.post("https://endpoint.example/v1/chat", HEADERS, b"{}")
    assert nothing.requests == [] and len(once.requests) == 1


async def test_a_post_is_never_sent_twice():
    """Only a refused connection moves on to the next address: the request never left."""
    tried = []

    def handle(request):
        tried.append(request.url.host)
        if request.url.host == "93.184.216.35":
            raise httpx.ConnectError("refused")
        raise httpx.ReadTimeout("no answer")

    safe = SafeClient(
        resolver=resolves_to("93.184.216.35", PUBLIC, "93.184.216.36"),
        transport=httpx.MockTransport(handle),
    )
    with pytest.raises(Unreachable):
        await safe.post("https://endpoint.example/v1/chat", HEADERS, b"{}")
    assert tried == ["93.184.216.35", PUBLIC]


@pytest.fixture
async def tls_server(tmp_path):
    """A real HTTPS server on loopback whose certificate names only endpoint.test."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "endpoint.test")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("endpoint.test")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "cert.pem").write_bytes(pem)
    (tmp_path / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_side = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_side.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=server_side)
    trusted = ssl.create_default_context(cadata=pem.decode())
    yield server.sockets[0].getsockname()[1], trusted
    server.close()


async def test_the_certificate_is_checked_against_the_host_name(tls_server):
    port, trusted = tls_server
    safe = SafeClient(True, resolver=resolves_to("127.0.0.1"), verify=trusted, seconds=5)
    assert await safe.get(f"https://endpoint.test:{port}/", {}) == (200, b"ok")
    with pytest.raises(Unreachable):
        await safe.get(f"https://other.test:{port}/", {})
