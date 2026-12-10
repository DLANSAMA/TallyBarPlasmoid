"""Unit tests for proto_wire protobuf parsing and hardening."""
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "io.github.dlansama.tallybar" / "contents" / "code"))

from proto_wire import (
    _dominant_enum,
    _pb_fields,
    _pb_find_usage,
    _pb_generations,
    _pb_iter_fields,
    _pb_read_varint,
    _pb_step_secs,
)


def _varint(val: int) -> bytes:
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


def _fv(fn: int, val: int) -> bytes:
    return _varint((fn << 3) | 0) + _varint(val)


def _fb(fn: int, payload: bytes) -> bytes:
    return _varint((fn << 3) | 2) + _varint(len(payload)) + payload


def _usage_rec(model: int = 1133, u: int = 100, o: int = 50, c: int = 25, marker: int = 24) -> bytes:
    return _fv(1, model) + _fv(2, u) + _fv(3, o) + _fv(5, c) + _fv(6, marker)


def test_pb_read_varint_valid():
    assert _pb_read_varint(b"\x00", 0) == (0, 1)
    assert _pb_read_varint(b"\x01", 0) == (1, 1)
    assert _pb_read_varint(b"\x7F", 0) == (127, 1)
    assert _pb_read_varint(b"\x80\x01", 0) == (128, 2)
    assert _pb_read_varint(b"\x96\x01", 0) == (150, 2)
    assert _pb_read_varint(b"\xff\xff\xff\xff\x07", 0) == (0x7FFFFFFF, 5)


def test_pb_read_varint_eof_raises_indexerror():
    with pytest.raises(IndexError, match="Unexpected EOF"):
        _pb_read_varint(b"\x80", 0)
    with pytest.raises(IndexError, match="Unexpected EOF"):
        _pb_read_varint(b"", 0)


def test_pb_read_varint_overflow_raises_valueerror():
    # 10 bytes with high bit set (70 bits of shift > 64 bits)
    malformed = b"\x80" * 12
    with pytest.raises(ValueError, match="exceeds 64 bits"):
        _pb_read_varint(malformed, 0)


def test_dominant_enum():
    assert _dominant_enum([]) == 0
    records = [
        {1: 1016, 2: 100, 3: 50, 5: 10},   # total 160
        {1: 1020, 2: 500, 3: 100, 5: 50},  # total 650 -> dominant
        {1: 1036, 2: 50, 3: 10, 5: 5},     # total 65
    ]
    assert _dominant_enum(records) == 1020


def test_pb_fields_soft_failure():
    # Malformed length exceeding buffer length
    malformed_chunk = b"\x12\x50\x01\x02"  # tag (2, length-delimited), length 80, only 2 bytes follow
    varints, subs = _pb_fields(malformed_chunk)
    assert subs == []


def test_pb_find_usage_depth_limit():
    empty_res = _pb_find_usage(b"\x00", depth=9)
    assert empty_res == []


def test_pb_generations_empty():
    assert _pb_generations(b"") == []
    # Arbitrary non-generation bytes
    assert _pb_generations(b"\x08\x01\x10\x02") == []


