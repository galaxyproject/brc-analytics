"""Safe HTTP-Range ZIP archive reader for immutable comparative asset bundles.

Reads a remote ZIP archive's End of Central Directory (including EOCD comments
and ZIP64 records) and Central Directory via bounded HTTP 206 Range requests,
caches the parsed directory in a bounded LRU keyed by immutable `bundle_id`,
and reads individual member entries in bounded Range requests with CRC32 and
decompression-bomb verification.
"""

from __future__ import annotations

import logging
import stat
import struct
import time
import zlib
from dataclasses import dataclass
from typing import Callable, Dict, Mapping, Optional, Protocol, Tuple

import httpx

from app.services.asset_galaxy import (
    DEFAULT_ANONYMOUS_FETCH_TIMEOUT,
    AnonymousAccessError,
    AnonymousClient,
    RangeSlice,
)
from app.services.single_flight_cache import SingleFlightLruCache

logger = logging.getLogger(__name__)

# Signatures
_SIG_LOCAL_FILE = b"PK\x03\x04"
_SIG_CENTRAL_DIR = b"PK\x01\x02"
_SIG_EOCD = b"PK\x05\x06"
_SIG_ZIP64_EOCD = b"PK\x06\x06"
_SIG_ZIP64_LOCATOR = b"PK\x06\x07"

_EOCD_MIN_SIZE = 22
_ZIP64_LOCATOR_SIZE = 20
_ZIP64_EOCD_MIN_SIZE = 56
_CD_HEADER_SIZE = 46
_LOCAL_HEADER_SIZE = 30
_MAX_EOCD_COMMENT = 65535

_U16_MAX = 0xFFFF
_U32_MAX = 0xFFFFFFFF

# Tail window covers max EOCD comment + EOCD + ZIP64 locator in one read.
TAIL_READ_BYTES = _MAX_EOCD_COMMENT + _EOCD_MIN_SIZE + _ZIP64_LOCATOR_SIZE
# Extra bytes beyond 30 + utf8 filename length to absorb typical local extra
# fields (timestamps, ZIP64 sizes) in a single Range read.
LOCAL_HEADER_SLACK = 512

MAX_ZIP_ENTRIES = 100_000
MAX_CD_BYTES = 64 * 1024 * 1024
MAX_ENTRY_COMPRESSED_BYTES = 16 * 1024 * 1024
MAX_ENTRY_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_CACHED_INDEXES = 32
MAX_CACHED_ZIP_INDEX_BYTES = 128 * 1024 * 1024
MAX_CONCURRENT_ZIP_INDEX_LOADS = 16
FETCH_TIMEOUT = DEFAULT_ANONYMOUS_FETCH_TIMEOUT
FAILURE_TTL = 60.0

_DECOMPRESS_CHUNK = 64 * 1024


class RemoteZipError(RuntimeError):
    """A remote ZIP archive could not be fetched, parsed, or verified."""


class RemoteZipEntryNotFound(RemoteZipError):
    """The requested entry path does not exist in the remote ZIP archive."""


class RangeTransport(Protocol):
    """Fetches a verified HTTP 206 byte range from an immutable remote file."""

    def read_range(
        self,
        url: str,
        start: int,
        end: int,
        expected_total: Optional[int] = None,
        *,
        if_match: Optional[str] = None,
        if_unmodified_since: Optional[str] = None,
    ) -> RangeSlice: ...


