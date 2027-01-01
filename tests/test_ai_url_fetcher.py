from __future__ import annotations

import gzip
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from recipe_library.services.ai_import.url_fetcher import UrlFetcher, UrlFetchError, is_public_address

PAGE = "<html><head><title>Soup</title></head><body><p>Tomato soup</p></body></html>"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/redirect":
            self._send(302, b"", {"Location": "/page"})
        elif self.path == "/loop":
            self._send(302, b"", {"Location": "/loop"})
        elif self.path == "/to-metadata":
            self._send(302, b"", {"Location": "http://169.254.169.254/latest/meta-data/"})
        elif self.path == "/gzip":
            self._send(
                200, gzip.compress(PAGE.encode()), {"Content-Type": "text/html", "Content-Encoding": "gzip"}
            )
        elif self.path == "/bomb":
            self._send(
                200,
                gzip.compress(b"0" * 5_000_000),
                {"Content-Type": "text/html", "Content-Encoding": "gzip"},
            )
        elif self.path == "/big":
            self._send(200, b"x" * 200_000, {"Content-Type": "text/html"})
        elif self.path == "/binary":
            self._send(200, b"\x00\x01", {"Content-Type": "application/zip"})
        elif self.path == "/latin1":
            self._send(
                200,
                "<p>crème brûlée</p>".encode("latin-1"),
                {"Content-Type": "text/html; charset=iso-8859-1"},
            )
        elif self.path == "/missing":
            self._send(404, b"nope", {"Content-Type": "text/html"})
        else:
            self._send(200, PAGE.encode(), {"Content-Type": "text/html; charset=utf-8"})

    def _send(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def local_fetcher() -> UrlFetcher:
    """Allows the loopback test server only; every other address keeps the real policy."""
    return UrlFetcher(
        is_allowed=lambda address: address == "127.0.0.1" or is_public_address(address), max_bytes=100_000
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "127.8.8.8", "0.0.0.0", "10.0.0.5", "172.16.0.1", "172.30.32.2", "192.168.1.10",
        "169.254.169.254", "100.64.0.1", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fc00::1",
        "fd12:3456::1", "::ffff:127.0.0.1", "::ffff:192.168.1.1", "64:ff9b::a00:1", "2002:c0a8:101::",
        "not-an-ip",
    ],
)  # fmt: skip
def test_local_private_and_special_addresses_are_not_public(address: str) -> None:
    assert is_public_address(address) is False


@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"])
def test_ordinary_internet_addresses_are_public(address: str) -> None:
    assert is_public_address(address) is True


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8123/",
        "http://localhost/",
        "http://homeassistant.local:8123/api/",
        "http://supervisor/core/api/config",
        "http://172.30.32.2:8099/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:10.0.0.1]/",
        "http://2130706433/",
        "http://0x7f.1/",
        "ftp://example.org/recipe",
        "file:///etc/passwd",
        "gopher://example.org/",
        "javascript:alert(1)",
        "http://user:pass@example.org/",
        "http:///nohost",
        "not a url",
    ],
)
def test_ssrf_destinations_are_refused_before_any_connection(url: str) -> None:
    def resolve(host: str, port: int) -> list[str]:
        local = {"localhost": "127.0.0.1", "homeassistant.local": "192.168.1.20", "supervisor": "172.30.32.2"}
        if host in local:
            return [local[host]]
        return [host.strip("[]")] if host[0].isdigit() or ":" in host else ["93.184.216.34"]

    def connect(*args: object) -> None:
        raise AssertionError(f"a connection was attempted for {url}")

    with pytest.raises(UrlFetchError):
        UrlFetcher(resolve=resolve, connect=connect).fetch(url)  # type: ignore[arg-type]


def test_a_name_that_resolves_to_any_private_address_is_refused() -> None:
    fetcher = UrlFetcher(resolve=lambda host, port: ["93.184.216.34", "10.0.0.5"])
    with pytest.raises(UrlFetchError, match="local or private network"):
        fetcher.check("https://rebind.example/recipe")


def test_the_connection_goes_to_the_address_that_was_checked(site: str) -> None:
    """The name is resolved once and vetted, and that exact address is dialled: no second lookup happens."""
    port = int(site.rsplit(":", 1)[1])
    dialled: list[str] = []

    def connect(address: str, *rest: object):
        from recipe_library.services.ai_import.url_fetcher import open_connection

        dialled.append(address)
        return open_connection(address, *rest)  # type: ignore[arg-type]

    fetcher = UrlFetcher(resolve=lambda host, port: ["127.0.0.1"], connect=connect, is_allowed=lambda a: True)
    page = fetcher.fetch(f"http://recipes.example:{port}/page")
    assert dialled == ["127.0.0.1"] and "Tomato soup" in page.text


def test_fetches_pages_follows_safe_redirects_and_decodes(site: str, local_fetcher: UrlFetcher) -> None:
    page = local_fetcher.fetch(f"{site}/redirect")
    assert page.text == PAGE and page.final_url == f"{site}/page"
    assert local_fetcher.fetch(f"{site}/gzip").text == PAGE
    assert "crème brûlée" in local_fetcher.fetch(f"{site}/latin1").text


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("/to-metadata", "local or private network"),
        ("/loop", "too many times"),
        ("/big", "too large"),
        ("/bomb", "too large"),
        ("/binary", "not a web page"),
        ("/missing", "HTTP 404"),
    ],
)
def test_unsafe_or_unusable_responses_are_refused(
    site: str, local_fetcher: UrlFetcher, path: str, message: str
) -> None:
    with pytest.raises(UrlFetchError, match=message):
        local_fetcher.fetch(f"{site}{path}")


def test_a_slow_page_is_abandoned(site: str) -> None:
    fetcher = UrlFetcher(is_allowed=lambda a: True, timeout=0.0)
    with pytest.raises(UrlFetchError, match="too long"):
        fetcher.fetch(f"{site}/page")


def test_a_web_address_cannot_smuggle_extra_request_lines(site: str, local_fetcher: UrlFetcher) -> None:
    with pytest.raises(UrlFetchError):
        local_fetcher.fetch(f"{site}/page HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\nGET /secret")
