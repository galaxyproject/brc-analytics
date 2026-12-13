"""Bounded incremental gzip and raw-deflate decompression helpers."""

from __future__ import annotations

import zlib

_DECOMPRESS_CHUNK = 64 * 1024


class DecompressionError(RuntimeError):
    """A compressed payload was malformed, truncated, or exceeded size bounds."""


def inflate_bounded_member(
    view: memoryview,
    start_pos: int,
    *,
    wbits: int,
    max_total_bytes: int,
    out: bytearray,
    label: str,
    reject_trailing: bool,
    limit_verb: str = "past",
) -> int:
    """Decompress one zlib member into `out`, enforcing `max_total_bytes`
    incrementally per chunk and returning the next byte offset in `view`."""
    decomp = zlib.decompressobj(wbits)
    pos = start_pos
    try:
        while pos < len(view) and not decomp.eof:
            chunk = view[pos : pos + _DECOMPRESS_CHUNK]
            pos += len(chunk)
            allow = max_total_bytes - len(out) + 1
            piece = decomp.decompress(chunk, allow)
            if len(out) + len(piece) > max_total_bytes:
                raise DecompressionError(
                    f"{label} expands {limit_verb} {max_total_bytes} bytes"
                )
            out.extend(piece)
            if decomp.unconsumed_tail:
                raise DecompressionError(
                    f"{label} expands {limit_verb} {max_total_bytes} bytes"
                )
        if reject_trailing and decomp.eof and (pos < len(view) or decomp.unused_data):
            raise DecompressionError(f"{label} has trailing compressed data")
        tail = decomp.flush()
        if len(out) + len(tail) > max_total_bytes:
            raise DecompressionError(
                f"{label} expands {limit_verb} {max_total_bytes} bytes"
            )
        out.extend(tail)
    except zlib.error as exc:
        raise DecompressionError(f"failed to inflate {label}: {exc}") from exc
    if not decomp.eof:
        raise DecompressionError(f"truncated compressed stream for {label}")
    return pos - len(decomp.unused_data)


def gunzip_bounded(raw: bytes, max_bytes: int) -> bytes:
    """Decompress gzip bytes with a hard ceiling on expanded size.

    Supports multi-member gzip streams and rejects trailing non-gzip garbage.
    """
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    view = memoryview(raw)
    if not view:
        raise DecompressionError("empty gzip payload")
    out = bytearray()
    pos = 0
    while pos < len(view):
        next_pos = inflate_bounded_member(
            view,
            pos,
            wbits=16 + zlib.MAX_WBITS,
            max_total_bytes=max_bytes,
            out=out,
            label="gzip payload",
            reject_trailing=False,
            limit_verb="beyond",
        )
        if next_pos <= pos:
            raise DecompressionError("malformed gzip stream")
        pos = next_pos
    return bytes(out)