def test_pb_find_usage_prunes_utf8_text_chunks(monkeypatch):
    import proto_wire

    text_payload = ("Hello world! " * 200).encode("utf-8")
    usage = _usage_rec(model=1016, u=500, o=120, c=40, marker=24)
    blob = (
        _fb(1, text_payload)
        + _fb(2, _fb(1, text_payload))
        + _fb(3, b"abc")  # shorter than 6 bytes
        + _fb(9, usage)
    )

    calls = {"n": 0}
    orig = proto_wire._pb_find_usage_span

    def spy(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(proto_wire, "_pb_find_usage_span", spy)
    found = _pb_find_usage(blob)
    assert len(found) == 1
    assert found[0][1] == 1016 and found[0][2] == 500
    # Top-level span + the single field-9 usage span; text chunks were pruned.
    assert calls["n"] == 2


def test_pb_find_usage_unpinned_model_enum():
    for model_enum in (1, 1016, 1133, 999999):
        blob = _fb(4, _usage_rec(model=model_enum, u=42, o=7, c=0, marker=24))
        found = _pb_find_usage(blob)
        assert len(found) == 1
        assert found[0][1] == model_enum
        assert found[0][2] == 42


def test_pb_find_usage_marker_parameterization():
    rec24 = _usage_rec(model=1016, u=10, o=5, c=0, marker=24)
    rec26 = _usage_rec(model=1133, u=20, o=6, c=0, marker=26)
    rec200 = _usage_rec(model=1036, u=30, o=7, c=0, marker=200)  # multi-byte LEB128 varint
    blob = _fb(1, rec24) + _fb(2, rec26) + _fb(3, rec200)

    default_found = _pb_find_usage(blob)
    assert [r[6] for r in default_found] == [24, 26]

    assert [r[6] for r in _pb_find_usage(blob, marker=24)] == [24]
    assert [r[6] for r in _pb_find_usage(blob, marker=26)] == [26]
    assert [r[6] for r in _pb_find_usage(blob, marker=200)] == [200]
    assert _pb_find_usage(blob, marker=999) == []
    assert _pb_find_usage(blob, marker=-1) == []


def test_pb_find_usage_exact_depth_limit_8():
    rec = _usage_rec(model=1133, u=77, o=11, c=0, marker=24)
    # Wrap 8 times -> record sits at depth 8 (must be found).
    nested_8 = rec
    for _ in range(8):
        nested_8 = _fb(1, nested_8)
    assert len(_pb_find_usage(nested_8)) == 1

    # Wrap 9 times -> record sits at depth 9 (must NOT be found).
    nested_9 = _fb(1, nested_8)
    assert _pb_find_usage(nested_9) == []


def test_pb_find_usage_truncated_buffers():
    rec = _usage_rec(model=1133, u=100, o=20, c=5, marker=24)
    # Valid record followed by a truncated length-delimited field
    blob = _fb(2, rec) + b"\x1a\x50\x01\x02"
    found = _pb_find_usage(blob)
    assert len(found) == 1
    assert found[0][2] == 100

    # Truncated varint inside a short buffer never raises
    assert _pb_find_usage(b"\x30\x18\x80\x80\x80\x80") == []


def test_pb_buffer_types_bytearray_and_memoryview():
    ts = _fv(1, 1_750_000_123)
    rec = _usage_rec(model=1133, u=250, o=80, c=10, marker=26)
    step_blob = _fb(1, ts) + _fb(9, rec)
    gen_blob = _fb(1, _fb(4, rec) + _fb(9, _fb(4, ts)))

    for wrapper in (bytearray, memoryview):
        assert len(_pb_find_usage(wrapper(step_blob))) == 1
        assert _pb_step_secs(wrapper(step_blob)) == 1_750_000_123
        gens = _pb_generations(wrapper(gen_blob))
        assert len(gens) == 1
        assert gens[0] == {"u": 250, "c": 10, "o": 80, "me": 1133, "mk": 26, "secs": 1_750_000_123}


def test_pb_step_secs_early_exit_and_bounds():
    ts_valid = _fv(1, 1_750_000_555) + _fv(2, 999)
    # Trailing garbage with invalid wire type 6 after field 1 should never be touched
    blob = _fb(1, ts_valid) + b"\x0e\xff\xff\xff"
    assert _pb_step_secs(blob) == 1_750_000_555

    # Out-of-range timestamp (too small / too large) returns None
    assert _pb_step_secs(_fb(1, _fv(1, 12345))) is None
    assert _pb_step_secs(_fb(1, _fv(1, 10_000_000_001))) is None
    # Missing field 1 returns None
    assert _pb_step_secs(_fb(2, ts_valid)) is None


def test_pb_generations_early_exit_and_mixed_frames():
    ts1 = _fv(1, 1_750_000_100)
    rec1 = _usage_rec(model=1016, u=100, o=20, c=5, marker=26)
    rec2 = _usage_rec(model=1133, u=300, o=40, c=15, marker=26)

    # Frame 1: dated with duplicate at field 17 and malformed trailing wire type after field 9
    frame1 = _fb(4, rec1) + _fb(9, _fb(4, ts1)) + _fb(17, _fb(2, rec1)) + b"\x0e\xff"
    # Frame 2: undated (no field 9)
    frame2 = _fb(4, rec2) + _fb(17, _fb(2, rec2))

    blob = _fb(1, frame1) + _fb(1, frame2)

    dated = _pb_generations(blob, require_timestamp=True)
    assert len(dated) == 1
    assert dated[0]["u"] == 100 and dated[0]["secs"] == 1_750_000_100

    all_gens = _pb_generations(blob, require_timestamp=False)
    assert len(all_gens) == 2
    assert all_gens[0]["secs"] == 1_750_000_100
    assert all_gens[1]["u"] == 300 and all_gens[1]["secs"] is None

    # Unframed root generation (no field 1 wrapper)
    unframed = _pb_generations(frame1)
    assert len(unframed) == 1
    assert unframed[0]["u"] == 100 and unframed[0]["secs"] == 1_750_000_100


def test_pb_iter_fields_wire_types_0_1_2_5():
    f_varint = _fv(1, 300)
    f_fixed64 = _varint((2 << 3) | 1) + b"\x11\x22\x33\x44\x55\x66\x77\x88"
    f_bytes = _fb(3, b"hello")
    f_fixed32 = _varint((4 << 3) | 5) + b"\xaa\xbb\xcc\xdd"
    f_tail = _fv(5, 42)
    prefix = b"\xff\xff"
    suffix = b"\xee\xee"
    msg = f_varint + f_fixed64 + f_bytes + f_fixed32 + f_tail
    buf = prefix + msg + suffix

    start = len(prefix)
    end = start + len(msg)
    fields = list(_pb_iter_fields(buf, start, end))
    assert len(fields) == 3
    assert fields[0] == (1, 0, 300, 0)
    fn, wt, sub_start, sub_end = fields[1]
    assert (fn, wt) == (3, 2)
    assert buf[sub_start:sub_end] == b"hello"
    assert fields[2] == (5, 0, 42, 0)


def test_pb_iter_fields_truncated_fixed_width():
    # Wire type 5 (32-bit fixed) with only 3 bytes remaining stops cleanly after field 1
    trunc_wt5 = _fv(1, 7) + _varint((2 << 3) | 5) + b"\x01\x02\x03"
    assert list(_pb_iter_fields(trunc_wt5, 0, len(trunc_wt5))) == [(1, 0, 7, 0)]

    # Wire type 1 (64-bit fixed) with only 7 bytes remaining stops cleanly after field 1
    trunc_wt1 = _fv(1, 9) + _varint((2 << 3) | 1) + b"\x01\x02\x03\x04\x05\x06\x07"
    assert list(_pb_iter_fields(trunc_wt1, 0, len(trunc_wt1))) == [(1, 0, 9, 0)]


def test_pb_iter_fields_bad_lengths_and_malformed_varints():
    # Length-delimited field whose declared length exceeds end
    bad_len = _fv(1, 11) + _varint((2 << 3) | 2) + _varint(50) + b"short"
    assert list(_pb_iter_fields(bad_len, 0, len(bad_len))) == [(1, 0, 11, 0)]

    # Truncated varint value after tag
    trunc_val = _fv(1, 12) + _varint((2 << 3) | 0) + b"\x80"
    assert list(_pb_iter_fields(trunc_val, 0, len(trunc_val))) == [(1, 0, 12, 0)]

    # Overflowing (>64-bit) varint length
    overflow_len = _fv(1, 13) + _varint((2 << 3) | 2) + (b"\x80" * 12)
    assert list(_pb_iter_fields(overflow_len, 0, len(overflow_len))) == [(1, 0, 13, 0)]


def test_pb_iter_fields_unknown_wire_types():
    for unknown_wt in (3, 4, 6, 7):
        buf = _fv(1, 99) + _varint((2 << 3) | unknown_wt) + _fv(3, 123)
        assert list(_pb_iter_fields(buf, 0, len(buf))) == [(1, 0, 99, 0)]


def test_pb_iter_fields_lazy_early_exit(monkeypatch):
    import proto_wire

    # Valid field 1 followed by an unknown wire type tag (wire type 6)
    buf = _fv(1, 55) + _varint((2 << 3) | 6) + b"\xff\xff"
    calls = {"n": 0}
    orig = proto_wire._pb_read_varint_bounded

    def spy(b, i, end):
        calls["n"] += 1
        return orig(b, i, end)

    monkeypatch.setattr(proto_wire, "_pb_read_varint_bounded", spy)
    gen = _pb_iter_fields(buf, 0, len(buf))
    first = next(gen)
    assert first == (1, 0, 55, 0)
    # Only tag + value of field 1 were decoded; trailing invalid wire type was never touched.
    assert calls["n"] == 2


