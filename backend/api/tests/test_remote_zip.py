"""Tests for bounded HTTP Range fetching and RemoteZipReader."""

from __future__ import annotations

import gzip
import io
import stat
import struct
import threading
import zipfile
from typing import Dict, List, Optional, Tuple

import httpx
import pytest

from app.services.asset_galaxy import (
    AnonymousAccessError,
    AnonymousClient,
    RangeSlice,
)
from app.services.compression import DecompressionError, gunzip_bounded
from app.services.remote_zip import (
    RemoteZipEntryNotFound,
    RemoteZipError,
    RemoteZipReader,
)


def _build_zip(
    files: Dict[str, bytes],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    comment: bytes = b"",
    force_zip64: bool = False,
    include_entry_extra: bool = False,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = compression
            zf.writestr(info, data, compress_type=compression)
        if comment:
            zf.comment = comment
    raw = buf.getvalue()
    if force_zip64:
        return _convert_to_zip64(raw, include_entry_extra=include_entry_extra)
    return raw


def _convert_to_zip64(raw: bytes, *, include_entry_extra: bool = False) -> bytes:
    """Rewrite a standard ZIP's EOCD (and optionally CD entries) to include valid
    ZIP64 records and 0x0001 extra fields without allocating >4 GiB."""
    eocd_pos = raw.rfind(b"PK\x05\x06")
    assert eocd_pos >= 0
    (
        disk_no,
        cd_disk,
        disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        comment_len,
    ) = struct.unpack_from("<HHHHIIH", raw, eocd_pos + 4)
    comment = raw[eocd_pos + 22 : eocd_pos + 22 + comment_len]
    prefix = raw[:eocd_pos]

    if include_entry_extra:
        cd_bytes = prefix[cd_offset : cd_offset + cd_size]
        rebuilt_cd = bytearray()
        pos = 0
        while pos < len(cd_bytes):
            assert cd_bytes[pos : pos + 4] == b"PK\x01\x02"
            fields = list(struct.unpack_from("<HHHHHHIIIHHHHHII", cd_bytes, pos + 4))
            comp_size = fields[7]
            uncomp_size = fields[8]
            fname_len = fields[9]
            extra_len = fields[10]
            comment_len_entry = fields[11]
            local_off = fields[15]
            var_start = pos + 46
            fname = cd_bytes[var_start : var_start + fname_len]
            extra = cd_bytes[var_start + fname_len : var_start + fname_len + extra_len]
            entry_comment = cd_bytes[
                var_start + fname_len + extra_len : var_start
                + fname_len
                + extra_len
                + comment_len_entry
            ]
            z64_payload = struct.pack("<QQQ", uncomp_size, comp_size, local_off)
            z64_field = struct.pack("<HH", 0x0001, len(z64_payload)) + z64_payload
            new_extra = extra + z64_field
            fields[7] = 0xFFFFFFFF
            fields[8] = 0xFFFFFFFF
            fields[10] = len(new_extra)
            fields[15] = 0xFFFFFFFF
            rebuilt_cd.extend(b"PK\x01\x02")
            rebuilt_cd.extend(struct.pack("<HHHHHHIIIHHHHHII", *fields))
            rebuilt_cd.extend(fname + new_extra + entry_comment)
            pos = var_start + fname_len + extra_len + comment_len_entry
        prefix = prefix[:cd_offset] + bytes(rebuilt_cd)
        cd_size = len(rebuilt_cd)

    z64_eocd_offset = len(prefix)
    z64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,  # remaining size of ZIP64 EOCD record
        45,
        45,
        disk_no,
        cd_disk,
        disk_entries,
        total_entries,
        cd_size,
        cd_offset,
    )
    z64_locator = struct.pack(
        "<4sIQI",
        b"PK\x06\x07",
        0,
        z64_eocd_offset,
        1,
    )
    eocd = (
        struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06",
            0xFFFF,
            0xFFFF,
            0xFFFF,
            0xFFFF,
            0xFFFFFFFF,
            0xFFFFFFFF,
            len(comment),
        )
        + comment
    )
    return prefix + z64_eocd + z64_locator + eocd


class MemoryRangeTransport:
    """In-memory RangeTransport recording every requested byte slice."""

    def __init__(
        self,
        blobs: Dict[str, bytes],
        *,
        etag: Optional[str] = '"v1"',
        last_modified: Optional[str] = None,
    ):
        self.blobs = dict(blobs)
        self.etag = etag
        self.last_modified = last_modified
        self.calls: List[Tuple[str, int, int]] = []
        self.fail_next: Optional[str] = None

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
        del if_match, if_unmodified_since
        self.calls.append((url, start, end))
        if self.fail_next is not None:
            msg = self.fail_next
            self.fail_next = None
            raise RemoteZipError(msg)
        data = self.blobs[url]
        total = len(data)
        if start < 0 or end < start or start >= total:
            raise RemoteZipError(f"out of bounds range {start}-{end} for total {total}")
        if expected_total is not None and total != expected_total:
            raise RemoteZipError(f"total mismatch {total} != {expected_total}")
        clamped_end = min(end, total - 1)
        return RangeSlice(
            content=data[start : clamped_end + 1],
            total_size=total,
            etag=self.etag,
            last_modified=self.last_modified,
        )