class GalaxyRangeTransport:
    """Anonymous HTTP Range transport backed by AnonymousClient."""

    def __init__(
        self,
        timeout: float = FETCH_TIMEOUT,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self._timeout = timeout
        self._transport = transport

    def read_range(
        self,
        url: str,
        start: int,
        end: int,
        expected_total: Optional[int] = None,
        *,
        if_match: Optional[str] = None,
        if_unmodified_since: Optional[str] = None,
    ) -> RangeSlice:
        try:
            with AnonymousClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                return client.read_range(
                    url,
                    start,
                    end,
                    expected_total=expected_total,
                    if_match=if_match,
                    if_unmodified_since=if_unmodified_since,
                )
        except AnonymousAccessError as exc:
            raise RemoteZipError(str(exc)) from exc


@dataclass(frozen=True)
class ZipEntry:
    """One validated file entry parsed from a ZIP Central Directory."""

    name: str
    compression: int
    crc32: int
    compressed_size: int
    uncompressed_size: int
    local_header_offset: int
    flags: int = 0


@dataclass(frozen=True)
class RemoteZipIndex:
    """Parsed Central Directory of one immutable ZIP bundle."""

    bundle_id: str
    total_size: int
    etag: Optional[str]
    last_modified: Optional[str]
    entries: Mapping[str, ZipEntry]
    cd_offset: int = 0


def gunzip_bounded(raw: bytes, max_bytes: int) -> bytes:
    """Decompress gzip bytes with a hard ceiling on expanded size.

    Uses incremental decompression so a gzip bomb cannot exhaust memory before
    the size check fires. Supports multi-member gzip streams and rejects
    trailing non-gzip garbage.
    """
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    out = bytearray()
    remaining = memoryview(raw)
    if not remaining:
        raise RemoteZipError("empty gzip payload")
    try:
        while remaining:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            pos = 0
            while pos < len(remaining) and not decomp.eof:
                chunk = remaining[pos : pos + _DECOMPRESS_CHUNK]
                pos += len(chunk)
                allow = max_bytes - len(out) + 1
                piece = decomp.decompress(chunk, allow)
                if len(out) + len(piece) > max_bytes:
                    raise RemoteZipError(
                        f"gzip payload expands beyond {max_bytes} bytes"
                    )
                out.extend(piece)
                if decomp.unconsumed_tail:
                    raise RemoteZipError(
                        f"gzip payload expands beyond {max_bytes} bytes"
                    )
            if not decomp.eof:
                raise RemoteZipError("truncated gzip payload")
            tail = decomp.flush()
            if len(out) + len(tail) > max_bytes:
                raise RemoteZipError(f"gzip payload expands beyond {max_bytes} bytes")
            out.extend(tail)
            # unused_data holds bytes from the last chunk after the gzip trailer,
            # plus any unread chunks from remaining[pos:].
            unused_len = len(decomp.unused_data)
            next_offset = pos - unused_len
            if next_offset <= 0:
                raise RemoteZipError("malformed gzip stream")
            remaining = remaining[next_offset:]
    except zlib.error as exc:
        raise RemoteZipError(f"invalid gzip payload: {exc}") from exc
    return bytes(out)


def _validate_entry_name(raw_name: bytes, flags: int) -> Tuple[str, bool]:
    """Decode and validate a ZIP entry path, returning (name, is_dir)."""
    try:
        name = raw_name.decode("utf-8")
    except UnicodeDecodeError as exc:
        if flags & 0x0800:
            raise RemoteZipError("ZIP entry has invalid UTF-8 filename") from exc
        raise RemoteZipError("ZIP entry filename is not valid UTF-8") from exc
    if not name or "\x00" in name or "\\" in name:
        raise RemoteZipError(f"unsafe ZIP entry name: {name!r}")
    if name.startswith("/"):
        raise RemoteZipError(f"absolute ZIP entry path: {name!r}")
    is_dir = name.endswith("/")
    trimmed = name.rstrip("/")
    if not trimmed:
        raise RemoteZipError(f"empty ZIP entry path: {name!r}")
    parts = trimmed.split("/")
    for part in parts:
        if not part or part in {".", ".."}:
            raise RemoteZipError(f"unsafe ZIP entry path segment in {name!r}")
    return trimmed, is_dir


def _is_weak_etag(etag: Optional[str]) -> bool:
    return etag is not None and etag.lstrip().startswith("W/")


def _require_initial_validators(
    etag: Optional[str], last_modified: Optional[str]
) -> None:
    if _is_weak_etag(etag):
        raise RemoteZipError("remote ZIP returned weak ETag validator")
    if etag is None and last_modified is None:
        raise RemoteZipError("remote ZIP response missing identity validator")


def _check_identity_match(
    index_etag: Optional[str],
    index_last_modified: Optional[str],
    other: RangeSlice,
) -> None:
    """Confirm a follow-up Range read came from the same underlying object."""
    _require_initial_validators(index_etag, index_last_modified)
    if _is_weak_etag(other.etag):
        raise RemoteZipError("remote ZIP returned weak ETag validator")
    if index_etag is not None:
        if other.etag is None:
            raise RemoteZipError("remote ZIP ETag missing on follow-up Range read")
        if other.etag != index_etag:
            raise RemoteZipError(
                f"remote ZIP ETag changed between Range reads "
                f"({index_etag!r} -> {other.etag!r})"
            )
    if index_last_modified is not None:
        if other.last_modified is None:
            raise RemoteZipError(
                "remote ZIP Last-Modified missing on follow-up Range read"
            )
        if other.last_modified != index_last_modified:
            raise RemoteZipError("remote ZIP Last-Modified changed between Range reads")


def _find_eocd(tail: bytes) -> Tuple[int, int, int, int, int, int, int]:
    """Locate the ZIP End of Central Directory inside a tail buffer.

    Returns (eocd_pos, disk_no, cd_disk, disk_entries, total_entries, cd_size,
    cd_offset). Scans backwards and checks comment length so a comment
    containing PK\\x05\\x06 cannot spoof the EOCD.
    """
    max_start = len(tail) - _EOCD_MIN_SIZE
    min_start = max(0, len(tail) - _EOCD_MIN_SIZE - _MAX_EOCD_COMMENT)
    pos = max_start
    while pos >= min_start:
        idx = tail.rfind(_SIG_EOCD, min_start, pos + len(_SIG_EOCD))
        if idx < 0:
            break
        (
            disk_no,
            cd_disk,
            disk_entries,
            total_entries,
            cd_size,
            cd_offset,
            comment_len,
        ) = struct.unpack_from("<HHHHIIH", tail, idx + 4)
        if idx + _EOCD_MIN_SIZE + comment_len == len(tail):
            return (
                idx,
                disk_no,
                cd_disk,
                disk_entries,
                total_entries,
                cd_size,
                cd_offset,
            )
        pos = idx - 1
    raise RemoteZipError("ZIP End of Central Directory not found")


def _parse_zip64_extra(
    extra: bytes,
    uncomp_size: int,
    comp_size: int,
    local_offset: int,
    disk_start: int,
) -> Tuple[int, int, int, int]:
    """Resolve ZIP64 extended information extra field (header id 0x0001)."""
    pos = 0
    while pos + 4 <= len(extra):
        header_id, data_size = struct.unpack_from("<HH", extra, pos)
        pos += 4
        if pos + data_size > len(extra):
            raise RemoteZipError("truncated ZIP extra field in central directory")
        if header_id == 0x0001:
            field = extra[pos : pos + data_size]
            fpos = 0
            if uncomp_size == _U32_MAX:
                if fpos + 8 > len(field):
                    raise RemoteZipError("truncated ZIP64 uncompressed size")
                (uncomp_size,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if comp_size == _U32_MAX:
                if fpos + 8 > len(field):
                    raise RemoteZipError("truncated ZIP64 compressed size")
                (comp_size,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if local_offset == _U32_MAX:
                if fpos + 8 > len(field):
                    raise RemoteZipError("truncated ZIP64 local header offset")
                (local_offset,) = struct.unpack_from("<Q", field, fpos)
                fpos += 8
            if disk_start == _U16_MAX:
                if fpos + 4 > len(field):
                    raise RemoteZipError("truncated ZIP64 disk start")
                (disk_start,) = struct.unpack_from("<I", field, fpos)
                fpos += 4
            return uncomp_size, comp_size, local_offset, disk_start
        pos += data_size
    raise RemoteZipError("ZIP64 sentinel present without 0x0001 extra field")


def _parse_central_directory(
    cd_bytes: bytes,
    expected_entries: int,
    cd_offset: int,
) -> Dict[str, ZipEntry]:
    """Parse and validate every entry in a ZIP Central Directory."""
    entries: Dict[str, ZipEntry] = {}
    seen_all: set[str] = set()
    pos = 0
    for _ in range(expected_entries):
        if pos + _CD_HEADER_SIZE > len(cd_bytes):
            raise RemoteZipError("truncated ZIP central directory header")
        if cd_bytes[pos : pos + 4] != _SIG_CENTRAL_DIR:
            raise RemoteZipError("invalid ZIP central directory entry signature")
        (
            version_made_by,
            _version_needed,
            flags,
            compression,
            _mod_time,
            _mod_date,
            crc32,
            comp_size,
            uncomp_size,
            fname_len,
            extra_len,
            comment_len,
            disk_start,
            _internal_attr,
            external_attr,
            local_offset,
        ) = struct.unpack_from("<HHHHHHIIIHHHHHII", cd_bytes, pos + 4)
        pos += _CD_HEADER_SIZE
        end_meta = pos + fname_len + extra_len + comment_len
        if end_meta > len(cd_bytes):
            raise RemoteZipError("truncated ZIP central directory variable fields")
        raw_name = cd_bytes[pos : pos + fname_len]
        extra = cd_bytes[pos + fname_len : pos + fname_len + extra_len]
        pos = end_meta

        if flags & 0x0001:
            raise RemoteZipError("encrypted ZIP entries are not supported")

        name, is_dir = _validate_entry_name(raw_name, flags)
        if name in seen_all:
            raise RemoteZipError(f"duplicate ZIP entry name: {name!r}")
        seen_all.add(name)

        # Reject Unix symlinks (host OS == 3 and S_ISLNK in upper 16 bits).
        if (version_made_by >> 8) == 3:
            mode = (external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise RemoteZipError(f"symlink ZIP entry rejected: {name!r}")

        if (
            uncomp_size == _U32_MAX
            or comp_size == _U32_MAX
            or local_offset == _U32_MAX
            or disk_start == _U16_MAX
        ):
            uncomp_size, comp_size, local_offset, disk_start = _parse_zip64_extra(
                extra, uncomp_size, comp_size, local_offset, disk_start
            )

        if disk_start != 0:
            raise RemoteZipError("multi-disk ZIP archives are not supported")

        if is_dir:
            continue

        if compression not in (0, 8):
            raise RemoteZipError(
                f"unsupported ZIP compression method {compression} for {name!r}"
            )
        if local_offset + _LOCAL_HEADER_SIZE + comp_size > cd_offset:
            raise RemoteZipError(f"ZIP entry {name!r} extends past central directory")

        entries[name] = ZipEntry(
            name=name,
            compression=compression,
            crc32=crc32,
            compressed_size=comp_size,
            uncompressed_size=uncomp_size,
            local_header_offset=local_offset,
            flags=flags,
        )

    if pos != len(cd_bytes):
        raise RemoteZipError(
            f"unexpected trailing bytes in ZIP central directory "
            f"({len(cd_bytes) - pos} bytes)"
        )
    return entries


def _decompress_entry(
    entry: ZipEntry,
    compressed: bytes,
    max_uncompressed_bytes: int,
) -> bytes:
    """Decompress and CRC32-verify one ZIP entry with strict size caps."""
    if len(compressed) != entry.compressed_size:
        raise RemoteZipError(
            f"ZIP entry {entry.name!r}: expected {entry.compressed_size} "
            f"compressed bytes, got {len(compressed)}"
        )
    limit = min(entry.uncompressed_size, max_uncompressed_bytes)
    if entry.compression == 0:
        if entry.compressed_size != entry.uncompressed_size:
            raise RemoteZipError(
                f"stored ZIP entry {entry.name!r} has mismatched sizes"
            )
        if entry.uncompressed_size > max_uncompressed_bytes:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} exceeds limit {max_uncompressed_bytes}"
            )
        data = compressed
    elif entry.compression == 8:
        decomp = zlib.decompressobj(-zlib.MAX_WBITS)
        out = bytearray()
        view = memoryview(compressed)
        pos = 0
        try:
            while pos < len(view):
                chunk = view[pos : pos + _DECOMPRESS_CHUNK]
                pos += len(chunk)
                allow = limit - len(out) + 1
                piece = decomp.decompress(chunk, allow)
                if len(out) + len(piece) > limit:
                    raise RemoteZipError(
                        f"ZIP entry {entry.name!r} expands past {limit} bytes"
                    )
                out.extend(piece)
                if decomp.unconsumed_tail:
                    raise RemoteZipError(
                        f"ZIP entry {entry.name!r} expands past {limit} bytes"
                    )
                if decomp.eof:
                    if pos < len(view) or decomp.unused_data:
                        raise RemoteZipError(
                            f"ZIP entry {entry.name!r} has trailing compressed data"
                        )
                    break
            tail = decomp.flush()
            if len(out) + len(tail) > limit:
                raise RemoteZipError(
                    f"ZIP entry {entry.name!r} expands past {limit} bytes"
                )
            out.extend(tail)
        except zlib.error as exc:
            raise RemoteZipError(
                f"failed to inflate ZIP entry {entry.name!r}: {exc}"
            ) from exc
        if not decomp.eof:
            raise RemoteZipError(f"truncated deflate stream for {entry.name!r}")
        data = bytes(out)
    else:
        raise RemoteZipError(f"unsupported ZIP compression method {entry.compression}")

    if len(data) != entry.uncompressed_size:
        raise RemoteZipError(
            f"ZIP entry {entry.name!r} expanded to {len(data)} bytes, "
            f"expected {entry.uncompressed_size}"
        )
    actual_crc = zlib.crc32(data) & 0xFFFFFFFF
    if actual_crc != entry.crc32:
        raise RemoteZipError(
            f"ZIP entry {entry.name!r} CRC32 mismatch "
            f"(expected {entry.crc32:#010x}, got {actual_crc:#010x})"
        )
    return data


class RemoteZipReader:
    """Bounded-LRU HTTP-Range ZIP directory cache and member reader."""

    def __init__(
        self,
        transport: Optional[RangeTransport] = None,
        *,
        max_cached_indexes: int = MAX_CACHED_INDEXES,
        max_cached_index_bytes: int = MAX_CACHED_ZIP_INDEX_BYTES,
        max_concurrent_loads: int = MAX_CONCURRENT_ZIP_INDEX_LOADS,
        max_entries: int = MAX_ZIP_ENTRIES,
        max_cd_bytes: int = MAX_CD_BYTES,
        max_entry_compressed_bytes: int = MAX_ENTRY_COMPRESSED_BYTES,
        max_entry_uncompressed_bytes: int = MAX_ENTRY_UNCOMPRESSED_BYTES,
        tail_read_bytes: int = TAIL_READ_BYTES,
        local_header_slack: int = LOCAL_HEADER_SLACK,
        failure_ttl: float = FAILURE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._transport: RangeTransport = transport or GalaxyRangeTransport()
        self._max_entries = max_entries
        self._max_cd_bytes = max_cd_bytes
        self._max_comp = max_entry_compressed_bytes
        self._max_uncomp = max_entry_uncompressed_bytes
        self._tail_read_bytes = max(_EOCD_MIN_SIZE, tail_read_bytes)
        self._local_slack = max(0, local_header_slack)

        self._index_cache: SingleFlightLruCache[str, RemoteZipIndex, RemoteZipError] = (
            SingleFlightLruCache(
                max_entries=max_cached_indexes,
                max_bytes=max_cached_index_bytes,
                max_concurrent_loads=max_concurrent_loads,
                error_cls=RemoteZipError,
                failure_ttl=failure_ttl,
                weigh=lambda idx: 1024 + len(idx.entries) * 256,
                clock=clock,
            )
        )

    def get_index(self, bundle_id: str, url: str, expected_size: int) -> RemoteZipIndex:
        """Return the cached Central Directory for bundle_id, fetching it via
        bounded HTTP Range requests on first use."""
        return self._index_cache.get_or_load(
            bundle_id,
            lambda: self._load_index(bundle_id, url, expected_size),
            format_error=lambda key, exc: f"bundle {key}: {exc}",
            on_error=lambda reason: logger.error(
                "Remote ZIP index unavailable: %s", reason
            ),
        )

    def _read_verified_range(
        self,
        url: str,
        start: int,
        end: int,
        expected_total: int,
        etag: Optional[str],
        last_modified: Optional[str],
    ) -> RangeSlice:
        sl = self._transport.read_range(
            url,
            start,
            end,
            expected_total=expected_total,
            if_match=etag,
            if_unmodified_since=last_modified if etag is None else None,
        )
        _check_identity_match(etag, last_modified, sl)
        return sl

    def _load_index(
        self, bundle_id: str, url: str, expected_size: int
    ) -> RemoteZipIndex:
        if expected_size < _EOCD_MIN_SIZE:
            raise RemoteZipError(
                f"archive size {expected_size} is too small to be a ZIP"
            )
        tail_len = min(expected_size, self._tail_read_bytes)
        tail_start = expected_size - tail_len
        tail_slice = self._transport.read_range(
            url, tail_start, expected_size - 1, expected_total=expected_size
        )
        if tail_slice.total_size != expected_size:
            raise RemoteZipError(
                f"archive total size mismatch: expected {expected_size}, "
                f"got {tail_slice.total_size}"
            )
        tail = tail_slice.content
        if len(tail) != tail_len:
            raise RemoteZipError(
                f"archive tail short read: expected {tail_len}, got {len(tail)}"
            )
        etag = tail_slice.etag
        last_modified = tail_slice.last_modified
        _require_initial_validators(etag, last_modified)

        (
            eocd_rel,
            disk_no,
            cd_disk,
            disk_entries,
            total_entries,
            cd_size,
            cd_offset,
        ) = _find_eocd(tail)
        eocd_abs = tail_start + eocd_rel

        needs_zip64 = (
            disk_no == _U16_MAX
            or cd_disk == _U16_MAX
            or disk_entries == _U16_MAX
            or total_entries == _U16_MAX
            or cd_size == _U32_MAX
            or cd_offset == _U32_MAX
        )

        # Check for ZIP64 EOCD locator immediately preceding the EOCD record.
        loc_bytes: Optional[bytes] = None
        if eocd_abs >= _ZIP64_LOCATOR_SIZE:
            loc_abs = eocd_abs - _ZIP64_LOCATOR_SIZE
            if loc_abs >= tail_start:
                loc_rel = loc_abs - tail_start
                candidate = tail[loc_rel : loc_rel + _ZIP64_LOCATOR_SIZE]
                if candidate[:4] == _SIG_ZIP64_LOCATOR:
                    loc_bytes = candidate
            elif needs_zip64:
                loc_slice = self._read_verified_range(
                    url,
                    loc_abs,
                    eocd_abs - 1,
                    expected_size,
                    etag,
                    last_modified,
                )
                if loc_slice.content[:4] == _SIG_ZIP64_LOCATOR:
                    loc_bytes = loc_slice.content

        if loc_bytes is not None:
            z64_disk, z64_eocd_offset, z64_total_disks = struct.unpack_from(
                "<IQI", loc_bytes, 4
            )
            if z64_disk != 0 or z64_total_disks != 1:
                raise RemoteZipError("multi-disk ZIP64 archives are not supported")
            if z64_eocd_offset + _ZIP64_EOCD_MIN_SIZE > eocd_abs:
                raise RemoteZipError("ZIP64 EOCD offset is out of bounds")
            if z64_eocd_offset >= tail_start:
                zrel = z64_eocd_offset - tail_start
                z64_record = tail[zrel : zrel + _ZIP64_EOCD_MIN_SIZE]
            else:
                z64_slice = self._read_verified_range(
                    url,
                    z64_eocd_offset,
                    z64_eocd_offset + _ZIP64_EOCD_MIN_SIZE - 1,
                    expected_size,
                    etag,
                    last_modified,
                )
                z64_record = z64_slice.content
            if z64_record[:4] != _SIG_ZIP64_EOCD:
                raise RemoteZipError("invalid ZIP64 EOCD signature")
            (
                z64_rec_size,
                _v_made,
                _v_need,
                z_disk_no,
                z_cd_disk,
                z_disk_entries,
                z_total_entries,
                z_cd_size,
                z_cd_offset,
            ) = struct.unpack_from("<QHHIIQQQQ", z64_record, 4)
            if z64_rec_size < _ZIP64_EOCD_MIN_SIZE - 12:
                raise RemoteZipError("invalid ZIP64 EOCD record size")
            disk_no = z_disk_no
            cd_disk = z_cd_disk
            disk_entries = z_disk_entries
            total_entries = z_total_entries
            cd_size = z_cd_size
            cd_offset = z_cd_offset
            cd_end_limit = z64_eocd_offset
        else:
            if needs_zip64:
                raise RemoteZipError("ZIP64 sentinel present without ZIP64 locator")
            cd_end_limit = eocd_abs

        if disk_no != 0 or cd_disk != 0 or disk_entries != total_entries:
            raise RemoteZipError("multi-disk ZIP archives are not supported")
        if total_entries > self._max_entries:
            raise RemoteZipError(
                f"ZIP archive has {total_entries} entries, exceeding limit "
                f"{self._max_entries}"
            )
        if cd_size > self._max_cd_bytes:
            raise RemoteZipError(
                f"ZIP central directory is {cd_size} bytes, exceeding limit "
                f"{self._max_cd_bytes}"
            )
        if cd_offset + cd_size > cd_end_limit:
            raise RemoteZipError("ZIP central directory extends past EOCD")

        if cd_size == 0:
            cd_bytes = b""
        elif cd_offset >= tail_start and cd_offset + cd_size <= expected_size:
            rel = cd_offset - tail_start
            cd_bytes = tail[rel : rel + cd_size]
        else:
            cd_slice = self._read_verified_range(
                url,
                cd_offset,
                cd_offset + cd_size - 1,
                expected_size,
                etag,
                last_modified,
            )
            cd_bytes = cd_slice.content

        entries = _parse_central_directory(cd_bytes, total_entries, cd_offset)
        return RemoteZipIndex(
            bundle_id=bundle_id,
            total_size=expected_size,
            etag=etag,
            last_modified=last_modified,
            entries=entries,
            cd_offset=cd_offset,
        )

    def read_entry(
        self,
        bundle_id: str,
        url: str,
        expected_size: int,
        member_path: str,
        *,
        max_compressed_bytes: Optional[int] = None,
        max_uncompressed_bytes: Optional[int] = None,
    ) -> bytes:
        """Fetch, decompress, and CRC32-verify one member from a remote ZIP."""
        index = self.get_index(bundle_id, url, expected_size)
        entry = index.entries.get(member_path)
        if entry is None:
            raise RemoteZipEntryNotFound(
                f"ZIP entry {member_path!r} not found in bundle {bundle_id}"
            )
        comp_cap = (
            self._max_comp
            if max_compressed_bytes is None
            else min(self._max_comp, max_compressed_bytes)
        )
        uncomp_cap = (
            self._max_uncomp
            if max_uncompressed_bytes is None
            else min(self._max_uncomp, max_uncompressed_bytes)
        )
        if entry.compressed_size > comp_cap:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} compressed size {entry.compressed_size} "
                f"exceeds limit {comp_cap}"
            )
        if entry.uncompressed_size > uncomp_cap:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} uncompressed size "
                f"{entry.uncompressed_size} exceeds limit {uncomp_cap}"
            )

        name_bytes = entry.name.encode("utf-8")
        initial_len = (
            _LOCAL_HEADER_SIZE
            + len(name_bytes)
            + self._local_slack
            + entry.compressed_size
        )
        fetch_start = entry.local_header_offset
        upper_bound = index.cd_offset if index.cd_offset > 0 else index.total_size
        fetch_end = min(upper_bound - 1, fetch_start + initial_len - 1)
        if fetch_end - fetch_start + 1 < _LOCAL_HEADER_SIZE:
            raise RemoteZipError(f"ZIP entry {entry.name!r} local header is truncated")
        first = self._read_verified_range(
            url,
            fetch_start,
            fetch_end,
            index.total_size,
            index.etag,
            index.last_modified,
        )
        buf = first.content
        if len(buf) < _LOCAL_HEADER_SIZE or buf[:4] != _SIG_LOCAL_FILE:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} has invalid local file header signature"
            )
        local_flags, local_compression = struct.unpack_from("<HH", buf, 6)
        if local_flags & 0x0001:
            raise RemoteZipError("encrypted ZIP entries are not supported")
        if local_compression != entry.compression:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} local compression method "
                f"{local_compression} does not match central directory "
                f"({entry.compression})"
            )
        if (local_flags & ~0x0006) != (entry.flags & ~0x0006):
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} local flags {local_flags:#06x} "
                f"do not match central directory ({entry.flags:#06x})"
            )
        local_fname_len, local_extra_len = struct.unpack_from("<HH", buf, 26)
        if (
            local_fname_len != len(name_bytes)
            or len(buf) < _LOCAL_HEADER_SIZE + local_fname_len
            or buf[_LOCAL_HEADER_SIZE : _LOCAL_HEADER_SIZE + local_fname_len]
            != name_bytes
        ):
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} local filename does not match "
                "central directory"
            )
        data_rel = _LOCAL_HEADER_SIZE + local_fname_len + local_extra_len
        data_abs_start = fetch_start + data_rel
        data_abs_end = data_abs_start + entry.compressed_size
        if data_abs_end > upper_bound:
            raise RemoteZipError(
                f"ZIP entry {entry.name!r} data extends past central directory"
            )

        if data_rel + entry.compressed_size <= len(buf):
            compressed = buf[data_rel : data_rel + entry.compressed_size]
        elif entry.compressed_size == 0:
            compressed = b""
        else:
            second = self._read_verified_range(
                url,
                data_abs_start,
                data_abs_end - 1,
                index.total_size,
                index.etag,
                index.last_modified,
            )
            compressed = second.content

        return _decompress_entry(entry, compressed, uncomp_cap)
