"""The only way to call an address an admin supplied (server-side request forgery protection).

The name is resolved once, every answer is checked, and the connection goes to a checked
address. The certificate is still checked against the host name.

Errors carry a short code only: library messages can repeat headers, which hold API keys.
"""

import asyncio
import ipaddress
import socket
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager

import httpx

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Resolver = Callable[[str, int], Awaitable[list[str]]]

# Cloud metadata services. Blocked even where private addresses are allowed; some of these
# look like ordinary public or private addresses.
METADATA = {
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        "fd00:ec2::254",
    )
}
# What "private" means when an instance is allowed to use its own network.
PRIVATE = [
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
    )
]
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeEndpoint(Exception):
    """The address may not be called. `code` is safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Unreachable(Exception):
    """The address is allowed but did not answer properly."""


class StreamReply:
    """An answer that is read while it arrives. The body counts toward the size limit."""

    def __init__(self, response: httpx.Response, max_bytes: int) -> None:
        self.status = response.status_code
        self.content_type = response.headers.get("content-type", "")
        self._response = response
        self._max_bytes = max_bytes
        self._read = 0

    async def chunks(self) -> AsyncIterator[bytes]:
        async for chunk in self._response.aiter_raw():
            self._read += len(chunk)
            if self._read > self._max_bytes:
                raise Unreachable
            yield chunk

    async def read(self, limit: int) -> bytes:
        """At most `limit` bytes, for an error answer."""
        body = bytearray()
        async for chunk in self.chunks():
            body += chunk
            if len(body) >= limit:
                break
        return bytes(body[:limit])


def check_address(text: str, allow_private: bool) -> None:
    address: Address = ipaddress.ip_address(text.split("%")[0])
    # Judge an IPv4 address wrapped in IPv6 by the IPv4 address it reaches.
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif address.sixtofour:
            address = address.sixtofour
        elif address in NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if (
        address in METADATA
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
    ):
        raise UnsafeEndpoint("endpoint_blocked")
    if any(address in network for network in PRIVATE):
        if not allow_private:
            raise UnsafeEndpoint("endpoint_blocked")
        return
    site_local = isinstance(address, ipaddress.IPv6Address) and address.is_site_local
    if not address.is_global or address.is_reserved or site_local:
        raise UnsafeEndpoint("endpoint_blocked")


def check_url(url: str) -> httpx.URL:
    """HTTPS only, with no credentials, query or fragment."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError, TypeError):
        raise UnsafeEndpoint("endpoint_invalid") from None
    if parsed.scheme != "https":
        raise UnsafeEndpoint("endpoint_not_https")
    if not parsed.host or parsed.userinfo or parsed.query or parsed.fragment:
        raise UnsafeEndpoint("endpoint_invalid")
    return parsed


async def system_resolver(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(entry[4][0] for entry in found))


