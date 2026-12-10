"""Protobuf wire-format parser for Antigravity trajectory and generation blobs.

Decodes raw LEB128 varints and length-delimited records directly from bytes
without external dependencies (pure stdlib). Hardened against truncated buffers,
infinite varints, and schema drift.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any

# Field numbers of an Antigravity usage record.
USAGE_MODEL = 1       # model enum
USAGE_INPUT = 2       # uncached input tokens
USAGE_OUTPUT = 3      # output tokens (thoughts + response)
USAGE_CACHED = 5      # cached input tokens
USAGE_MARKER = 6      # 24 = steps.metadata layout, 26 = gen_metadata layout
USAGE_THOUGHTS = 9    # thinking tokens
USAGE_RESPONSE = 10   # response tokens (output = thoughts + response)

_DEFAULT_MARKERS: frozenset[int] = frozenset((24, 26))
# Canonical protobuf wire encoding for field 6 (tag (6 << 3) | 0 = 0x30) + varint marker.
_DEFAULT_MARKER_NEEDLES: tuple[bytes, ...] = (b"\x30\x18", b"\x30\x1a")


def _encode_varint(val: int) -> bytes:
    """Encode a non-negative integer as an unsigned LEB128 varint."""
    if val < 0:
        return b""
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_read_varint_bounded(buf: bytes | bytearray, i: int, end: int) -> tuple[int, int]:
    """Read an unsigned LEB128 varint from buf[i:end].

    Raises IndexError on truncated buffer, ValueError on varint exceeding 64 bits.
    """
    if i >= end:
        raise IndexError("Unexpected EOF while reading varint")
    byte = buf[i]
    i += 1
    if byte < 0x80:
        return byte, i
    result = byte & 0x7F
    shift = 7
    while True:
        if i >= end:
            raise IndexError("Unexpected EOF while reading varint")
        byte = buf[i]
        i += 1
        # The tenth byte holds bit 63 alone: anything more (a higher bit or a continuation)
        # is not a uint64.
        if shift == 63 and byte > 1:
            raise ValueError("Malformed varint: exceeds 64 bits")
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, i
        shift += 7


def _pb_read_varint(buf: bytes, i: int) -> tuple[int, int]:
    """Read an unsigned LEB128 varint from buf[i:].

    Raises IndexError on truncated buffer, ValueError on varint exceeding 64 bits.
    """
    return _pb_read_varint_bounded(buf, i, len(buf))


def _pb_iter_fields(
    buf: bytes | bytearray, start: int, end: int
) -> Iterator[tuple[int, int, int, int]]:
    """Yield ``(field_number, wire_type, a, b)`` for top-level fields in ``buf[start:end]``.

    - Wire type 0 (varint): yields ``(fn, 0, val, 0)``.
    - Wire type 2 (length-delimited): validates ``ln >= 0`` and ``sub_end <= end``,
      then yields ``(fn, 2, sub_start, sub_end)``.
    - Wire type 5 (32-bit fixed) and wire type 1 (64-bit fixed): skipped after bounds checks.
    - Fails soft (stops iteration) on unknown wire types, out-of-bounds lengths,
      ``IndexError``, or ``ValueError``.
    """
    i = start
    while i < end:
        try:
            tag, i = _pb_read_varint_bounded(buf, i, end)
        except (IndexError, ValueError):
            break
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            try:
                val, i = _pb_read_varint_bounded(buf, i, end)
            except (IndexError, ValueError):
                break
            yield fn, 0, val, 0
        elif wt == 2:
            try:
                ln, i = _pb_read_varint_bounded(buf, i, end)
            except (IndexError, ValueError):
                break
            sub_start = i
            sub_end = i + ln
            if ln < 0 or sub_end > end:
                break
            i = sub_end
            yield fn, 2, sub_start, sub_end
        elif wt == 5:
            if i + 4 > end:
                break
            i += 4
        elif wt == 1:
            if i + 8 > end:
                break
            i += 8
        else:
            break


def _has_any_needle(buf: bytes | bytearray, start: int, end: int, needles: tuple[bytes, ...]) -> bool:
    for ndl in needles:
        if buf.find(ndl, start, end) != -1:
            return True
    return False


def _pb_read_varint_field(buf: bytes | bytearray, start: int, end: int, target_fn: int) -> int | None:
    """Scan a message span and return the last varint value for ``target_fn``, or None."""
    val: int | None = None
    for fn, wt, a, _ in _pb_iter_fields(buf, start, end):
        if wt == 0 and fn == target_fn:
            val = a
    return val


def _pb_read_varints_span(buf: bytes | bytearray, start: int, end: int) -> dict[int, int]:
    """Scan a message span and return all top-level varint fields without copying slices."""
    varints: dict[int, int] = {}
    for fn, wt, a, _ in _pb_iter_fields(buf, start, end):
        if wt == 0:
            varints[fn] = a
    return varints


def _dominant_enum(found: list[dict[int, int]]) -> int:
    """The model enum (field 1) of the record carrying the most tokens in ``found``.

    A blob is one model in practice; a mixed blob's whole summed entry is attributed to
    its dominant model. ONE entry per steps idx (one per generation for gen_metadata)
    preserves every key invariant (the ``:``/``@``/``#`` namespaces, RPC-purge prefixes,
    memo/prune).
    """
    if not found:
        return 0
    best = max(found, key=lambda vd: sum(vd.get(f, 0) for f in (USAGE_INPUT, USAGE_CACHED, USAGE_OUTPUT)))
    return best.get(USAGE_MODEL, 0)


def _pb_fields(buf: bytes) -> tuple[dict[int, int], list[tuple[int, bytes]]]:
    """Decode ONE protobuf message level -> (varints, subs).

    ``varints`` maps field number -> value (wire types 0/1/5 collapsed to a number) and ``subs`` is
    the ordered list of ``(field_number, bytes)`` length-delimited submessages. Fails soft: a
    malformed tail just stops the walk (matching ``_pb_find_usage``'s tolerance).
    """
    varints: dict[int, int] = {}
    subs: list[tuple[int, bytes]] = []
    for fn, wt, a, b in _pb_iter_fields(buf, 0, len(buf)):
        if wt == 0:
            varints[fn] = a
        elif wt == 2:
            subs.append((fn, buf[a:b]))
    return varints, subs


def _pb_find_usage_span(
    buf: bytes | bytearray,
    start: int,
    end: int,
    depth: int,
    out: list[dict[int, int]],
    valid_markers: frozenset[int],
    needles: tuple[bytes, ...],
) -> None:
    varints: dict[int, int] = {}
    subs: list[tuple[int, int]] = []
    for fn, wt, a, b in _pb_iter_fields(buf, start, end):
        if wt == 0:
            varints[fn] = a
        elif wt == 2:
            if depth < 8 and (b - a) >= 6 and _has_any_needle(buf, a, b, needles):
                subs.append((a, b))
    if (varints.get(USAGE_MARKER) in valid_markers
            and USAGE_MODEL in varints and USAGE_INPUT in varints):
        out.append(varints)
    if subs:
        next_depth = depth + 1
        for sub_start, sub_end in subs:
            _pb_find_usage_span(buf, sub_start, sub_end, next_depth, out, valid_markers, needles)


def _pb_find_usage(
    buf: bytes,
    depth: int = 0,
    out: list[dict[int, int]] | None = None,
    marker: int | None = None,
) -> list[dict[int, int]]:
    """Collect protobuf sub-messages identifiable as Antigravity usage records.

    A usage record is gated by ``field6 in {24, 26}`` (24 = pre-2.0 ``steps.metadata``
    layout; 26 = Antigravity-2.0 ``gen_metadata`` layout) AND field 2 present (input tokens).
    Field 1 is the *model* enum (e.g. 1016/1036=Gemini Pro, 1020/1133=Gemini Flash), so we
    must NOT gate on a single value or non-Pro generations (Flash/Claude/etc.) are dropped.

    ``marker``: when provided, gate on that exact value (e.g. ``marker=26`` for the fallback
    gen_metadata path). When None (the default), accept both 24 and 26.
    """
    if out is None:
        out = []
    if depth > 8:
        return out
    raw: bytes | bytearray = buf if isinstance(buf, (bytes, bytearray)) else bytes(buf)
    n = len(raw)
    if n < 6:
        return out
    if marker is None:
        valid_markers = _DEFAULT_MARKERS
        needles = _DEFAULT_MARKER_NEEDLES
    else:
        valid_markers = frozenset((marker,))
        encoded = _encode_varint(marker)
        if not encoded:
            return out
        needles = (b"\x30" + encoded,)
    if not _has_any_needle(raw, 0, n, needles):
        return out
    _pb_find_usage_span(raw, 0, n, depth, out, valid_markers, needles)
    return out


def _dedupe_usage_records(found: list[dict[int, int]]) -> list[dict[int, int]]:
    """Drop exact duplicate usage records, keeping first-seen order.

    A gen_metadata generation stores its usage record TWICE — at ``field4`` and again at
    ``field17.2`` — so the recursive ``_pb_find_usage`` returns each one twice (measured on
    real undated CLI blobs: 28 records, 14 unique). Distinct generations with identical
    token counts are vanishingly unlikely within one blob; double-counting every one is not."""
    seen: set[tuple[tuple[int, int], ...]] = set()
    out: list[dict[int, int]] = []
    for rec in found:
        key = tuple(sorted(rec.items()))
        if key not in seen:
            seen.add(key)
            out.append(rec)
    return out


def _pb_step_secs(buf: bytes) -> int | None:
    """Creation time (unix seconds) of a ``steps.metadata`` blob, else ``None``.

    The step's ``createdAt`` is a ``google.protobuf.Timestamp`` at metadata field 1, seconds
    in its field 1 — the same instant the language server's GetCascadeTrajectorySteps reply
    names ``metadata.createdAt``. A blob whose field 1 is not a message holding a plausible
    epoch second (2001..2286, so a model enum or token count read from another layout can't
    pass) has no timestamp.
    """
    raw: bytes | bytearray = buf if isinstance(buf, (bytes, bytearray)) else bytes(buf)
    for fn, wt, a, b in _pb_iter_fields(raw, 0, len(raw)):
        if wt == 2 and fn == 1:
            secs = _pb_read_varint_field(raw, a, b, 1)
            return secs if isinstance(secs, int) and 1_000_000_000 <= secs < 10_000_000_000 else None
    return None


def _pb_generations(buf: bytes, require_timestamp: bool = True) -> list[dict[str, Any]]:
    """Extract per-generation usage from a ``gen_metadata.data`` blob.

    Each row is a root wrapping its generation(s) under field 1; each generation carries:
      - a usage record at ``generation.field4`` — gated by ``field6 in {24, 26}`` (24 = pre-2.0,
        26 = the Antigravity-2.0 marker flip; accept both or 2.0 generations are dropped), with a
        model enum (field 1) and uncached-input (field 2); tokens are 2=uncached-input, 3=output,
        5=cached-input. The SAME record is duplicated at ``generation.field17.2`` — read field 4
        ONLY, never both, or the totals double.
      - a ``google.protobuf.Timestamp`` at ``generation.field9.field4``, seconds in its field 1.

    Returns ``[{u, c, o, me, mk, secs}]`` — one entry per usage-bearing generation (``mk`` is the
    record's field-6 marker, 24 or 26). Dating by this EMBEDDED timestamp (not the DB file mtime)
    is what makes the per-day buckets correct: re-scanning a file never re-stamps old generations
    as "today", and a late-flushed generation lands on its real day. A generation missing the
    usage record is skipped; one missing the timestamp is skipped too unless
    ``require_timestamp=False``, which returns it with ``secs: None`` (the caller dates it) —
    still reading field 4 only, so it never picks up the field-17.2 duplicate.
    """
    raw: bytes | bytearray = buf if isinstance(buf, (bytes, bytearray)) else bytes(buf)
    n = len(raw)
    if n == 0:
        return []
    out: list[dict[str, Any]] = []
    gen_spans: list[tuple[int, int]] = [
        (a, b) for fn, wt, a, b in _pb_iter_fields(raw, 0, n) if wt == 2 and fn == 1
    ]
    if not gen_spans:
        gen_spans.append((0, n))

    for g_start, g_end in gen_spans:
        usage: dict[int, int] | None = None
        secs: int | None = None
        for fn, wt, a, b in _pb_iter_fields(raw, g_start, g_end):
            if wt != 2:
                continue
            if fn == 4 and usage is None:
                uva = _pb_read_varints_span(raw, a, b)
                if (uva.get(USAGE_MARKER) in _DEFAULT_MARKERS
                        and USAGE_MODEL in uva and USAGE_INPUT in uva):
                    usage = uva
            elif fn == 9 and secs is None:
                for tfn, twt, ta, tb in _pb_iter_fields(raw, a, b):
                    if twt == 2 and tfn == 4:
                        t_secs = _pb_read_varint_field(raw, ta, tb, 1)
                        if t_secs is not None:
                            secs = t_secs
                            break
            if usage is not None and secs is not None:
                break
        if usage is not None and (secs is not None or not require_timestamp):
            out.append({
                "u": usage.get(USAGE_INPUT, 0),
                "c": usage.get(USAGE_CACHED, 0),
                "o": usage.get(USAGE_OUTPUT, 0),
                "me": usage.get(USAGE_MODEL, 0),
                "mk": usage.get(USAGE_MARKER, 0),
                "secs": secs,
            })
    return out
