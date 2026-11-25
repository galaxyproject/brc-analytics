"""Publishing bundles: running a producer's workflow in Galaxy, checking what
it made, and writing the bundle's manifest.

Three steps, each usable on its own:

- `run` uploads the inputs to a new history, works out the recipe hash from
  Galaxy's sha256 of each, and invokes the producer's workflow.
- `wait` polls the invocation until every job has finished, and fails
  unless every job and output is ok. Galaxy reports an invocation
  `completed` even when one of its jobs errored, so the jobs are checked
  one by one.
- `publish` checks each declared output, hashes it, exports the
  invocation's RO-Crate back into the history, and only then makes them
  all public and confirms that anyone can fetch them (HEAD and a ranged
  GET, with no key) before writing the manifest. A failure at any point
  leaves no manifest behind.
"""

import hashlib
import json
import logging
import os
import re
import socket
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
    TypeVar,
)
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx
import yaml
from pydantic import TypeAdapter, ValidationError

from app.models.assets import (
    ASSEMBLY_FASTA_SOURCE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleFile,
    BundleIndexFile,
    BundleManifest,
    GalaxyRun,
    InputDigest,
    InputSource,
    ManifestProducer,
    Producer,
    Recipe,
    RecipeInput,
    Subject,
    bundle_id,
    recipe_hash,
    run_hash,
)
from app.services.asset_catalog import BUNDLES_DIR
from app.services.asset_registry import (
    ASSETS_DIR,
    check_bundle,
    manifests_for_recipe,
    pinned_tools,
    write_manifest,
)
from app.services.catalog_data import assembly_fasta_url

logger = logging.getLogger(__name__)

T = TypeVar("T")

RO_CRATE_DATATYPE = "zip"

# Dataset states that will never become ok.
FAILED_DATASET_STATES = {"error", "failed_metadata", "discarded", "deleted", "paused"}
# Job states that won't change on their own. A paused job is waiting on an
# upstream job that failed, so it never runs.
TERMINAL_JOB_STATES = {
    "ok",
    "error",
    "failed",
    "deleted",
    "deleted_new",
    "paused",
    "skipped",
    "stopped",
}
JOBS_PAGE = 500
FAILED_INVOCATION_STATES = {"failed", "cancelled", "cancelling"}
SCHEDULED_INVOCATION_STATES = {"scheduled", "completed"}


class PublishError(RuntimeError):
    """Publishing failed; no manifest was written."""


class GalaxyRequestError(PublishError):
    """Galaxy answered an API request with an error."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class GalaxyTimeout(PublishError):
    """Galaxy didn't reach the expected state in time."""


class InputError(PublishError):
    """The inputs given don't match the producer's."""


class UnknownAssembly(PublishError):
    """The accession isn't an assembly in the BRC catalog."""


class DatasetError(PublishError):
    """A dataset failed, or never became ok."""


class InvocationFailed(PublishError):
    """The invocation failed, or one of its jobs or outputs isn't ok."""

    def __init__(self, message: str, job_ids: Optional[List[str]] = None):
        super().__init__(message)
        self.job_ids = job_ids or []


class OutputMismatch(PublishError):
    """The invocation's outputs aren't what the producer declares."""


class AnonymousAccessError(PublishError):
    """A file to be published can't be fetched without a key."""


class AlreadyPublished(PublishError):
    """This run, or this recipe, is already published.

    A bundle id is never published twice, so for this run (same Galaxy,
    same invocation) nothing gets past it. For the same recipe from another
    run, force publishes a new bundle beside the existing one.
    """

    def __init__(self, path: Path, same_run: bool):
        if same_run:
            message = (
                f"{path.stem} is already published at {path}; "
                "a bundle id is never published twice"
            )
        else:
            message = (
                f"this recipe is already published as {path.stem} at {path}; "
                "pass --force to publish another bundle beside it"
            )
        super().__init__(message)
        self.path = path
        self.same_run = same_run


# A recipe lock older than this is reported as most likely left by a
# publisher that died, rather than as a publish in progress. Generous,
# since one publish can hold it for hours: hashing, the crate's export and
# its upload each have long timeouts of their own.
STALE_LOCK_AGE = 24 * 3600.0