class SafeClient:
    def __init__(
        self,
        allow_private: bool = False,
        *,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | None = None,
        seconds: float = 15,
        max_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self.allow_private = allow_private
        self._resolver = resolver
        self._transport = transport
        # The system's certificate store, so a company certificate authority also works.
        self._verify = verify or ssl.create_default_context()
        self._seconds = seconds
        self._max_bytes = max_bytes

    async def get(
        self,
        url: str,
        headers: dict[str, str],
        params: dict[str, str] | None = None,
        *,
        seconds: float | None = None,
    ) -> tuple[int, bytes]:
        """Status and body. Redirects are refused, never followed."""
        return await self._request("GET", url, headers, params, None, seconds)

    async def post(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        *,
        seconds: float | None = None,
    ) -> tuple[int, bytes]:
        """Like `get`, with a body. Set its Content-Type in `headers`."""
        return await self._request("POST", url, headers, None, body, seconds)

    @asynccontextmanager
    async def stream_post(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        *,
        params: dict[str, str] | None = None,
        seconds: float,
        idle_seconds: float,
    ) -> AsyncIterator[StreamReply]:
        """A POST whose answer is read as it arrives, with the same checks as `post`.
        `seconds` limits the whole exchange, reading included; `idle_seconds` limits each wait
        for more data. The answer is closed when the block ends, also when it ends early."""
        target = check_url(url)
        yielded = False
        try:
            async with asyncio.timeout(seconds):
                addresses = await self._checked_addresses(target)
                for index, address in enumerate(addresses):
                    try:
                        async with AsyncExitStack() as stack:
                            client = await stack.enter_async_context(
                                httpx.AsyncClient(
                                    transport=self._transport,
                                    verify=self._verify,
                                    trust_env=False,
                                    follow_redirects=False,
                                    timeout=idle_seconds,
                                )
                            )
                            response = await stack.enter_async_context(
                                client.stream(
                                    "POST",
                                    target.copy_with(host=address),
                                    params=params,
                                    content=body,
                                    headers={
                                        **headers,
                                        "Host": target.netloc.decode(),
                                        "Accept-Encoding": "identity",
                                    },
                                    extensions={"sni_hostname": target.raw_host.decode()},
                                )
                            )
                            if 300 <= response.status_code < 400:
                                raise UnsafeEndpoint("endpoint_redirect")
                            if response.headers.get("content-encoding", "identity") != "identity":
                                raise Unreachable
                            yielded = True
                            yield StreamReply(response, self._max_bytes)
                            return
                    except httpx.ConnectError:
                        # Only a refused connection, before anything was sent, tries the next.
                        if yielded or index == len(addresses) - 1:
                            raise
        except (UnsafeEndpoint, Unreachable):
            raise
        except (httpx.HTTPError, TimeoutError, OSError):
            raise Unreachable from None

    async def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        params: dict[str, str] | None,
        body: bytes | None,
        seconds: float | None,
    ) -> tuple[int, bytes]:
        target = check_url(url)
        seconds = seconds or self._seconds
        try:
            async with asyncio.timeout(seconds):
                addresses = await self._checked_addresses(target)
                # Another address only when this one refused the connection, so nothing was
                # sent yet: a POST is never sent twice.
                for address in addresses[:-1]:
                    try:
                        return await self._send(
                            method, target, address, headers, params, body, seconds
                        )
                    except httpx.ConnectError:
                        continue
                return await self._send(
                    method, target, addresses[-1], headers, params, body, seconds
                )
        except (UnsafeEndpoint, Unreachable):
            raise
        except Exception:
            raise Unreachable from None

    async def _checked_addresses(self, target: httpx.URL) -> list[str]:
        try:
            addresses = await self._resolver(target.raw_host.decode(), target.port or 443)
        except OSError:
            raise Unreachable from None
        if not addresses:
            raise Unreachable
        # One bad answer condemns the name: otherwise the choice of address is left to chance.
        for address in addresses:
            check_address(address, self.allow_private)
        return addresses

    async def _send(
        self,
        method: str,
        target: httpx.URL,
        address: str,
        headers: dict[str, str],
        params: dict[str, str] | None,
        body: bytes | None,
        seconds: float,
    ) -> tuple[int, bytes]:
        # A new client each time: a shared pool could reuse a connection made for another name.
        # trust_env off: an environment proxy would resolve the name again, unchecked.
        async with (
            httpx.AsyncClient(
                transport=self._transport,
                verify=self._verify,
                trust_env=False,
                follow_redirects=False,
                timeout=seconds,
            ) as client,
            client.stream(
                method,
                target.copy_with(host=address),
                params=params,
                content=body,
                headers={
                    **headers,
                    "Host": target.netloc.decode(),
                    "Accept-Encoding": "identity",
                },
                extensions={"sni_hostname": target.raw_host.decode()},
            ) as response,
        ):
            if 300 <= response.status_code < 400:
                raise UnsafeEndpoint("endpoint_redirect")
            # Compressed bodies are refused: a small one can expand without limit.
            if response.headers.get("content-encoding", "identity") != "identity":
                raise Unreachable
            body = bytearray()
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > self._max_bytes:
                    raise Unreachable
            return response.status_code, bytes(body)