class _ByteStream(httpx.SyncByteStream):
    def __init__(self, *chunks: bytes):
        self._chunks = chunks

    def __iter__(self):
        yield from self._chunks


def _range_mock_transport(
    payload: bytes,
    *,
    ignore_range: bool = False,
    content_range_override: Optional[str] = None,
    etag: str = '"abc"',
    omit_content_length: bool = False,
    body_override: Optional[bytes] = None,
    chunk_size: Optional[int] = None,
) -> httpx.MockTransport:
    def _stream(data: bytes) -> _ByteStream:
        if chunk_size is None:
            return _ByteStream(data)
        return _ByteStream(
            *(data[i : i + chunk_size] for i in range(0, len(data), chunk_size))
        )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") and not ignore_range:
            spec = request.headers["range"].removeprefix("bytes=")
            start_s, end_s = spec.split("-")
            start = int(start_s)
            end = min(int(end_s), len(payload) - 1)
            body = (
                body_override if body_override is not None else payload[start : end + 1]
            )
            cr = (
                content_range_override
                if content_range_override is not None
                else f"bytes {start}-{end}/{len(payload)}"
            )
            headers = {"Content-Range": cr, "ETag": etag}
            if not omit_content_length:
                headers["Content-Length"] = str(len(body))
            return httpx.Response(206, stream=_stream(body), headers=headers)
        body = body_override if body_override is not None else payload
        headers = {"ETag": etag}
        if not omit_content_length:
            headers["Content-Length"] = str(len(body))
        return httpx.Response(200, stream=_stream(body), headers=headers)

    return httpx.MockTransport(handler)


class TestAnonymousClientRangeAndRead:
    def test_read_range_valid_206(self) -> None:
        data = b"0123456789abcdef"
        with AnonymousClient(transport=_range_mock_transport(data)) as client:
            sl = client.read_range("https://example.org/a.zip", 4, 9, expected_total=16)
        assert sl.content == b"456789"
        assert sl.total_size == 16
        assert sl.etag == '"abc"'

    def test_read_range_refuses_200_full_body(self) -> None:
        data = b"x" * 1024
        transport = _range_mock_transport(data, ignore_range=True)
        with AnonymousClient(transport=transport) as client:
            with pytest.raises(AnonymousAccessError, match="expected 206"):
                client.read_range(
                    "https://example.org/a.zip", 0, 10, expected_total=1024
                )

    def test_read_range_refuses_mismatched_content_range(self) -> None:
        data = b"0123456789"
        transport = _range_mock_transport(data, content_range_override="bytes 1-5/10")
        with AnonymousClient(transport=transport) as client:
            with pytest.raises(AnonymousAccessError, match="unexpected range"):
                client.read_range("https://example.org/a.zip", 0, 4, expected_total=10)

    def test_read_range_refuses_wrong_expected_total(self) -> None:
        data = b"0123456789"
        with AnonymousClient(transport=_range_mock_transport(data)) as client:
            with pytest.raises(AnonymousAccessError, match="expected 99"):
                client.read_range("https://example.org/a.zip", 0, 4, expected_total=99)

    def test_read_range_refuses_inverted_content_range_when_start_past_eof(
        self,
    ) -> None:
        data = b"0123456789"
        transport = _range_mock_transport(
            data, content_range_override="bytes 10-9/10", body_override=b""
        )
        with AnonymousClient(transport=transport) as client:
            with pytest.raises(AnonymousAccessError, match="unexpected range"):
                client.read_range("https://example.org/a.zip", 10, 20)

    @pytest.mark.parametrize("bad_cr", ["", "items 0-4/10", "bytes 0-4/*", "bytes bad"])
    def test_read_range_refuses_malformed_content_range(self, bad_cr: str) -> None:
        transport = _range_mock_transport(b"0123456789", content_range_override=bad_cr)
        with AnonymousClient(transport=transport) as client:
            with pytest.raises(AnonymousAccessError, match="invalid Content-Range"):
                client.read_range("https://example.org/a.zip", 0, 4, expected_total=10)

    def test_read_range_refuses_oversized_and_truncated_bodies(self) -> None:
        over = _range_mock_transport(
            b"0123456789",
            content_range_override="bytes 0-4/10",
            body_override=b"012345",
        )
        with AnonymousClient(transport=over) as client:
            with pytest.raises(AnonymousAccessError, match="exceeded Content-Range"):
                client.read_range("https://example.org/a.zip", 0, 4, expected_total=10)

        short = _range_mock_transport(
            b"0123456789", content_range_override="bytes 0-4/10", body_override=b"012"
        )
        with AnonymousClient(transport=short) as client:
            with pytest.raises(AnonymousAccessError, match="returned 3 bytes"):
                client.read_range("https://example.org/a.zip", 0, 4, expected_total=10)

    @pytest.mark.parametrize("start,end", [(-1, 5), (5, 4)])
    def test_read_range_rejects_invalid_bounds(self, start: int, end: int) -> None:
        with AnonymousClient(transport=_range_mock_transport(b"0123456789")) as client:
            with pytest.raises(ValueError, match="invalid byte range"):
                client.read_range("https://example.org/a.zip", start, end)

    def test_read_enforces_max_bytes_with_and_without_content_length(self) -> None:
        data = b"a" * 100
        with AnonymousClient(transport=_range_mock_transport(data)) as client:
            assert client.read("https://example.org/f.tsv", max_bytes=100) == data
            with pytest.raises(AnonymousAccessError, match="longer than 50"):
                client.read("https://example.org/f.tsv", max_bytes=50)

        streamed = _range_mock_transport(data, omit_content_length=True, chunk_size=16)
        with AnonymousClient(transport=streamed) as client:
            assert client.read("https://example.org/f.tsv", max_bytes=100) == data
            with pytest.raises(AnonymousAccessError, match="longer than 50"):
                client.read("https://example.org/f.tsv", max_bytes=50)

    def test_read_allows_final_byte_arriving_on_deadline(self) -> None:
        ticks = iter([0.0, 11.0])
        with AnonymousClient(
            transport=_range_mock_transport(b"0123456789"),
            timeout=10.0,
            clock=lambda: next(ticks),
        ) as client:
            assert (
                client.read("https://example.org/f.tsv", max_bytes=10) == b"0123456789"
            )

    def test_read_and_read_range_refuse_credentialed_redirects(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"Location": "https://user:secret@example.org/target"}
            )

        with AnonymousClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(AnonymousAccessError, match="user name or password"):
                client.read("https://example.org/f.tsv", max_bytes=64)
            with pytest.raises(AnonymousAccessError, match="user name or password"):
                client.read_range("https://example.org/a.zip", 0, 4)