class PublishInProgress(PublishError):
    """Another publish of this recipe holds its lock."""

    def __init__(self, path: Path, age: Optional[float]):
        if age is None:
            message = (
                f"another publish of this recipe held {path} a moment ago; try again"
            )
        elif age < STALE_LOCK_AGE:
            message = (
                f"another publish of this recipe is running: it took {path} "
                f"{age / 60:.0f} minutes ago; try again once it's done"
            )
        else:
            message = (
                f"{path} was taken {age / 3600:.0f} hours ago, so the publish "
                "that took it most likely died; if no publish of this recipe "
                "is running, remove it and try again"
            )
        super().__init__(message)
        self.path = path
        self.age = age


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
                length = response.headers.get("content-length", "")
                whole = int(length) if length.isascii() and length.isdigit() else None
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
        self._anonymous = AnonymousClient(transport=transport, timeout=timeout)

    def close(self) -> None:
        self._user.close()
        self._anonymous.close()

    def __enter__(self) -> "GalaxyClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check(self, response: httpx.Response, method: str, path: str) -> None:
        if response.is_error:
            raise GalaxyRequestError(
                f"Galaxy: {method} {path} -> {response.status_code}: "
                f"{_error_detail(response)}",
                response.status_code,
            )

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """An authenticated API call; its JSON response, or None if empty."""
        try:
            response = self._user.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise GalaxyRequestError(
                f"Galaxy: {method} {path} failed: {exc}", 0
            ) from exc
        self._check(response, method, path)
        return response.json() if response.content else None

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
                if response.is_error:
                    response.read()
                self._check(response, "GET", path)
                with destination.open("wb") if destination else _Discard() as out:
                    for chunk in response.iter_bytes():
                        digest.update(chunk)
                        size += len(chunk)
                        out.write(chunk)
        except httpx.TransportError as exc:
            raise GalaxyRequestError(f"Galaxy: GET {path} failed: {exc}", 0) from exc
        return digest.hexdigest(), size

    def anonymous_head(self, url: str) -> httpx.Response:
        return self._anonymous.head(url)

    def anonymous_first_byte(self, url: str) -> RangeProbe:
        return self._anonymous.first_byte(url)


class _Discard:
    """A file that throws its writes away."""

    def __enter__(self) -> "_Discard":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def write(self, data: bytes) -> int:
        return len(data)


@dataclass(frozen=True)
class RunResult:
    """A started run of a producer: where it runs, and the bundle it makes."""

    bundle_id: str
    history_id: str
    invocation_id: str
    # The stored workflow invoked; manifests record the invocation's
    # workflow version id instead.
    stored_workflow_id: str
    inputs: Dict[str, RecipeInput]


@dataclass(frozen=True)
class PublishResult:
    manifest: BundleManifest
    path: Path


def _workflow_bytes(producer: Producer, assets_dir: Path) -> bytes:
    return (assets_dir / producer.workflow.file).read_bytes()


def workflow_tag(producer: Producer, assets_dir: Path = ASSETS_DIR) -> str:
    """The tag marking a Galaxy workflow imported for a producer version:
    `brc-asset-<id>-v<version>-<sha256 of the workflow file[:12]>`.

    The file's hash is in the tag so that editing the file without bumping
    the version can't reuse a workflow imported from the old file.
    """
    return _tag_for(producer, _workflow_bytes(producer, assets_dir))


def _tag_for(producer: Producer, workflow: bytes) -> str:
    digest = hashlib.sha256(workflow).hexdigest()
    return f"brc-asset-{producer.id}-v{producer.version}-{digest[:12]}"


def _is_url(source: str) -> bool:
    return urlparse(source).scheme in {"http", "https", "ftp"}


def _source_name(source: str) -> str:
    if _is_url(source):
        return PurePosixPath(urlparse(source).path).name or "input"
    return Path(source).name


def _sha256_of(dataset: Mapping[str, Any]) -> Optional[str]:
    for entry in dataset.get("hashes") or []:
        # An entry with extra_files_path hashes one of the dataset's extra
        # files, not the dataset.
        if entry.get("hash_function") == "SHA-256" and not entry.get(
            "extra_files_path"
        ):
            return str(entry["hash_value"]).lower()
    return None


# A tool shed tool's id: <shed>/repos/<owner>/<repository>/<tool>/<version>.
_TOOLSHED_ID = re.compile(r"^[^/]+/repos/[^/]+/[^/]+/[^/]+/(?P<version>[^/]+)$")


def _job_tool_version(job: Mapping[str, Any]) -> Optional[str]:
    """The version of the tool a job ran, or None if it can't be told.

    Galaxy's job API doesn't return tool_version, so for a tool shed tool
    it's read from the tool id, which Galaxy sets from the tool that
    actually ran, so another installed version shows up as another id.
    """
    version = job.get("tool_version")
    if version is not None:
        return str(version)
    match = _TOOLSHED_ID.match(str(job.get("tool_id") or ""))
    return match.group("version") if match else None


def _primary_sources(dataset: Mapping[str, Any]) -> List[str]:
    """The URIs Galaxy fetched a dataset from, leaving out any of its extra
    files'. Empty for a dataset uploaded as a file."""
    return [
        str(entry.get("source_uri"))
        for entry in dataset.get("sources") or []
        if not entry.get("extra_files_path")
    ]


_SOURCE = TypeAdapter(InputSource)


def _without_query(source: str) -> str:
    """A source URI without its query and fragment, which a manifest doesn't
    record: a signed URL carries its credential there."""
    if "://" not in source:
        return source
    return urlunsplit(urlsplit(source)._replace(query="", fragment=""))


def _recordable(source: str) -> bool:
    """Whether a manifest can record source: a URI with no user name or
    password, or a bare file name."""
    try:
        _SOURCE.validate_python(source)
    except ValidationError:
        return False
    return True


