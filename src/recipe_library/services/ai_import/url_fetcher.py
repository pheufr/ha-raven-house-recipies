"""Fetch a web page for import without letting the request be aimed at the local network.

Every hop is checked: the scheme must be http or https, the host name is resolved here, and every
address it resolves to must be a public one. The connection is then made to that exact address, so a
second DNS answer cannot redirect it (DNS rebinding). Redirects are followed by hand and checked the
same way. Size and time are capped.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from recipe_library import __version__
from recipe_library.errors import BadRequestError

MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 20.0
_ALLOWED_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/json",
    "application/ld+json",
)
_CHARSET = re.compile(r"charset=[\"']?([A-Za-z0-9_.:-]+)", re.IGNORECASE)
_META_CHARSET = re.compile(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_.:-]+)", re.IGNORECASE)
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


class UrlFetchError(BadRequestError):
    """The page could not be fetched, or fetching it was refused. The message is safe to show."""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    final_url: str
    content_type: str
    text: str


def is_public_address(address: str) -> bool:
    """True only for globally routable unicast addresses. Everything local, private or special is refused."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    embedded = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        # Addresses that carry an IPv4 address inside them are judged by that address as well.
        embedded += [
            inner
            for inner in (ip.ipv4_mapped, ip.sixtofour, (ip.teredo or (None, None))[1])
            if inner is not None
        ]
        if ip.packed[:12] == bytes.fromhex("0064ff9b0000000000000000"):  # NAT64 well-known prefix
            embedded.append(ipaddress.IPv4Address(ip.packed[12:]))
    return all(candidate.is_global and not candidate.is_multicast for candidate in embedded)


def resolve_host(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as error:
        raise UrlFetchError(f"The address {host} could not be found.") from error
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def open_connection(
    address: str, port: int, host: str, tls: bool, timeout: float
) -> http.client.HTTPConnection:
    """Connect to `address` (already vetted), speaking to it as `host`."""
    raw = socket.create_connection((address, port), timeout=timeout)
    connection: http.client.HTTPConnection
    if tls:
        wrapped = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        connection = http.client.HTTPSConnection(host, port, timeout=timeout)
        connection.sock = wrapped
    else:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        connection.sock = raw
    return connection


class UrlFetcher:
    def __init__(
        self,
        *,
        resolve: Callable[[str, int], list[str]] = resolve_host,
        connect: Callable[[str, int, str, bool, float], http.client.HTTPConnection] = open_connection,
        is_allowed: Callable[[str], bool] = is_public_address,
        max_bytes: int = MAX_BYTES,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        self._resolve = resolve
        self._connect = connect
        self._is_allowed = is_allowed
        self.max_bytes = max_bytes
        self.timeout = timeout

    def check(self, url: str) -> tuple[str, str, int, bool, str]:
        """Validate one URL and return (address to connect to, host, port, tls, request path)."""
        try:
            parts = urlsplit(url.strip())
            port = parts.port
        except ValueError as error:
            raise UrlFetchError("That is not a valid web address.") from error
        if parts.scheme not in {"http", "https"}:
            raise UrlFetchError("Only http and https web addresses can be imported.")
        if parts.username or parts.password:
            raise UrlFetchError("Web addresses that contain a user name or password cannot be imported.")
        host = (parts.hostname or "").rstrip(".")
        if not host or not (_HOST.match(host) or ":" in host):
            raise UrlFetchError("That is not a valid web address.")
        tls = parts.scheme == "https"
        port = port or (443 if tls else 80)
        addresses = self._resolve(host, port)
        # One private answer among several public ones is enough to refuse: the lookup is not trusted.
        if not addresses or not all(self._is_allowed(address) for address in addresses):
            raise UrlFetchError(
                "That address is on a local or private network, so it cannot be imported. "
                "Only public web pages are fetched."
            )
        path = parts.path or "/"
        if parts.query:
            path += f"?{parts.query}"
        return addresses[0], host, port, tls, path

    def fetch(self, url: str) -> FetchedPage:
        deadline = time.monotonic() + self.timeout
        current = url.strip()
        for _ in range(MAX_REDIRECTS + 1):
            address, host, port, tls, path = self.check(current)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UrlFetchError("The web page took too long to respond.")
            try:
                connection = self._connect(address, port, host, tls, remaining)
            except (OSError, ssl.SSLError) as error:
                raise UrlFetchError(f"Could not connect to {host} ({type(error).__name__}).") from error
            try:
                default_port = port == (443 if tls else 80)
                named = f"[{host}]" if ":" in host else host
                headers = {
                    "Host": named if default_port else f"{named}:{port}",
                    "User-Agent": f"RecipeLibrary/{__version__} (household recipe import)",
                    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                    "Accept-Encoding": "gzip, identity",
                    "Connection": "close",
                }
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader("Location")
                    if not location:
                        raise UrlFetchError("The web page redirected without saying where to.")
                    current = urljoin(current, location)
                    continue
                if response.status != 200:
                    raise UrlFetchError(f"The web page could not be fetched (HTTP {response.status}).")
                content_type = (response.getheader("Content-Type") or "").lower()
                if content_type and not content_type.startswith(_ALLOWED_TYPES):
                    raise UrlFetchError("That address is not a web page (it is a file of another kind).")
                body = self._read(response, deadline)
                return FetchedPage(url.strip(), current, content_type, _decode(body, content_type))
            except (OSError, http.client.HTTPException, zlib.error, ValueError) as error:
                # ValueError: http.client refuses a request target that contains control characters.
                raise UrlFetchError(f"The web page could not be read ({type(error).__name__}).") from error
            finally:
                connection.close()
        raise UrlFetchError("The web page redirected too many times.")

    def _read(self, response: http.client.HTTPResponse, deadline: float) -> bytes:
        gzip = (response.getheader("Content-Encoding") or "").lower() == "gzip"
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzip else None
        received = 0
        chunks: list[bytes] = []
        size = 0
        while True:
            if time.monotonic() > deadline:
                raise UrlFetchError("The web page took too long to download.")
            chunk = response.read(65536)
            if not chunk:
                break
            received += len(chunk)
            # Cap what is inflated as well as what is received, or a tiny download could unpack to gigabytes.
            data = inflater.decompress(chunk, self.max_bytes + 1 - size) if inflater else chunk
            size += len(data)
            chunks.append(data)
            if received > self.max_bytes or size > self.max_bytes or (inflater and inflater.unconsumed_tail):
                raise UrlFetchError("The web page is too large to import.")
        return b"".join(chunks)


def _decode(body: bytes, content_type: str) -> str:
    declared = _CHARSET.search(content_type)
    in_page = _META_CHARSET.search(body[:4096])
    for name in (
        declared.group(1) if declared else None,
        in_page.group(1).decode("ascii") if in_page else None,
        "utf-8",
    ):
        if name:
            try:
                return body.decode(name)
            except (LookupError, UnicodeDecodeError):
                continue
    return body.decode("utf-8", errors="replace")
