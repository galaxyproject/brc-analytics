"""Galaxy over HTTP for the asset catalog: its API as the publishing
account, by API key, and plain fetches as anyone, with no key.

Kept apart from the publisher so that the read-only bundle check can fetch
files the way the public does without depending on the module that writes
manifests.
"""

import hashlib
import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Tuple
from urllib.parse import urlsplit

import httpx


class PublishError(RuntimeError):
    """Publishing failed; no manifest was written."""


class GalaxyRequestError(PublishError):
    """Galaxy answered an API request with an error."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class AnonymousAccessError(PublishError):
    """A file to be published can't be fetched without a key."""


# How much of a ranged response's body the probe reads: one byte asked for,
# a little slack for a server that sends more.
PROBE_MAX_BYTES = 16


def check_galaxy_url(url: str) -> str:
    """A Galaxy base URL fit to publish under: http(s), a host, and no
    user:password, which would end up in every file URL in the manifest and
    let probes authenticate where anyone else can't. The URL isn't echoed in
    the error, since it may hold a password."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("GALAXY_URL must be an http(s) URL with a host")
    if "@" in parts.netloc or "\\" in url:
        raise ValueError("GALAXY_URL must not carry a user name or password")
    return url


def _no_credentials(request: httpx.Request) -> None:
    # Every request, redirects included: a redirect to user:password@host
    # would otherwise be followed with those credentials.
    if request.url.userinfo:
        raise AnonymousAccessError(
            "refusing an anonymous request to a URL carrying a user name or password"
        )


@dataclass(frozen=True)
class RangeProbe:
    """What a ranged GET answered: status, Content-Range, and the first few
    bytes of the body (none unless the status is 206)."""

    status_code: int
    content_range: Optional[str]
    content: bytes


@dataclass(frozen=True)
class RangeSlice:
    """One verified HTTP 206 byte range read from an immutable remote object."""

    content: bytes
    total_size: int
    etag: Optional[str]
    last_modified: Optional[str]


_CONTENT_RANGE_RE = re.compile(r"^bytes ([0-9]+)-([0-9]+)/([0-9]+)$")


def content_length(response: httpx.Response) -> Optional[int]:
    """A response's Content-Length, or None if it has none or it isn't
    plain ASCII digits (int() would also read "+12", "1_2" or " 12 ")."""
    length = response.headers.get("content-length", "")
    return int(length) if length.isascii() and length.isdigit() else None


def _error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict):
        return str(body.get("err_msg") or body.get("detail") or body)[:300]
    return str(body)[:300]


@contextmanager
def _reads_until(
    response: httpx.Response, deadline: float, clock: Callable[[], float]
) -> Iterator[None]:
    """Clamp every network read of response's body to the time left before
    deadline.

    httpcore fixes one read timeout for the whole body, so a server sending
    a byte just before the deadline and then stalling would hold the probe
    for another full timeout. The connection's stream is reachable through
    the response's network_stream extension (absent under a mock
    transport, where there's nothing to clamp); its read is wrapped for
    the body only and restored after, since the connection goes back to the
    pool once the body is read.
    """
    stream = response.extensions.get("network_stream")
    read = getattr(stream, "read", None)
    if stream is None or read is None:
        yield
        return

    def clamped(max_bytes: int, timeout: Optional[float] = None) -> bytes:
        remaining = deadline - clock()
        if remaining <= 0:
            raise httpx.ReadTimeout("past the deadline")
        return read(
            max_bytes, remaining if timeout is None else min(timeout, remaining)
        )

    stream.read = clamped
    try:
        yield
    finally:
        del stream.read


class AnonymousClient:
    """Fetching files as anyone: no key, no cookies, nothing of a user's.

    Kept apart from the user's client so that no header or cookie of the
    user's can make a file look public when it isn't. URLs are absolute, so
    one client can fetch from any Galaxy.
    """

    def __init__(
        self,
        transport: Optional[httpx.BaseTransport] = None,
        timeout: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._timeout = timeout
        self._clock = clock
        # identity, so sizes from HEAD are the stored file's even behind a
        # proxy that would compress the response.
        self._client = httpx.Client(
            headers={"Accept-Encoding": "identity"},
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
            event_hooks={"request": [_no_credentials]},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "AnonymousClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._client.request(method, url, **kwargs)
        # RequestError, not just TransportError: a redirect loop is neither.
        except httpx.RequestError as exc:
            raise AnonymousAccessError(
                f"anonymous {method} {url} failed: {exc}"
            ) from exc

    def head(self, url: str) -> httpx.Response:
        return self._request("HEAD", url)

    def size_problem(self, url: str, size: int) -> Optional[str]:
        """What's wrong with an anonymous HEAD of a file of size bytes, or
        None if it answers 200 with that Content-Length. Raises
        AnonymousAccessError if the request itself fails."""
        head = self.head(url)
        if head.status_code != 200:
            return f"anonymous HEAD {url} -> {head.status_code}"
        given = head.headers.get("content-length")
        if given is None:
            return f"anonymous HEAD {url} gives no Content-Length"
        if content_length(head) != size:
            return (
                f"anonymous HEAD {url} gives Content-Length {given!r}, "
                f"but the manifest says {size}"
            )
        return None

    def first_byte(self, url: str) -> RangeProbe:
        """GET with Range: bytes=0-0, streamed so a server that ignores the
        range can't make this download the file: the body is read only on a
        206, and then at most PROBE_MAX_BYTES of it, raw (not decoded), and
        within the timeout overall, even if the server stalls between bytes.
        (Until the headers arrive, httpx's own timeouts bound it.)"""
        deadline = self._clock() + self._timeout
        try:
            with self._client.stream(
                "GET", url, headers={"Range": "bytes=0-0"}
            ) as response:
                content_range = response.headers.get("content-range")
                if response.status_code != 206:
                    return RangeProbe(response.status_code, content_range, b"")
                # A body as long as the server says it is is complete, even
                # if the deadline passed as its last byte came in. (It's
                # still read to its end, which takes no more reads, so the
                # connection can go back to the pool.)
                whole = content_length(response)
                content = b""

                def late() -> bool:
                    complete = whole is not None and len(content) >= whole
                    return not complete and self._clock() > deadline

                with _reads_until(response, deadline, self._clock):
                    for chunk in response.iter_raw():
                        content += chunk[: PROBE_MAX_BYTES - len(content)]
                        if len(content) >= PROBE_MAX_BYTES or late():
                            break
                if late():
                    raise httpx.ReadTimeout("past the deadline")
                return RangeProbe(206, content_range, content)
        except httpx.TimeoutException as exc:
            raise AnonymousAccessError(
                f"anonymous ranged GET {url} took longer than {self._timeout:.0f}s"
            ) from exc
        except httpx.RequestError as exc:
            raise AnonymousAccessError(f"anonymous GET {url} failed: {exc}") from exc

    def read(self, url: str, max_bytes: int) -> bytes:
        """Download a file anonymously into memory, refusing as soon as it
        exceeds max_bytes or runs past the overall timeout."""
        deadline = self._clock() + self._timeout
        content = bytearray()
        try:
            with self._client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise AnonymousAccessError(
                        f"anonymous GET {url} -> {response.status_code}"
                    )
                whole = content_length(response)
                if whole is not None and whole > max_bytes:
                    raise AnonymousAccessError(
                        f"anonymous GET {url} is longer than {max_bytes} bytes"
                    )
                with _reads_until(response, deadline, self._clock):
                    for chunk in response.iter_raw():
                        if len(content) + len(chunk) > max_bytes:
                            raise AnonymousAccessError(
                                f"anonymous GET {url} is longer than {max_bytes} bytes"
                            )
                        content += chunk
                        if self._clock() > deadline:
                            raise httpx.ReadTimeout("past the deadline")
        except httpx.TimeoutException as exc:
            raise AnonymousAccessError(
                f"anonymous GET {url} took longer than {self._timeout:.0f}s"
            ) from exc
        except httpx.RequestError as exc:
            raise AnonymousAccessError(f"anonymous GET {url} failed: {exc}") from exc
        return bytes(content)

    def read_range(
        self,
        url: str,
        start: int,
        end: int,
        expected_total: Optional[int] = None,
    ) -> RangeSlice:
        """Read an inclusive byte range [start, end] anonymously.

        Refuses anything other than HTTP 206 with a valid matching Content-Range
        so a server that ignores Range headers (returning 200) can never force
        an unbounded download.
        """
        if start < 0 or end < start:
            raise ValueError(f"invalid byte range {start}-{end}")
        deadline = self._clock() + self._timeout
        try:
            with self._client.stream(
                "GET", url, headers={"Range": f"bytes={start}-{end}"}
            ) as response:
                if response.status_code != 206:
                    raise AnonymousAccessError(
                        f"anonymous ranged GET {url} -> {response.status_code} "
                        "(expected 206 Partial Content)"
                    )
                header = response.headers.get("content-range") or ""
                match = _CONTENT_RANGE_RE.fullmatch(header.strip())
                if match is None:
                    raise AnonymousAccessError(
                        f"anonymous ranged GET {url} returned invalid "
                        f"Content-Range: {header!r}"
                    )
                cr_start, cr_end, cr_total = (int(g) for g in match.groups())
                if expected_total is not None and cr_total != expected_total:
                    raise AnonymousAccessError(
                        f"anonymous ranged GET {url} reported total size "
                        f"{cr_total}, expected {expected_total}"
                    )
                expected_end = min(end, cr_total - 1)
                if cr_total <= 0 or cr_start != start or cr_end != expected_end:
                    raise AnonymousAccessError(
                        f"anonymous ranged GET {url} returned unexpected range "
                        f"{cr_start}-{cr_end}/{cr_total} for {start}-{end}"
                    )
                slice_len = cr_end - cr_start + 1
                content = bytearray()
                with _reads_until(response, deadline, self._clock):
                    for chunk in response.iter_raw():
                        if len(content) + len(chunk) > slice_len:
                            raise AnonymousAccessError(
                                f"anonymous ranged GET {url} exceeded "
                                f"Content-Range length {slice_len}"
                            )
                        content += chunk
                        if len(content) < slice_len and self._clock() > deadline:
                            raise httpx.ReadTimeout("past the deadline")
                if len(content) != slice_len:
                    raise AnonymousAccessError(
                        f"anonymous ranged GET {url} returned {len(content)} "
                        f"bytes, expected {slice_len}"
                    )
                return RangeSlice(
                    content=bytes(content),
                    total_size=cr_total,
                    etag=response.headers.get("etag"),
                    last_modified=response.headers.get("last-modified"),
                )
        except httpx.TimeoutException as exc:
            raise AnonymousAccessError(
                f"anonymous ranged GET {url} took longer than {self._timeout:.0f}s"
            ) from exc
        except httpx.RequestError as exc:
            raise AnonymousAccessError(
                f"anonymous ranged GET {url} failed: {exc}"
            ) from exc

    def digest(self, url: str) -> Tuple[str, int]:
        """The sha256 and size of a file, downloaded with no key."""
        digest = hashlib.sha256()
        size = 0
        try:
            with self._client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise AnonymousAccessError(
                        f"anonymous GET {url} -> {response.status_code}"
                    )
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    size += len(chunk)
        except httpx.RequestError as exc:
            raise AnonymousAccessError(f"anonymous GET {url} failed: {exc}") from exc
        return digest.hexdigest(), size


class GalaxyClient:
    """Galaxy's API as one user, by API key, and as anyone, with no key.

    The key travels only in a header on the user's client, so it never
    appears in a URL, a log line or an error message. Anonymous requests go
    through a separate AnonymousClient.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        transport: Optional[httpx.BaseTransport] = None,
        timeout: float = 60.0,
    ):
        self.base_url = check_galaxy_url(base_url).rstrip("/")
        self._user = httpx.Client(
            base_url=self.base_url,
            headers={"x-api-key": api_key},
            transport=transport,
            timeout=timeout,
        )
        # For checking files as anyone sees them, on the same transport.
        self.anonymous = AnonymousClient(transport=transport, timeout=timeout)

    def close(self) -> None:
        self._user.close()
        self.anonymous.close()

    def __enter__(self) -> "GalaxyClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check(self, response: httpx.Response, method: str, path: str) -> None:
        """Refuse anything but a 2xx. Redirects aren't followed, since the
        key would go along; a 3xx is reported by status alone, as its
        target or body may carry credentials of its own."""
        if response.is_success:
            return
        if 300 <= response.status_code < 400:
            detail = "redirected elsewhere, which isn't followed"
        else:
            detail = _error_detail(response)
        raise GalaxyRequestError(
            f"Galaxy: {method} {path} -> {response.status_code}: {detail}",
            response.status_code,
        )

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """An authenticated API call; its JSON response, or None if empty."""
        try:
            response = self._user.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise GalaxyRequestError(
                f"Galaxy: {method} {path} failed: {exc}", 0
            ) from exc
        self._check(response, method, path)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise GalaxyRequestError(
                f"Galaxy: {method} {path} -> {response.status_code}: "
                "the answer is not JSON",
                response.status_code,
            ) from None

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.request("PUT", path, **kwargs)

    def fetch(
        self,
        history_id: str,
        element: Dict[str, Any],
        file: Optional[Path] = None,
        object_store_id: Optional[str] = None,
    ) -> Any:
        """Upload one dataset through the fetch API: from element's URL, or
        from a local file sent with the request."""
        targets = [{"destination": {"type": "hdas"}, "elements": [element]}]
        store = (
            {"preferred_object_store_id": object_store_id} if object_store_id else {}
        )
        if file is None:
            return self.post(
                "/api/tools/fetch",
                json={"history_id": history_id, "targets": targets, **store},
            )
        with file.open("rb") as handle:
            return self.post(
                "/api/tools/fetch",
                data={
                    "history_id": history_id,
                    "targets": json.dumps(targets),
                    **store,
                },
                files={
                    "files_0|file_data": (
                        file.name,
                        handle,
                        "application/octet-stream",
                    )
                },
            )

    def download(
        self,
        path: str,
        destination: Optional[Path] = None,
        params: Optional[Mapping[str, str]] = None,
    ) -> Tuple[str, int]:
        """Stream an authenticated download, to a file if destination is
        given; its sha256 and size."""
        digest = hashlib.sha256()
        size = 0
        try:
            with self._user.stream("GET", path, params=params) as response:
                if not response.is_success:
                    response.read()
                self._check(response, "GET", path)
                with destination.open("wb") if destination else _Discard() as out:
                    for chunk in response.iter_bytes():
                        digest.update(chunk)
                        size += len(chunk)
                        out.write(chunk)
        except httpx.RequestError as exc:
            raise GalaxyRequestError(f"Galaxy: GET {path} failed: {exc}", 0) from exc
        return digest.hexdigest(), size


class _Discard:
    """A file that throws its writes away."""

    def __enter__(self) -> "_Discard":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def write(self, data: bytes) -> int:
        return len(data)