def _shown(source: str) -> str:
    """A source as a message may show it: in full unless it carries a user
    name, password, query or fragment."""
    if _recordable(source):
        return source
    return "a URL that carries a user name, password, query or fragment"


def _input_source(label: str, dataset: Mapping[str, Any]) -> str:
    """Where an input dataset came from, as its manifest records it: the
    URI Galaxy fetched it from, less any query or fragment, or for an
    uploaded file, the dataset's name, which run sets to the file's name.
    Never a local path."""
    sources = _primary_sources(dataset)
    if len(sources) > 1:
        raise InputError(
            f"input {label} ({dataset.get('id')}) was fetched from "
            f"{len(sources)} places; a manifest records one"
        )
    source = _without_query(sources[0]) if sources else str(dataset.get("name") or "")
    # Not echoed: a URI that fails may carry a password.
    if not _recordable(source):
        raise InputError(
            f"input {label} ({dataset.get('id')}): its source can't be "
            "recorded; it must be a URI with no user name or password, or a "
            "bare file name"
        )
    return source


def assembly_inputs(producer: Producer, accession: str) -> Dict[str, str]:
    """The producer's inputs that come from the assembly itself, by label,
    each with the URL Galaxy fetches it from."""
    return {
        spec.label: assembly_fasta_url(accession)
        for spec in producer.inputs
        if spec.source == ASSEMBLY_FASTA_SOURCE
    }


