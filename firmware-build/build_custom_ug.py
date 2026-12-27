#!/usr/bin/env python3
"""Build a Tuya LN882H UG image that survives stock 1.0.4's chunk-2 header
precheck: bytes 1024..1075 of the UG are a valid 52-byte header H0, while the
XZ stream decompresses to the Kickstart raw app with H0 placed in the unused
zero padding region (raw offset 430..481)."""
from __future__ import annotations

import argparse
import hashlib
import lzma
import struct
import zlib
from pathlib import Path


def u32(x: int) -> bytes:
    return struct.pack("<I", x & 0xFFFFFFFF)


def vli(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def build_sp(s_len: int, raw_len: int, version: bytes) -> bytes:
    if len(version) >= 12:
        raise ValueError("version string must be shorter than 12 bytes")
    h = bytearray(52)
    struct.pack_into("<I", h, 0, 0x5459424C)
    h[4] = 52
    h[5] = 2
    h[6:9] = b"app"
    struct.pack_into("<I", h, 20, 564 + s_len)
    struct.pack_into("<I", h, 24, 4)
    h[28 : 28 + len(version)] = version
    struct.pack_into("<I", h, 40, raw_len)
    struct.pack_into("<I", h, 44, 4)
    struct.pack_into("<I", h, 48, sum(h[:48]) & 0xFFFFFFFF)
    return bytes(h)


def build_custom_ug(raw: bytes, version: str = "9.0.0") -> tuple[bytes, bytes, bytes]:
    if len(raw) < 482:
        raise ValueError(f"raw image too short: {len(raw)} bytes")
    if any(raw[430:482]):
        raise ValueError("raw[430:482] is not all zero; refusing to overwrite non-zero app data")

    # Fixed LZMA2 layout: chunk1 data starts at S offset 27, length 430;
    # chunk2 header at 457..459, chunk2 data (H0) at 460..511.
    chunk1 = b"\x01" + struct.pack(">H", 430 - 1) + raw[:430]
    chunk2_hdr = b"\x02" + struct.pack(">H", 52 - 1)
    rest = raw[482:]
    post = (
        b"".join(
            b"\x02" + struct.pack(">H", len(c) - 1) + c
            for c in (rest[i : i + 65536] for i in range(0, len(rest), 65536))
        )
        + b"\x00"
    )
    stream_header = b"\xfd7zXZ\x00" + b"\x00\x01" + u32(zlib.crc32(b"\x00\x01"))
    block_header = bytes.fromhex("0200210100000000372797d6")

    # Total S length does not depend on H0 byte values (all chunks fixed length).
    lz2_len_probe = len(chunk1) + len(chunk2_hdr) + 52 + len(post)
    pad_len = (-lz2_len_probe) % 4
    unpadded = len(block_header) + lz2_len_probe + 4
    idx_body = b"\x00" + vli(1) + vli(unpadded) + vli(len(raw))
    idx_len = len(idx_body) + ((-len(idx_body)) % 4) + 4
    s_len = 12 + len(block_header) + lz2_len_probe + pad_len + 4 + idx_len + 12
    h0 = build_sp(s_len, len(raw), version.encode("ascii"))
    assert len(h0) == 52

    rprime = raw[:430] + h0 + raw[482:]
    assert len(rprime) == len(raw)
    lz2 = chunk1 + chunk2_hdr + h0 + post
    pad = b"\x00" * pad_len
    check = u32(zlib.crc32(rprime))
    idx = idx_body + b"\x00" * ((-len(idx_body)) % 4)
    idx += u32(zlib.crc32(idx))
    assert len(idx) == idx_len
    back = struct.pack("<I", (len(idx) // 4) - 1)
    fd = back + b"\x00\x01"
    footer = u32(zlib.crc32(fd)) + fd + b"YZ"
    stream = stream_header + block_header + lz2 + pad + check + idx + footer
    assert len(stream) == s_len, (len(stream), s_len)
    assert stream[460:512] == h0, "chunk-2 header prefix mismatch"
    assert lzma.decompress(stream, format=lzma.FORMAT_XZ) == rprime
    assert struct.unpack_from("<I", h0, 20)[0] == 564 + len(stream)

    chk = bytearray(512)
    struct.pack_into("<I", chk, 0, sum(stream) & 0xFFFFFFFF)
    struct.pack_into("<I", chk, 256, sum(rprime) & 0xFFFFFFFF)
    ug = h0 + bytes(chk) + stream
    assert len(ug) == 564 + s_len
    assert ug[1024:1076] == h0
    assert sum(ug[:48]) & 0xFFFFFFFF == struct.unpack_from("<I", ug, 48)[0]
    assert sum(stream) & 0xFFFFFFFF == struct.unpack_from("<I", ug, 52)[0]
    assert sum(rprime) & 0xFFFFFFFF == struct.unpack_from("<I", ug, 52 + 256)[0]
    return ug, rprime, h0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", type=Path, required=True, help="Input Kickstart LN882H raw app binary")
    ap.add_argument("--output", type=Path, required=True, help="Output custom Tuya UG binary")
    ap.add_argument("--out-raw", type=Path, help="Optional path to write patched decompressed raw binary")
    ap.add_argument("--version", default="9.0.0", help="Version string embedded in UG header (default: 9.0.0)")
    args = ap.parse_args()

    raw = args.raw.read_bytes()
    ug, rprime, h0 = build_custom_ug(raw, version=args.version)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(ug)
    if args.out_raw:
        args.out_raw.parent.mkdir(parents=True, exist_ok=True)
        args.out_raw.write_bytes(rprime)
    print(f"wrote {args.output} size={len(ug)} sha256={hashlib.sha256(ug).hexdigest()}")
    print(f"H0={h0.hex()} chunk2_prefix_ok={ug[1024:1076] == h0}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