class TestRemoteZipReader:
    def test_reads_deflated_and_stored_entries_with_single_tail_fetch(self) -> None:
        url = "https://galaxy.example/archive.zip"
        payload_a = b'{"orthogroupId": "OG0001", "sites": []}'
        payload_b = b">PvP01\nATGAAA\n>SalI\nATGAAA\n"
        archive = _build_zip(
            {
                "panel_v1/manifest.json": b'{"bundleId": "p-vivax"}',
                "panel_v1/genes/OG0001.json.gz": gzip.compress(payload_a),
                "panel_v1/msa/OG0001.fa": payload_b,
            }
        )
        transport = MemoryRangeTransport({url: archive})
        reader = RemoteZipReader(transport=transport)

        idx = reader.get_index("b-1", url, len(archive))
        assert set(idx.entries) == {
            "panel_v1/manifest.json",
            "panel_v1/genes/OG0001.json.gz",
            "panel_v1/msa/OG0001.fa",
        }
        # Small ZIP: CD sat inside the tail read -> 1 Range call for index.
        assert len(transport.calls) == 1

        gz = reader.read_entry(
            "b-1", url, len(archive), "panel_v1/genes/OG0001.json.gz"
        )
        assert gunzip_bounded(gz, 1024) == payload_a
        # Index cached -> only 1 additional Range call for the member.
        assert len(transport.calls) == 2

        msa = reader.read_entry("b-1", url, len(archive), "panel_v1/msa/OG0001.fa")
        assert msa == payload_b
        assert len(transport.calls) == 3

        # Stored (uncompressed) archive also works.
        stored_url = "https://galaxy.example/stored.zip"
        stored = _build_zip({"msa/OG1.fa": payload_b}, compression=zipfile.ZIP_STORED)
        transport.blobs[stored_url] = stored
        assert (
            reader.read_entry("b-stored", stored_url, len(stored), "msa/OG1.fa")
            == payload_b
        )

    def test_handles_eocd_comment_containing_fake_signature(self) -> None:
        url = "https://galaxy.example/commented.zip"
        comment = b"comment with fake " + b"PK\x05\x06" + b" bytes inside"
        archive = _build_zip({"genes/OG1.json": b"{}"}, comment=comment)
        transport = MemoryRangeTransport({url: archive})
        reader = RemoteZipReader(transport=transport)
        assert (
            reader.read_entry("b-comment", url, len(archive), "genes/OG1.json") == b"{}"
        )

    def test_handles_zip64_eocd_cd_extra_and_out_of_tail_fetches(self) -> None:
        url = "https://galaxy.example/zip64.zip"
        archive = _build_zip(
            {"manifest.json": b'{"ok": true}', "genes/OG1.json": b'{"sites": []}'},
            force_zip64=True,
            include_entry_extra=True,
        )
        transport = MemoryRangeTransport({url: archive})
        # tail_read_bytes=22 forces separate fetches for ZIP64 locator, EOCD, and CD.
        reader = RemoteZipReader(transport=transport, tail_read_bytes=22)
        assert (
            reader.read_entry("b-z64", url, len(archive), "genes/OG1.json")
            == b'{"sites": []}'
        )
        assert len(transport.calls) >= 4

    def test_rejects_missing_or_truncated_zip64_extra_field(self) -> None:
        url = "https://galaxy.example/zip64-bad.zip"
        base = bytearray(
            _build_zip(
                {"genes/OG1.json": b"{}"},
                force_zip64=True,
                include_entry_extra=True,
            )
        )
        # Truncate the 0x0001 extra field data length in the CD entry.
        cd_pos = base.rfind(b"PK\x01\x02")
        extra_marker = base.index(b"\x01\x00\x18\x00", cd_pos)
        struct.pack_into("<H", base, extra_marker + 2, 4)
        # Adjust extra_len so CD size still lines up? Easier: keep size and test
        # sentinel without 0x0001 extra field by zeroing header id to 0x9999.
        missing_id = bytearray(base)
        struct.pack_into("<H", missing_id, extra_marker, 0x9999)
        struct.pack_into("<H", missing_id, extra_marker + 2, 24)
        transport = MemoryRangeTransport({url: bytes(missing_id)})
        reader = RemoteZipReader(transport=transport)
        with pytest.raises(RemoteZipError, match="without 0x0001 extra field"):
            reader.get_index("b-no-z64-extra", url, len(missing_id))

        # Truncated 0x0001 payload (sentinel with 4-byte 0x0001 extra).
        short_payload = bytearray(
            _build_zip(
                {"genes/OG1.json": b"{}"},
                force_zip64=True,
                include_entry_extra=False,
            )
        )
        cd2 = short_payload.rfind(b"PK\x01\x02")
        # Inject a 4-byte 0x0001 extra block and shift EOCD/locator.
        z64_pos = short_payload.rfind(b"PK\x06\x06")
        cd_bytes = short_payload[cd2:z64_pos]
        fields = list(struct.unpack_from("<HHHHHHIIIHHHHHII", cd_bytes, 4))
        fields[8] = 0xFFFFFFFF  # uncomp_size sentinel
        fields[10] += 8
        entry_end = len(cd_bytes)
        new_cd = (
            b"PK\x01\x02"
            + struct.pack("<HHHHHHIIIHHHHHII", *fields)
            + cd_bytes[46:entry_end]
            + struct.pack("<HHI", 0x0001, 4, 0)
        )
        rebuilt = _convert_to_zip64(
            bytes(short_payload[:cd2])
            + new_cd
            + struct.pack(
                "<4sHHHHIIH",
                b"PK\x05\x06",
                0,
                0,
                1,
                1,
                len(new_cd),
                cd2,
                0,
            )
        )
        transport.blobs[url] = rebuilt
        with pytest.raises(RemoteZipError, match="truncated ZIP64 uncompressed size"):
            reader.get_index("b-short-z64", url, len(rebuilt))

    def test_large_local_extra_field_falls_back_to_second_range_read(self) -> None:
        url = "https://galaxy.example/extra.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            info = zipfile.ZipInfo("genes/OG1.json")
            info.extra = b"\xde\xad" + struct.pack("<H", 100) + (b"Z" * 100)
            zf.writestr(info, b'{"ok": 1}')
        archive = buf.getvalue()
        transport = MemoryRangeTransport({url: archive})
        # Slack=0 forces the initial fetch to stop short of the compressed payload.
        reader = RemoteZipReader(transport=transport, local_header_slack=0)
        assert (
            reader.read_entry("b-extra", url, len(archive), "genes/OG1.json")
            == b'{"ok": 1}'
        )
        assert len(transport.calls) == 3  # 1 tail/CD + 1 local header + 1 data

    def test_rejects_crc32_mismatch(self) -> None:
        url = "https://galaxy.example/corrupt.zip"
        archive = bytearray(
            _build_zip(
                {"genes/OG1.json": b"hello world"}, compression=zipfile.ZIP_STORED
            )
        )
        # Corrupt the payload byte inside the local data section.
        idx = archive.index(b"hello world")
        archive[idx] = ord("X")
        transport = MemoryRangeTransport({url: bytes(archive)})
        reader = RemoteZipReader(transport=transport)
        with pytest.raises(RemoteZipError, match="CRC32 mismatch"):
            reader.read_entry("b-badcrc", url, len(archive), "genes/OG1.json")

    def test_rejects_decompression_bomb_and_gzip_bomb(self) -> None:
        url = "https://galaxy.example/bomb.zip"
        huge = b"A" * (2 * 1024 * 1024)  # 2 MiB compresses to ~2 KiB
        archive = _build_zip({"genes/bomb.json": huge})
        transport = MemoryRangeTransport({url: archive})
        reader = RemoteZipReader(
            transport=transport,
            max_entry_uncompressed_bytes=64 * 1024,
        )
        with pytest.raises(RemoteZipError, match="exceeds limit"):
            reader.read_entry("b-bomb", url, len(archive), "genes/bomb.json")

        # Even if a malicious ZIP lies about uncompressed_size in its CD, the
        # incremental zlib cap stops expansion before memory blows up.
        tampered = bytearray(archive)
        cd_pos = tampered.rfind(b"PK\x01\x02")
        struct.pack_into("<I", tampered, cd_pos + 24, 1024)
        transport.blobs[url] = bytes(tampered)
        with pytest.raises(RemoteZipError, match="expands past"):
            reader.read_entry("b-bomb2", url, len(tampered), "genes/bomb.json")

        # Gzip bomb inside gunzip_bounded
        gz_huge = gzip.compress(huge)
        with pytest.raises(DecompressionError, match="expands beyond"):
            gunzip_bounded(gz_huge, max_bytes=32 * 1024)

    def test_rejects_path_traversal_duplicates_and_symlinks(self) -> None:
        url = "https://galaxy.example/unsafe.zip"
        transport = MemoryRangeTransport({})
        reader = RemoteZipReader(transport=transport)

        for bad_name in ("../etc/passwd", "/abs/file", "a\\b.json", "genes/../x"):
            archive = _build_zip({bad_name: b"x"})
            transport.blobs[url] = archive
            with pytest.raises(RemoteZipError):
                reader.get_index(f"bad-{bad_name}", url, len(archive))

        # Duplicate names
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("genes/OG1.json", b"1")
            zf.writestr("genes/OG1.json", b"2")
        dup_archive = buf.getvalue()
        transport.blobs[url] = dup_archive
        with pytest.raises(RemoteZipError, match="duplicate"):
            reader.get_index("b-dup", url, len(dup_archive))

        # Unix symlink entry
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("genes/link.json")
            info.create_system = 3  # Unix
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, b"/etc/passwd")
        sym_archive = buf.getvalue()
        transport.blobs[url] = sym_archive
        with pytest.raises(RemoteZipError, match="symlink"):
            reader.get_index("b-sym", url, len(sym_archive))

    def test_rejects_etag_change_between_index_and_member_read(self) -> None:
        url = "https://galaxy.example/mutated.zip"
        archive = _build_zip({"genes/OG1.json": b"{}"})
        transport = MemoryRangeTransport({url: archive}, etag='"etag-1"')
        reader = RemoteZipReader(transport=transport)
        reader.get_index("b-etag", url, len(archive))
        transport.etag = '"etag-2"'
        with pytest.raises(RemoteZipError, match="ETag changed"):
            reader.read_entry("b-etag", url, len(archive), "genes/OG1.json")

    def test_rejects_missing_weak_and_disappearing_validators(self) -> None:
        url = "https://galaxy.example/val.zip"
        archive = _build_zip({"genes/OG1.json": b"{}"})

        # Missing both ETag and Last-Modified -> refused on multi-range read.
        no_val = MemoryRangeTransport({url: archive}, etag=None, last_modified=None)
        reader = RemoteZipReader(transport=no_val)
        with pytest.raises(RemoteZipError, match="missing identity validator"):
            reader.read_entry("b-noval", url, len(archive), "genes/OG1.json")

        # Weak ETag -> refused.
        weak = MemoryRangeTransport({url: archive}, etag='W/"weak-1"')
        reader_weak = RemoteZipReader(transport=weak)
        with pytest.raises(RemoteZipError, match="weak ETag"):
            reader_weak.read_entry("b-weak", url, len(archive), "genes/OG1.json")

        # ETag dropped and Last-Modified mutated after index read -> refused.
        drop_tr = MemoryRangeTransport(
            {url: archive},
            etag='"etag-1"',
            last_modified="Mon, 01 Jan 2026 00:00:00 GMT",
        )
        reader_drop = RemoteZipReader(transport=drop_tr)
        reader_drop.get_index("b-drop", url, len(archive))
        drop_tr.etag = None
        drop_tr.last_modified = "Tue, 02 Jan 2026 00:00:00 GMT"
        with pytest.raises(RemoteZipError, match="ETag missing"):
            reader_drop.read_entry("b-drop", url, len(archive), "genes/OG1.json")

        # Last-Modified-only archive rejects Last-Modified change or disappearance.
        lm_tr = MemoryRangeTransport(
            {url: archive},
            etag=None,
            last_modified="Mon, 01 Jan 2026 00:00:00 GMT",
        )
        reader_lm = RemoteZipReader(transport=lm_tr)
        reader_lm.get_index("b-lm", url, len(archive))
        lm_tr.last_modified = "Tue, 02 Jan 2026 00:00:00 GMT"
        with pytest.raises(RemoteZipError, match="Last-Modified changed"):
            reader_lm.read_entry("b-lm", url, len(archive), "genes/OG1.json")

    def test_pins_strong_etag_with_if_match_on_followup_range_reads(self) -> None:
        from app.services.remote_zip import GalaxyRangeTransport

        url = "https://galaxy.example/replaced.zip"
        archive_a = _build_zip({"genes/OG1.json": b'{"v":1}'})
        archive_b = _build_zip({"genes/OG1.json": b'{"v":2}'})
        assert len(archive_a) == len(archive_b)
        state = {"payload": archive_a, "etag": '"v1"', "if_match_headers": []}

        def handler(request: httpx.Request) -> httpx.Response:
            if_match = request.headers.get("if-match")
            if if_match is not None:
                state["if_match_headers"].append(if_match)
                if if_match != state["etag"]:
                    return httpx.Response(412)
            spec = request.headers["range"].removeprefix("bytes=")
            start_s, end_s = spec.split("-")
            start = int(start_s)
            payload = state["payload"]
            end = min(int(end_s), len(payload) - 1)
            body = payload[start : end + 1]
            return httpx.Response(
                206,
                stream=_ByteStream(body),
                headers={
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                    "Content-Length": str(len(body)),
                    "ETag": state["etag"],
                },
            )

        transport = GalaxyRangeTransport(transport=httpx.MockTransport(handler))
        reader = RemoteZipReader(transport=transport)
        reader.get_index("b-pin", url, len(archive_a))
        # Swap underlying same-size archive + ETag before member fetch.
        state["payload"] = archive_b
        state["etag"] = '"v2"'
        with pytest.raises(RemoteZipError, match="412"):
            reader.read_entry("b-pin", url, len(archive_a), "genes/OG1.json")
        assert state["if_match_headers"] == ['"v1"']

    def test_rejects_inconsistent_local_header_and_data_past_cd(self) -> None:
        url = "https://galaxy.example/inconsistent.zip"
        base = _build_zip({"genes/OG1.json": b"hello"}, compression=zipfile.ZIP_STORED)
        transport = MemoryRangeTransport({})
        reader = RemoteZipReader(transport=transport)

        # Mismatched local filename (same length)
        bad_name = base.replace(b"genes/OG1.json", b"other/BAD.json", 1)
        transport.blobs[url] = bad_name
        with pytest.raises(RemoteZipError, match="local filename"):
            reader.read_entry("b-badname", url, len(bad_name), "genes/OG1.json")

        # Mismatched local compression method
        bad_method = bytearray(base)
        lh_pos = bad_method.index(b"PK\x03\x04")
        struct.pack_into("<H", bad_method, lh_pos + 8, zipfile.ZIP_DEFLATED)
        transport.blobs[url] = bytes(bad_method)
        with pytest.raises(RemoteZipError, match="local compression method"):
            reader.read_entry("b-badmethod", url, len(bad_method), "genes/OG1.json")

        # Mismatched local flags (e.g. data descriptor bit set locally only)
        bad_flags = bytearray(base)
        orig_flags = struct.unpack_from("<H", bad_flags, lh_pos + 6)[0]
        struct.pack_into("<H", bad_flags, lh_pos + 6, orig_flags | 0x0008)
        transport.blobs[url] = bytes(bad_flags)
        with pytest.raises(RemoteZipError, match="local flags"):
            reader.read_entry("b-badflags", url, len(bad_flags), "genes/OG1.json")

        # Local extra length pushes data past Central Directory offset
        # (even while still <= total_size)
        past_cd = bytearray(base)
        cd_pos = past_cd.rfind(b"PK\x01\x02")
        struct.pack_into("<H", past_cd, lh_pos + 28, cd_pos)
        transport.blobs[url] = bytes(past_cd)
        with pytest.raises(RemoteZipError, match="central directory"):
            reader.read_entry("b-pastcd", url, len(past_cd), "genes/OG1.json")

    def test_missing_entry_raises_not_found(self) -> None:
        url = "https://galaxy.example/ok.zip"
        archive = _build_zip({"genes/OG1.json": b"{}"})
        transport = MemoryRangeTransport({url: archive})
        reader = RemoteZipReader(transport=transport)
        with pytest.raises(RemoteZipEntryNotFound):
            reader.read_entry("b-ok", url, len(archive), "genes/NOPE.json")

    def test_failure_ttl_and_single_flight_deduplication(self) -> None:
        now = [100.0]
        url = "https://galaxy.example/flaky.zip"
        archive = _build_zip({"genes/OG1.json": b"{}"})
        transport = MemoryRangeTransport({url: archive})
        reader = RemoteZipReader(
            transport=transport, failure_ttl=30.0, clock=lambda: now[0]
        )

        transport.fail_next = "temporary outage"
        with pytest.raises(RemoteZipError, match="temporary outage"):
            reader.get_index("b-flaky", url, len(archive))
        calls_after_fail = len(transport.calls)

        # Within failure TTL: cached error, no new transport call.
        with pytest.raises(RemoteZipError, match="temporary outage"):
            reader.get_index("b-flaky", url, len(archive))
        assert len(transport.calls) == calls_after_fail

        # After TTL expires: retries and succeeds.
        now[0] += 31.0
        idx = reader.get_index("b-flaky", url, len(archive))
        assert "genes/OG1.json" in idx.entries

        # Concurrent single-flight load for a fresh bundle id.
        gate = threading.Barrier(4)
        results: List[int] = []
        calls_before = len(transport.calls)

        def worker() -> None:
            gate.wait()
            loaded = reader.get_index("b-concurrent", url, len(archive))
            results.append(len(loaded.entries))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results == [1, 1, 1, 1]
        assert len(transport.calls) == calls_before + 1

    def test_gunzip_bounded_supports_multi_member_and_rejects_corrupt(self) -> None:
        multi = gzip.compress(b"part1-") + gzip.compress(b"part2")
        assert gunzip_bounded(multi, max_bytes=64) == b"part1-part2"
        with pytest.raises(DecompressionError):
            gunzip_bounded(b"", max_bytes=64)
        with pytest.raises(DecompressionError):
            gunzip_bounded(gzip.compress(b"ok") + b"garbage", max_bytes=64)

    def test_fetches_cd_separately_when_larger_than_tail_window_and_evicts_lru(
        self,
    ) -> None:
        url1 = "https://galaxy.example/big1.zip"
        url2 = "https://galaxy.example/big2.zip"
        archive1 = _build_zip(
            {f"genes/OG{i:04d}.json": b'{"sites":[]}' for i in range(10)}
        )
        archive2 = _build_zip({"genes/OG0001.json": b'{"sites":[]}'})
        transport = MemoryRangeTransport({url1: archive1, url2: archive2})
        # Tiny tail_read_bytes forces a separate Range read for the Central Directory.
        reader = RemoteZipReader(
            transport=transport, tail_read_bytes=64, max_cached_indexes=1
        )
        idx1 = reader.get_index("b-1", url1, len(archive1))
        assert len(idx1.entries) == 10
        assert len(transport.calls) == 2  # tail + separate CD fetch

        # Loading b-2 evicts b-1 from the size-1 LRU.
        reader.get_index("b-2", url2, len(archive2))
        calls_before = len(transport.calls)
        reader.get_index("b-1", url1, len(archive1))
        assert len(transport.calls) == calls_before + 2

    def test_rejects_encrypted_multidisk_and_entry_cap(self) -> None:
        url = "https://galaxy.example/bad.zip"
        transport = MemoryRangeTransport({})
        reader = RemoteZipReader(transport=transport, max_entries=2)

        # Entry count cap
        too_many = _build_zip({"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"})
        transport.blobs[url] = too_many
        with pytest.raises(RemoteZipError, match="exceeding limit 2"):
            reader.get_index("b-many", url, len(too_many))

        # Encrypted bit set in CD header
        enc = bytearray(_build_zip({"a.txt": b"1"}))
        cd_pos = enc.rfind(b"PK\x01\x02")
        flags = struct.unpack_from("<H", enc, cd_pos + 8)[0]
        struct.pack_into("<H", enc, cd_pos + 8, flags | 0x0001)
        transport.blobs[url] = bytes(enc)
        with pytest.raises(RemoteZipError, match="encrypted"):
            reader.get_index("b-enc", url, len(enc))

        # Multi-disk EOCD
        multi = bytearray(_build_zip({"a.txt": b"1"}))
        eocd_pos = multi.rfind(b"PK\x05\x06")
        struct.pack_into("<H", multi, eocd_pos + 4, 1)
        transport.blobs[url] = bytes(multi)
        with pytest.raises(RemoteZipError, match="multi-disk"):
            reader.get_index("b-disk", url, len(multi))

    def test_enforces_compressed_and_cd_caps_and_bounds(self) -> None:
        url = "https://galaxy.example/caps.zip"
        archive = _build_zip({"a.bin": b"ABCD" * 500})
        transport = MemoryRangeTransport({url: archive})

        # Compressed entry cap
        comp_reader = RemoteZipReader(transport=transport, max_entry_compressed_bytes=4)
        with pytest.raises(RemoteZipError, match="compressed size"):
            comp_reader.read_entry("b-comp", url, len(archive), "a.bin")

        # CD byte size cap
        cd_reader = RemoteZipReader(transport=transport, max_cd_bytes=4)
        with pytest.raises(RemoteZipError, match="central directory is"):
            cd_reader.get_index("b-cdcap", url, len(archive))

        # CD extending past EOCD
        bad_cd_end = bytearray(archive)
        eocd_pos = bad_cd_end.rfind(b"PK\x05\x06")
        struct.pack_into("<I", bad_cd_end, eocd_pos + 12, 99999)
        transport.blobs[url] = bytes(bad_cd_end)
        with pytest.raises(RemoteZipError, match="extends past EOCD"):
            RemoteZipReader(transport=transport).get_index(
                "b-cd-end", url, len(bad_cd_end)
            )

        # Entry extending past CD offset
        bad_entry_end = bytearray(archive)
        cd_pos = bad_entry_end.rfind(b"PK\x01\x02")
        struct.pack_into("<I", bad_entry_end, cd_pos + 20, 99999)
        transport.blobs[url] = bytes(bad_entry_end)
        with pytest.raises(RemoteZipError, match="extends past central directory"):
            RemoteZipReader(transport=transport).get_index(
                "b-ent-end", url, len(bad_entry_end)
            )

        # Invalid local header signature
        bad_lh = bytearray(archive)
        lh_pos = bad_lh.index(b"PK\x03\x04")
        bad_lh[lh_pos : lh_pos + 4] = b"NOPE"
        transport.blobs[url] = bytes(bad_lh)
        with pytest.raises(RemoteZipError, match="invalid local file header signature"):
            RemoteZipReader(transport=transport).read_entry(
                "b-badlh", url, len(bad_lh), "a.bin"
            )

    def test_detects_last_modified_mutation_across_cd_and_second_read(self) -> None:
        url = "https://galaxy.example/lm.zip"
        archive = _build_zip(
            {f"genes/OG{i:04d}.json": b'{"sites":[]}' for i in range(10)}
        )

        # Mutate Last-Modified between tail read and separate CD fetch
        class MutateOnCallTransport(MemoryRangeTransport):
            def __init__(self, *args, mutate_at_call: int, **kwargs):
                super().__init__(*args, **kwargs)
                self._mutate_at = mutate_at_call

            def read_range(self, *args, **kwargs):
                if len(self.calls) + 1 == self._mutate_at:
                    self.last_modified = "Wed, 03 Jan 2026 00:00:00 GMT"
                return super().read_range(*args, **kwargs)

        tr_cd = MutateOnCallTransport(
            {url: archive},
            etag=None,
            last_modified="Mon, 01 Jan 2026 00:00:00 GMT",
            mutate_at_call=2,
        )
        r_cd = RemoteZipReader(transport=tr_cd, tail_read_bytes=64)
        with pytest.raises(RemoteZipError, match="Last-Modified changed"):
            r_cd.get_index("b-lm-cd", url, len(archive))

        # Mutate Last-Modified on second data Range read (extra field fallback)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            info = zipfile.ZipInfo("genes/OG1.json")
            info.extra = b"\xde\xad" + struct.pack("<H", 100) + (b"Z" * 100)
            zf.writestr(info, b'{"ok": 1}')
        extra_zip = buf.getvalue()
        tr_2nd = MutateOnCallTransport(
            {url: extra_zip},
            etag=None,
            last_modified="Mon, 01 Jan 2026 00:00:00 GMT",
            mutate_at_call=3,
        )
        r_2nd = RemoteZipReader(transport=tr_2nd, local_header_slack=0)
        with pytest.raises(RemoteZipError, match="Last-Modified changed"):
            r_2nd.read_entry("b-lm-2nd", url, len(extra_zip), "genes/OG1.json")

    def test_deflate_trailing_truncated_and_multi_member_gzip_bomb_edges(self) -> None:
        # Trailing compressed bytes after deflate EOF & truncated deflate stream
        import zlib

        url = "https://galaxy.example/deflate-edges.zip"
        # Swap method to deflate and craft a stream with trailing bytes
        comp_ok = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_ok = comp_ok.compress(b"hello world") + comp_ok.flush()
        with_trailing = raw_ok + b"JUNK"
        # Build clean entry matching trailing compressed size via ZIP_STORED rewrite
        trail_zip = bytearray(
            _build_zip({"a.txt": with_trailing}, compression=zipfile.ZIP_STORED)
        )
        lh = trail_zip.index(b"PK\x03\x04")
        cd = trail_zip.rfind(b"PK\x01\x02")
        struct.pack_into("<H", trail_zip, lh + 8, zipfile.ZIP_DEFLATED)
        struct.pack_into("<H", trail_zip, cd + 10, zipfile.ZIP_DEFLATED)
        struct.pack_into("<I", trail_zip, cd + 24, 11)
        transport = MemoryRangeTransport({url: bytes(trail_zip)})
        reader = RemoteZipReader(transport=transport)
        with pytest.raises(RemoteZipError, match="trailing compressed data"):
            reader.read_entry("b-trail", url, len(trail_zip), "a.txt")

        # Truncated deflate stream (missing EOF block)
        trunc = raw_ok[:-2]
        trunc_zip = bytearray(
            _build_zip({"a.txt": trunc}, compression=zipfile.ZIP_STORED)
        )
        lh2 = trunc_zip.index(b"PK\x03\x04")
        cd2 = trunc_zip.rfind(b"PK\x01\x02")
        struct.pack_into("<H", trunc_zip, lh2 + 8, zipfile.ZIP_DEFLATED)
        struct.pack_into("<H", trunc_zip, cd2 + 10, zipfile.ZIP_DEFLATED)
        struct.pack_into("<I", trunc_zip, cd2 + 24, 11)
        transport.blobs[url] = bytes(trunc_zip)
        with pytest.raises(RemoteZipError, match="truncated"):
            reader.read_entry("b-trunc", url, len(trunc_zip), "a.txt")

        # Multi-member gzip bomb overflowing on second member
        multi_bomb = gzip.compress(b"a" * 20) + gzip.compress(b"b" * 20)
        with pytest.raises(DecompressionError, match="expands beyond 32"):
            gunzip_bounded(multi_bomb, max_bytes=32)

    def test_galaxy_range_transport_reads_206_and_wraps_errors(self) -> None:
        from app.services.remote_zip import GalaxyRangeTransport

        payload = b"0123456789abcdef"
        seen_headers: List[Dict[str, str]] = []
        mode = ["206"]

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            if mode[0] == "206":
                return httpx.Response(
                    206,
                    stream=_ByteStream(payload[2:6]),
                    headers={
                        "Content-Range": f"bytes 2-5/{len(payload)}",
                        "ETag": '"etag-v1"',
                        "Last-Modified": "Mon, 01 Jan 2026 00:00:00 GMT",
                    },
                )
            if mode[0] == "200":
                return httpx.Response(200, stream=_ByteStream(payload))
            if mode[0] == "500":
                return httpx.Response(500, stream=_ByteStream(b"server error"))
            raise httpx.ReadTimeout("slow")

        gt = GalaxyRangeTransport(timeout=5.0, transport=httpx.MockTransport(handler))
        sliced = gt.read_range(
            "https://usegalaxy.org/api/datasets/1/display",
            2,
            5,
            expected_total=len(payload),
            if_match='"etag-v1"',
            if_unmodified_since="Mon, 01 Jan 2026 00:00:00 GMT",
        )
        assert sliced.content == b"2345"
        assert sliced.total_size == len(payload)
        assert sliced.etag == '"etag-v1"'
        assert sliced.last_modified == "Mon, 01 Jan 2026 00:00:00 GMT"
        assert seen_headers[0]["range"] == "bytes=2-5"
        assert seen_headers[0]["if-match"] == '"etag-v1"'
        assert "if-unmodified-since" not in seen_headers[0]

        gt.read_range(
            "https://usegalaxy.org/api/datasets/1/display",
            2,
            5,
            expected_total=len(payload),
            if_unmodified_since="Mon, 01 Jan 2026 00:00:00 GMT",
        )
        assert seen_headers[1]["if-unmodified-since"] == "Mon, 01 Jan 2026 00:00:00 GMT"

        for bad_mode in ("200", "500", "timeout"):
            mode[0] = bad_mode
            with pytest.raises(RemoteZipError):
                gt.read_range("https://usegalaxy.org/api/datasets/1/display", 0, 3)