class AssetPublisher:
    """Runs producers in one Galaxy and publishes their bundles."""

    def __init__(
        self,
        client: GalaxyClient,
        assemblies: Collection[str],
        bundles_dir: Path = BUNDLES_DIR,
        assets_dir: Path = ASSETS_DIR,
        poll_interval: float = 5.0,
        upload_timeout: float = 3600.0,
        invocation_timeout: float = 24 * 3600.0,
        hash_timeout: float = 600.0,
        export_timeout: float = 1800.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.client = client
        # The BRC catalog's accessions: a bundle is only ever published for
        # one of them, so a mistyped accession can't land on another page.
        self.assemblies = assemblies
        self.bundles_dir = bundles_dir
        self.assets_dir = assets_dir
        self.poll_interval = poll_interval
        self.upload_timeout = upload_timeout
        self.invocation_timeout = invocation_timeout
        self.hash_timeout = hash_timeout
        self.export_timeout = export_timeout
        self._sleep = sleep
        self._clock = clock

    # Polling and datasets

    def _poll(self, check: Callable[[], Optional[T]], timeout: float, what: str) -> T:
        """Call check until it returns something other than None."""
        deadline = self._clock() + timeout
        while True:
            result = check()
            if result is not None:
                return result
            if self._clock() >= deadline:
                raise GalaxyTimeout(f"gave up after {timeout:.0f}s waiting for {what}")
            self._sleep(self.poll_interval)

    def _dataset(self, dataset_id: str) -> Dict[str, Any]:
        return self.client.get(f"/api/datasets/{dataset_id}")

    def _wait_dataset(self, dataset_id: str, what: str) -> Dict[str, Any]:
        def check() -> Optional[Dict[str, Any]]:
            dataset = self._dataset(dataset_id)
            state = dataset.get("state")
            if state == "ok":
                return dataset
            if state in FAILED_DATASET_STATES:
                info = dataset.get("misc_info") or ""
                raise DatasetError(f"{what} ({dataset_id}) is {state}: {info}".strip())
            return None

        return self._poll(check, self.upload_timeout, f"{what} ({dataset_id})")

    def _sha256(self, dataset_id: str) -> str:
        """Galaxy's sha256 of a dataset, asking Galaxy to compute it if it
        hasn't."""
        existing = _sha256_of(self._dataset(dataset_id))
        if existing:
            return existing
        self.client.put(
            f"/api/datasets/{dataset_id}/hash", json={"hash_function": "SHA-256"}
        )
        return self._poll(
            lambda: _sha256_of(self._dataset(dataset_id)),
            self.hash_timeout,
            f"the sha256 of dataset {dataset_id}",
        )

    def _recipe_input(self, label: str, dataset: Mapping[str, Any]) -> RecipeInput:
        """An input dataset's digest and source, as its manifest records it."""
        source = _input_source(label, dataset)
        digest = self._digest(dataset["id"])
        return RecipeInput(sha256=digest.sha256, size=digest.size, source=source)

    def _digest(self, dataset_id: str) -> InputDigest:
        sha256 = self._sha256(dataset_id)
        size = self._dataset(dataset_id).get("file_size")
        if not isinstance(size, int):
            raise DatasetError(f"dataset {dataset_id} has no file size")
        return InputDigest(sha256=sha256, size=size)

    def _make_public(self, dataset_id: str) -> None:
        self.client.put(
            f"/api/datasets/{dataset_id}/permissions",
            json={"action": "remove_restrictions"},
        )

    def _upload(
        self,
        history_id: str,
        source: str,
        datatype: str,
        binary: bool = False,
        object_store_id: Optional[str] = None,
        decompress: bool = False,
    ) -> Dict[str, Any]:
        """Upload a local file or URL as one dataset and wait until it's ok.

        The declared datatype is authoritative: no sniffing, and no
        unpacking unless decompress, for an assembly's gzipped genome."""
        name = _source_name(source)
        element: Dict[str, Any] = {
            "auto_decompress": decompress,
            "dbkey": "?",
            "ext": datatype,
            "name": name,
        }
        if binary:
            element["to_posix_lines"] = False
        if _is_url(source):
            element.update(src="url", url=source)
            response = self.client.fetch(
                history_id, element, object_store_id=object_store_id
            )
        else:
            element["src"] = "files"
            response = self.client.fetch(
                history_id, element, Path(source), object_store_id=object_store_id
            )
        outputs = (response or {}).get("outputs") or []
        if len(outputs) != 1:
            raise DatasetError(f"uploading {name} made {len(outputs)} datasets, not 1")
        dataset = self._wait_dataset(outputs[0]["id"], f"upload of {name}")
        if dataset.get("extension") != datatype:
            raise DatasetError(
                f"{name} uploaded as {dataset.get('extension')}, not {datatype}"
            )
        return dataset

    def _refuse_published_recipe(
        self, producer: Producer, accession: str, recipe: str
    ) -> None:
        existing = manifests_for_recipe(
            self.bundles_dir, producer.id, producer.version, accession, recipe
        )
        if existing:
            raise AlreadyPublished(existing[-1], same_run=False)

    def _bundle_path(self, accession: str, bundle: str) -> Path:
        return self.bundles_dir / accession / f"{bundle}.json"

    @contextmanager
    def _recipe_lock(
        self, producer: Producer, accession: str, recipe: str
    ) -> Iterator[Path]:
        """Hold the lock file for publishing this recipe: created, or
        refused if it exists, in one step, and removed once the publish
        succeeds or fails.

        A dotfile, not .json, so nothing reading the bundles dir takes it
        for a manifest. A lock left behind by a publisher that died is
        never broken here, only reported, since breaking a live one is the
        race the lock is there to stop.
        """
        path = (
            self.bundles_dir
            / accession
            / f".{producer.id}-v{producer.version}-{recipe}.lock"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                age: Optional[float] = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                age = None
            raise PublishInProgress(path, age) from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                taken = datetime.now(timezone.utc).isoformat()
                out.write(f"pid {os.getpid()} on {socket.gethostname()} at {taken}\n")
            yield path
        finally:
            path.unlink(missing_ok=True)

    def _check_assembly(self, accession: str) -> None:
        if accession not in self.assemblies:
            raise UnknownAssembly(
                f"{accession} isn't an assembly in the BRC catalog; "
                "a bundle is only published for one that is"
            )

    # Workflows

    def _unedited(self, stored_workflow_id: str) -> bool:
        """Whether a stored workflow still has only the version it was
        imported as. Editing it in Galaxy adds a version."""
        versions = self.client.get(f"/api/workflows/{stored_workflow_id}/versions")
        return isinstance(versions, list) and len(versions) == 1

    def workflow(self, producer: Producer) -> str:
        """The id of the producer's workflow in Galaxy, imported unless a
        workflow already carries the tag for this producer version and
        workflow file and has never been edited."""
        # Read once: the tag and the import come from the same bytes, even
        # if the file changes while Galaxy is being asked.
        source = _workflow_bytes(producer, self.assets_dir)
        tag = _tag_for(producer, source)
        # search narrows the listing; the exact tag is checked here because
        # Galaxy's tag search matches prefixes.
        listed = self.client.get("/api/workflows", params={"search": f"tag:{tag}"})
        tagged = [
            w
            for w in listed or []
            if tag in (w.get("tags") or []) and not w.get("deleted")
        ]
        unedited = [w for w in tagged if self._unedited(w["id"])]
        if unedited:
            chosen = max(unedited, key=lambda w: w.get("update_time") or "")
            logger.info("Reusing workflow %s (tagged %s)", chosen["id"], tag)
            return chosen["id"]
        if tagged:
            logger.info(
                "Workflow(s) %s tagged %s were edited in Galaxy; importing afresh",
                ", ".join(w["id"] for w in tagged),
                tag,
            )

        document = yaml.safe_load(source)
        document["tags"] = sorted(set(document.get("tags") or []) | {tag})
        created = self.client.post("/api/workflows", json={"workflow": document})
        logger.info("Imported workflow %s (tagged %s)", created["id"], tag)
        return created["id"]

    # run

    def run(
        self,
        producer: Producer,
        accession: str,
        inputs: Mapping[str, str],
        force: bool = False,
        intermediate_object_store_id: Optional[str] = None,
        outputs_object_store_id: Optional[str] = None,
    ) -> RunResult:
        """Upload the inputs (by label, each a local path or URL) and invoke
        the producer's workflow on them.

        The recipe comes from Galaxy's hashes of the uploaded inputs, so
        nothing is decided until they're in Galaxy. If that recipe is
        already published this stops before invoking anything, unless
        force. The bundle id also names the invocation, so it's only known
        once the workflow is invoked.

        Inputs bound to the assembly (source: assembly_fasta) aren't given:
        Galaxy fetches each from the URL the accession names.
        """
        self._check_assembly(accession)
        bound = assembly_inputs(producer, accession)
        given_bound = sorted(set(inputs) & set(bound))
        if given_bound:
            raise InputError(
                f"input {', '.join(given_bound)} of {producer.id} "
                f"v{producer.version} is {accession}'s own genome, fetched "
                "from the assembly; don't pass it"
            )
        expected = {i.label for i in producer.inputs} - set(bound)
        if set(inputs) != expected:
            missing = sorted(expected - set(inputs))
            extra = sorted(set(inputs) - expected)
            raise InputError(
                f"{producer.id} v{producer.version} takes inputs "
                f"{', '.join(sorted(expected))}"
                + (f"; missing {', '.join(missing)}" if missing else "")
                + (f"; unknown {', '.join(extra)}" if extra else "")
            )
        for label, source in inputs.items():
            if _is_url(source):
                # Caught here rather than once the run is done, when the
                # manifest records it.
                if not _recordable(_without_query(source)):
                    raise InputError(
                        f"input {label}: a URL can't carry a user name or password"
                    )
            elif not Path(source).is_file():
                raise InputError(f"input {label}: {source} is neither a file nor a URL")

        history = self.client.post(
            "/api/histories",
            json={"name": f"BRC assets: {producer.id} v{producer.version} {accession}"},
        )
        history_id = history["id"]
        logger.info("Created history %s", history_id)

        datasets: Dict[str, Dict[str, Any]] = {}
        for spec in producer.inputs:
            if spec.label in bound:
                dataset = self._upload(
                    history_id, bound[spec.label], spec.datatype, decompress=True
                )
            else:
                dataset = self._upload(history_id, inputs[spec.label], spec.datatype)
            datasets[spec.label] = dataset
            logger.info("Uploaded %s as dataset %s", spec.label, dataset["id"])
        digests = {
            label: self._recipe_input(label, dataset)
            for label, dataset in datasets.items()
        }
        recipe = recipe_hash(producer.id, producer.version, digests)
        if not force:
            self._refuse_published_recipe(producer, accession, recipe)

        workflow_id = self.workflow(producer)
        payload: Dict[str, Any] = {
            "history_id": history_id,
            "inputs": {
                label: {"id": dataset["id"], "src": "hda"}
                for label, dataset in datasets.items()
            },
            "inputs_by": "name",
        }
        if intermediate_object_store_id:
            payload["preferred_intermediate_object_store_id"] = (
                intermediate_object_store_id
            )
        if outputs_object_store_id:
            payload["preferred_outputs_object_store_id"] = outputs_object_store_id
        invoked = self.client.post(
            f"/api/workflows/{workflow_id}/invocations", json=payload
        )
        invocation = invoked[0] if isinstance(invoked, list) else invoked
        bundle = bundle_id(
            producer.id,
            producer.version,
            accession,
            recipe,
            run_hash(self.client.base_url, invocation["id"]),
        )
        logger.info("Invoked %s as invocation %s", bundle, invocation["id"])
        return RunResult(
            bundle_id=bundle,
            history_id=history_id,
            invocation_id=invocation["id"],
            stored_workflow_id=workflow_id,
            inputs=digests,
        )

    # wait

    def _invocation_jobs(self, invocation_id: str) -> List[Dict[str, Any]]:
        # Galaxy returns at most `limit` jobs per call.
        jobs: List[Dict[str, Any]] = []
        while True:
            page = self.client.get(
                "/api/jobs",
                params={
                    "invocation_id": invocation_id,
                    "limit": JOBS_PAGE,
                    "offset": len(jobs),
                },
            )
            jobs.extend(page or [])
            if len(page or []) < JOBS_PAGE:
                return jobs

    def wait(self, invocation_id: str) -> Dict[str, Any]:
        """Wait for every job of an invocation to finish; the invocation.

        Raises InvocationFailed, naming the jobs, unless every job and every
        output dataset is ok.
        """

        def check() -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
            invocation = self.client.get(f"/api/invocations/{invocation_id}")
            state = invocation.get("state")
            if state in FAILED_INVOCATION_STATES:
                messages = "; ".join(
                    str(m.get("reason") or m) for m in invocation.get("messages") or []
                )
                raise InvocationFailed(
                    f"invocation {invocation_id} is {state}"
                    + (f": {messages}" if messages else "")
                )
            if state not in SCHEDULED_INVOCATION_STATES:
                return None
            jobs = self._invocation_jobs(invocation_id)
            if not jobs or any(j.get("state") not in TERMINAL_JOB_STATES for j in jobs):
                return None
            return invocation, jobs

        invocation, jobs = self._poll(
            check, self.invocation_timeout, f"invocation {invocation_id}"
        )
        failed = [j for j in jobs if j.get("state") != "ok"]
        if failed:
            raise InvocationFailed(
                f"invocation {invocation_id} is {invocation.get('state')}, but "
                + ", ".join(f"job {j['id']} is {j.get('state')}" for j in failed),
                job_ids=[j["id"] for j in failed],
            )
        for label, ref in sorted((invocation.get("outputs") or {}).items()):
            dataset = self._dataset(ref["id"])
            if dataset.get("state") != "ok":
                raise InvocationFailed(
                    f"invocation {invocation_id}: output {label} ({ref['id']}) "
                    f"is {dataset.get('state')}"
                )
        logger.info("Invocation %s finished: %d jobs ok", invocation_id, len(jobs))
        return invocation

    # publish

    def _invocation_digests(
        self, producer: Producer, accession: str, invocation: Mapping[str, Any]
    ) -> Dict[str, RecipeInput]:
        """The invocation's input digests, by the producer's input labels.

        The invocation must have been given exactly the producer's inputs
        and nothing else: an extra (optional) input, an input parameter or
        a tool parameter set at invocation would change the outputs without
        changing the recipe. An input bound to the assembly must have been
        fetched from exactly the URL the accession names.
        """
        entries = list((invocation.get("inputs") or {}).values())
        refs = {entry.get("label"): entry for entry in entries}
        expected = {i.label for i in producer.inputs}
        if len(entries) != len(refs) or set(refs) != expected:
            raise InputError(
                f"invocation {invocation['id']} has inputs "
                f"{', '.join(sorted(str(k) for k in refs))}, but "
                f"{producer.id} v{producer.version} takes exactly "
                f"{', '.join(sorted(expected))}"
            )
        parameters = invocation.get("input_step_parameters") or {}
        if parameters:
            labels = sorted(
                str(p.get("label") if isinstance(p, dict) else key)
                for key, p in parameters.items()
            )
            raise InputError(
                f"invocation {invocation['id']} was given input parameters "
                f"{', '.join(labels)}; {producer.id} v{producer.version} takes none"
            )
        # Tool parameters set at invocation time (Galaxy's step
        # `parameters`) aren't on the invocation, only on its saved request.
        request = self.client.get(f"/api/invocations/{invocation['id']}/request")
        overridden = (request or {}).get("parameters") or {}
        if overridden:
            raise InputError(
                f"invocation {invocation['id']} was given tool parameters for "
                f"steps {', '.join(sorted(map(str, overridden)))}; "
                f"{producer.id} v{producer.version} runs its workflow as pinned"
            )
        bound = assembly_inputs(producer, accession)
        digests = {}
        for spec in producer.inputs:
            ref = refs[spec.label]
            if ref.get("src") != "hda":
                raise InputError(
                    f"input {spec.label} is a {ref.get('src')}, not a dataset"
                )
            dataset = self._dataset(ref["id"])
            if spec.label in bound:
                sources = _primary_sources(dataset)
                if sources != [bound[spec.label]]:
                    raise InputError(
                        f"input {spec.label} ({ref['id']}) of invocation "
                        f"{invocation['id']} should have been fetched from "
                        f"{bound[spec.label]}, {accession}'s genome, but Galaxy "
                        "has it from "
                        f"{', '.join(map(_shown, sources)) or 'an uploaded file'}"
                    )
            digests[spec.label] = self._recipe_input(spec.label, dataset)
        return digests

    def _check_workflow(
        self, producer: Producer, invocation: Mapping[str, Any]
    ) -> None:
        """Refuse an invocation of anything but the producer's workflow: a
        stored workflow tagged for this producer version and workflow file,
        never edited since it was imported, so the version invoked is the
        one imported from the file."""
        # instance=true looks the stored workflow up by the version invoked.
        workflow = self.client.get(
            f"/api/workflows/{invocation['workflow_id']}", params={"instance": "true"}
        )
        tag = workflow_tag(producer, self.assets_dir)
        if tag not in (workflow.get("tags") or []):
            raise OutputMismatch(
                f"invocation {invocation['id']} ran workflow {workflow.get('id')}, "
                f"which isn't tagged {tag}"
            )
        # Not the show's `version`: with instance=true Galaxy counts it from
        # the newest version, so an edited workflow's newest reads as 0.
        if not self._unedited(workflow["id"]):
            raise OutputMismatch(
                f"invocation {invocation['id']} ran workflow {workflow['id']}, "
                "which has been edited in Galaxy since it was imported"
            )

    def _check_tools(self, producer: Producer, invocation_id: str) -> None:
        """Refuse a run whose jobs didn't all run a tool the workflow file
        pins, at the version it pins. Galaxy can run another installed
        version of a step's tool when the pinned one isn't there, and
        neither the workflow's tag nor its version count changes."""
        path = self.assets_dir / producer.workflow.file
        pinned = pinned_tools(
            yaml.safe_load(_workflow_bytes(producer, self.assets_dir)), path
        )
        for job in self._invocation_jobs(invocation_id):
            tool_id, version = job.get("tool_id"), _job_tool_version(job)
            if tool_id not in pinned or pinned[tool_id] not in (None, version):
                raise OutputMismatch(
                    f"invocation {invocation_id}: job {job.get('id')} ran "
                    f"{tool_id} {version}, which the workflow of "
                    f"{producer.id} v{producer.version} doesn't pin"
                )

    def _check_anonymous(self, url: str, size: int) -> None:
        """Anyone can HEAD the file, at its size, and fetch a byte range."""
        head = self.client.anonymous_head(url)
        if head.status_code != 200:
            raise AnonymousAccessError(f"anonymous HEAD {url} -> {head.status_code}")
        length = head.headers.get("content-length")
        if (
            length is None
            or not (length.isascii() and length.isdigit())
            or int(length) != size
        ):
            raise AnonymousAccessError(
                f"anonymous HEAD {url} gives Content-Length {length!r}, not {size}"
            )
        if size == 0:
            return
        ranged = self.client.anonymous_first_byte(url)
        if ranged.status_code != 206:
            raise AnonymousAccessError(
                f"anonymous GET {url} with Range: bytes=0-0 -> {ranged.status_code}, "
                "not 206"
            )
        expected_range = f"bytes 0-0/{size}"
        if ranged.content_range != expected_range or len(ranged.content) != 1:
            raise AnonymousAccessError(
                f"anonymous GET {url} with Range: bytes=0-0 gives Content-Range "
                f"{ranged.content_range} and {len(ranged.content)} bytes, "
                f"not {expected_range} and 1 byte"
            )

    def _display_url(self, dataset_id: str, datatype: str) -> str:
        base = self.client.base_url
        return f"{base}/api/datasets/{dataset_id}/display?to_ext={datatype}"

    def _bundle_file(
        self,
        dataset_id: str,
        role: str,
        filename: str,
        datatype: str,
        index: Optional[BundleIndexFile] = None,
    ) -> BundleFile:
        """Record a dataset by its sha256 and size, as Galaxy has them. It
        needn't be public yet; that's checked once everything is."""
        digest = self._digest(dataset_id)
        return BundleFile(
            role=role,
            filename=filename,
            datatype=datatype,
            dataset_id=dataset_id,
            url=self._display_url(dataset_id, datatype),
            size=digest.size,
            sha256=digest.sha256,
            index=index,
        )

    def _index_file(
        self, dataset_id: str, metadata_file: str, filename: str
    ) -> BundleIndexFile:
        # Galaxy keeps no hash of metadata files, so this one is downloaded,
        # with the key, since the dataset may not be public yet.
        path = f"/api/datasets/{dataset_id}/metadata_file"
        sha256, size = self.client.download(
            path, params={"metadata_file": metadata_file}
        )
        url = f"{self.client.base_url}{path}?metadata_file={metadata_file}"
        return BundleIndexFile(filename=filename, url=url, size=size, sha256=sha256)

    def _ro_crate(self, invocation: Mapping[str, Any]) -> BundleFile:
        """Export the invocation's Workflow Run RO-Crate, upload it back into
        its history, and check Galaxy has the bytes exported. Making it
        public is left to the caller, with everything else."""
        invocation_id = invocation["id"]
        request = self.client.post(
            f"/api/invocations/{invocation_id}/prepare_store_download",
            # The files are published on their own; with them the crate
            # repeats every dataset's bytes (54 MB for a 23 MB BAM run).
            json={"model_store_format": "rocrate.zip", "include_files": False},
        )
        storage_id = request["storage_request_id"]
        self._poll(
            lambda: (
                True
                if self.client.get(f"/api/short_term_storage/{storage_id}/ready")
                is True
                else None
            ),
            self.export_timeout,
            f"the RO-Crate of invocation {invocation_id}",
        )
        # Published beside the outputs, so stored where they were asked to
        # be, not in the history's default (maybe scratch) store.
        request = self.client.get(f"/api/invocations/{invocation_id}/request") or {}
        with tempfile.TemporaryDirectory(prefix="brc-ro-crate-") as workdir:
            local = Path(workdir) / RO_CRATE_FILENAME
            sha256, size = self.client.download(
                f"/api/short_term_storage/{storage_id}", local
            )
            dataset = self._upload(
                invocation["history_id"],
                str(local),
                RO_CRATE_DATATYPE,
                binary=True,
                object_store_id=request.get("preferred_outputs_object_store_id")
                or request.get("preferred_object_store_id"),
            )
        crate = self._bundle_file(
            dataset["id"], RO_CRATE_ROLE, RO_CRATE_FILENAME, RO_CRATE_DATATYPE
        )
        if (crate.sha256, crate.size) != (sha256, size):
            raise DatasetError(
                f"the RO-Crate changed on upload: exported {size} bytes "
                f"{sha256}, Galaxy has {crate.size} bytes {crate.sha256}"
            )
        logger.info("Uploaded the RO-Crate as dataset %s", dataset["id"])
        return crate

    def publish(
        self,
        producer: Producer,
        accession: str,
        invocation_id: str,
        force: bool = False,
    ) -> PublishResult:
        """Check, make public and record an invocation's outputs, and write
        the bundle's manifest.

        Waits for the invocation first, so it works the same on one just
        started and one long finished. Every check runs before the manifest
        is written; if any fails, nothing is. Everything that doesn't need
        public access (states, datatypes, indexes, hashes, the RO-Crate)
        runs before anything is made public; only the anonymous probes come
        after. Permissions aren't restored if a probe then fails.

        A run already published is always refused. Another run of the same
        recipe is refused unless force, which publishes this one as a new
        bundle beside it; nothing ever replaces a manifest. Publishes of
        one recipe, force or not, take turns: a lock file in the bundles dir
        is held from the recipe check to the manifest, and a second publish
        is refused with PublishInProgress while it's held.
        """
        self._check_assembly(accession)
        invocation = self.wait(invocation_id)
        self._check_workflow(producer, invocation)
        self._check_tools(producer, invocation_id)
        digests = self._invocation_digests(producer, accession, invocation)
        recipe = recipe_hash(producer.id, producer.version, digests)
        bundle = bundle_id(
            producer.id,
            producer.version,
            accession,
            recipe,
            run_hash(self.client.base_url, invocation_id),
        )
        # Held from the recipe check to the manifest, so two publishers of
        # one recipe (from different runs) can't both pass the check.
        with self._recipe_lock(producer, accession, recipe):
            return self._publish(
                producer, accession, invocation, digests, recipe, bundle, force
            )

    def _publish(
        self,
        producer: Producer,
        accession: str,
        invocation: Mapping[str, Any],
        digests: Dict[str, RecipeInput],
        recipe: str,
        bundle: str,
        force: bool,
    ) -> PublishResult:
        invocation_id = invocation["id"]
        path = self._bundle_path(accession, bundle)
        if path.exists():
            raise AlreadyPublished(path, same_run=True)
        if not force:
            self._refuse_published_recipe(producer, accession, recipe)

        outputs = invocation.get("outputs") or {}
        datasets = {}
        for output in producer.outputs:
            ref = outputs.get(output.label)
            if ref is None or ref.get("src") != "hda":
                raise OutputMismatch(
                    f"invocation {invocation_id} has no output dataset "
                    f"labelled {output.label}"
                )
            dataset = self._dataset(ref["id"])
            if dataset.get("state") != "ok":
                raise DatasetError(
                    f"output {output.label} ({ref['id']}) is {dataset.get('state')}"
                )
            if dataset.get("extension") != output.datatype:
                raise OutputMismatch(
                    f"output {output.label} ({ref['id']}) is "
                    f"{dataset.get('extension')}, not {output.datatype}"
                )
            if output.index is not None:
                kinds = {m.get("file_type") for m in dataset.get("meta_files") or []}
                if output.index.metadata_file not in kinds:
                    raise OutputMismatch(
                        f"output {output.label} ({ref['id']}) has no "
                        f"{output.index.metadata_file} metadata file"
                    )
            datasets[output.label] = dataset

        files = []
        for output in producer.outputs:
            dataset_id = datasets[output.label]["id"]
            index = None
            if output.index is not None:
                index = self._index_file(
                    dataset_id, output.index.metadata_file, output.index.filename
                )
            files.append(
                self._bundle_file(
                    dataset_id, output.role, output.filename, output.datatype, index
                )
            )
            logger.info("Hashed %s (%s)", output.filename, dataset_id)

        ro_crate = self._ro_crate(invocation)
        manifest = BundleManifest(
            schema_version=1,
            bundle_id=bundle,
            published_at=datetime.now(timezone.utc),
            producer=ManifestProducer(id=producer.id, version=producer.version),
            subject=Subject(assembly=accession),
            recipe=Recipe(inputs=digests, recipe_hash=recipe),
            galaxy=GalaxyRun(
                base_url=self.client.base_url,
                invocation_id=invocation_id,
                history_id=invocation["history_id"],
                workflow_id=invocation["workflow_id"],
            ),
            files=files,
            ro_crate=ro_crate,
        )
        check_bundle(manifest, producer)

        # Only now, with nothing left that could fail on its own, is
        # anything made public; then everything is checked as anyone sees it.
        published = [*files, ro_crate]
        for file in published:
            self._make_public(file.dataset_id)
        for file in published:
            self._check_anonymous(file.url, file.size)
            if file.index is not None:
                self._check_anonymous(file.index.url, file.index.size)
            logger.info("Checked %s (%s)", file.filename, file.dataset_id)

        check_bundle(manifest, producer)
        try:
            write_manifest(manifest, path)
        except FileExistsError:
            # Another publisher wrote this run's manifest since the check.
            raise AlreadyPublished(path, same_run=True) from None
        logger.info("Wrote %s", path)
        return PublishResult(manifest=manifest, path=path)
