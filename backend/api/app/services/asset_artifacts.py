"""Output hashing, index validation, property extraction, Workflow Run
RO-Crate export/stripping, and anonymous access probing for `AssetPublisher`."""

import gzip
import logging
import tempfile
import zlib
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    TypeVar,
)

from app.models.assets import (
    RO_CRATE_DATATYPE,
    RO_CRATE_FILENAME,
    RO_CRATE_ROLE,
    BundleFile,
    BundleIndexFile,
    InputDigest,
    Producer,
    ProducerProperty,
    PropertyValue,
    RecipeInput,
    check_properties,
)
from app.services.asset_crate import (
    CrateError,
    property_value_entities,
    strip_crate,
    upstream_bundle_entities,
)
from app.services.asset_galaxy import AnonymousAccessError, GalaxyClient
from app.services.asset_properties import EXTRACTORS, PropertyExtractionError
from app.services.asset_publish_requests import (
    _ARCHIVE_DOWNLOAD_DATATYPES,
    BAI_MAGIC,
    TBI_MAGIC,
    DatasetError,
    OutputMismatch,
    _file_digest,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class _AssetArtifactMixin:
    """Output artifact hashing, index verification, property extraction,
    RO-Crate publishing, and anonymous probing mixed into `AssetPublisher`."""

    if TYPE_CHECKING:
        client: GalaxyClient
        export_timeout: float

        def _poll(
            self, check: Callable[[], Optional[T]], timeout: float, what: str
        ) -> T: ...

        def _digest(self, dataset_id: str) -> InputDigest: ...

        def _upload(
            self,
            history_id: str,
            source: str,
            datatype: str,
            binary: bool = False,
            object_store_id: Optional[str] = None,
            decompress: bool = False,
        ) -> Dict[str, Any]: ...

    def _check_anonymous(self, url: str, size: int) -> None:
        """Anyone can HEAD the file, at its size, and fetch a byte range."""
        problem = self.client.anonymous.size_problem(url, size)
        if problem is not None:
            raise AnonymousAccessError(problem)
        if size == 0:
            return
        ranged = self.client.anonymous.first_byte(url)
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
        if datatype in _ARCHIVE_DOWNLOAD_DATATYPES:
            return f"{base}/api/datasets/{dataset_id}/display"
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
        with tempfile.TemporaryDirectory(prefix="brc-index-") as workdir:
            local = Path(workdir) / filename
            sha256, size = self.client.download(
                path, local, params={"metadata_file": metadata_file}
            )
            if filename.endswith(".bai"):
                with local.open("rb") as index:
                    magic = index.read(len(BAI_MAGIC))
                # Galaxy indexes a BAM whose longest reference is over 2^29 - 1
                # bp as CSI, and stores that as its bam_index as well; viewers
                # pick the parser by the .bai name and would fail on it.
                if magic != BAI_MAGIC:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a BAI index (Galaxy "
                        "makes a CSI index for a reference longer than 2^29 - 1 bp)"
                    )
            elif filename.endswith(".tbi"):
                # Tabix (.tbi) is BGZF-compressed and decompresses to TBI\x01
                # (unlike CSI\x01 or an arbitrary gzipped file).
                try:
                    with gzip.open(local, "rb") as index:
                        magic = index.read(len(TBI_MAGIC))
                except (OSError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a valid gzipped tabix "
                        f"index: {exc}"
                    ) from exc
                if magic != TBI_MAGIC:
                    raise OutputMismatch(
                        f"dataset {dataset_id}'s {metadata_file} is published as "
                        f"{filename}, but {filename} isn't a TBI tabix index"
                    )
        url = f"{self.client.base_url}{path}?metadata_file={metadata_file}"
        return BundleIndexFile(filename=filename, url=url, size=size, sha256=sha256)

    def _extract_properties(
        self, producer: Producer, files: Sequence[BundleFile]
    ) -> Optional[Dict[str, PropertyValue]]:
        if producer.property_extractor is None:
            return None
        extractor = EXTRACTORS.get(producer.property_extractor)
        if extractor is None:
            raise OutputMismatch(
                f"unknown property_extractor {producer.property_extractor!r}"
            )
        by_role = {file.role: file for file in files}
        with tempfile.TemporaryDirectory(prefix="brc-props-") as workdir:
            downloaded: Dict[str, Path] = {}
            for role in sorted(extractor.roles):
                file = by_role[role]
                local = Path(workdir) / file.filename
                self.client.download(
                    f"/api/datasets/{file.dataset_id}/display",
                    local,
                    params=(
                        None
                        if file.datatype in _ARCHIVE_DOWNLOAD_DATATYPES
                        else {"to_ext": file.datatype}
                    ),
                )
                downloaded[role] = local
            try:
                extracted = extractor.extract(downloaded)
            except PropertyExtractionError as exc:
                raise OutputMismatch(
                    f"{producer.property_extractor} failed: {exc}"
                ) from exc

        try:
            check_properties(extracted, producer)
        except ValueError as exc:
            raise OutputMismatch(
                f"{producer.property_extractor} produced invalid properties: {exc}"
            ) from exc
        return extracted

    def _ro_crate(
        self,
        invocation: Mapping[str, Any],
        properties: Optional[Mapping[str, PropertyValue]] = None,
        property_specs: Sequence[ProducerProperty] = (),
        recipe_inputs: Optional[Mapping[str, RecipeInput]] = None,
    ) -> BundleFile:
        """Export the invocation's Workflow Run RO-Crate, strip its jobs'
        internals, attach any bundle properties and upstream bundle provenance
        as PropertyValue nodes, upload it back into its history, and check
        Galaxy has the stripped bytes. Making it public is left to the caller,
        with everything else."""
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
            exported = Path(workdir) / "exported.zip"
            self.client.download(f"/api/short_term_storage/{storage_id}", exported)
            local = Path(workdir) / RO_CRATE_FILENAME
            entities: List[Dict[str, Any]] = []
            if properties is not None:
                entities.extend(property_value_entities(properties, property_specs))
            if recipe_inputs:
                entities.extend(upstream_bundle_entities(recipe_inputs))
            try:
                strip_crate(exported, local, extra_entities=entities)
            except CrateError as exc:
                raise DatasetError(str(exc)) from exc
            sha256, size = _file_digest(local)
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
                f"the RO-Crate changed on upload: sent {size} bytes "
                f"{sha256}, Galaxy has {crate.size} bytes {crate.sha256}"
            )
        logger.info("Uploaded the RO-Crate as dataset %s", dataset["id"])
        return crate
