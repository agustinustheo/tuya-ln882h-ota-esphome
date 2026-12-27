#!/usr/bin/env python3
"""Wrap an ESPHome raw_firmware.bin (generic-ln882h-tuya) into:
1) a standard Tuya TYBL XZ UG image (verified offline by host_check_ug if provided), and
2) a single-partition UF2 targeting ONLY device:ota (0x11A000+0xA8000).

Why this matters:
Standard ESPHome/LibreTiny multi-partition UF2 images for generic-ln882h-tuya
include a Lightning SDK partition table for 0x006000, which overwrites Tuya's
YTflash_table and breaks the stock Tuya TYBL bootloader. Wrapping a standard
TYBL UG inside an ota-only UF2 lets LibreTiny's Update/uf2ota write the UG
directly to 0x11A000 without touching boot, part_table, or ln_nvds. On reboot,
the stock Tuya bootloader validates all checksums, decompresses the XZ payload
to 0x007100, and boots the new ESPHome image safely.
"""
from __future__ import annotations

import argparse
import hashlib
import lzma
import shutil
import struct
import subprocess
from pathlib import Path


def build_standard_ug(raw: bytes, version: str = "1.0.0") -> bytes:
    xz = lzma.compress(
        raw,
        format=lzma.FORMAT_XZ,
        check=lzma.CHECK_CRC32,
        filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 4096}],
    )
    assert lzma.decompress(xz, format=lzma.FORMAT_XZ) == raw, "xz roundtrip mismatch"

    ver_b = version.encode("ascii")
    if len(ver_b) >= 12:
        raise ValueError("version string must be shorter than 12 bytes")

    h = bytearray(52)
    struct.pack_into("<I", h, 0, 0x5459424C)  # 'TYBL'
    h[4] = 52
    h[5] = 2  # xz
    h[6:9] = b"app"
    struct.pack_into("<I", h, 20, 564 + len(xz))
    struct.pack_into("<I", h, 24, 4)
    h[28 : 28 + len(ver_b)] = ver_b
    struct.pack_into("<I", h, 40, len(raw))
    struct.pack_into("<I", h, 44, 4)
    struct.pack_into("<I", h, 48, sum(h[:48]) & 0xFFFFFFFF)

    chk = bytearray(512)
    struct.pack_into("<I", chk, 0, sum(xz) & 0xFFFFFFFF)
    struct.pack_into("<I", chk, 256, sum(raw) & 0xFFFFFFFF)

    ug = bytes(h) + bytes(chk) + xz
    if len(ug) > 1024 * 672:
        raise ValueError(f"UG too large for 672 KiB ota partition: {len(ug)} bytes")
    return ug


def verify_uf2(uf2_path: Path, expected_ug: bytes) -> None:
    uf2 = uf2_path.read_bytes()
    if len(uf2) % 512 != 0:
        raise ValueError(f"UF2 length not a multiple of 512: {len(uf2)}")
    n = len(uf2) // 512
    buf = bytearray()
    for i in range(1, n):
        blk = uf2[i * 512 : (i + 1) * 512]
        m0, m1, _flags, addr, psize, _bno, _total, _fam = struct.unpack_from("<8I", blk, 0)
        if m0 != 0x0A324655 or m1 != 0x9E5D5157:
            raise ValueError(f"Bad UF2 magic at block {i}")
        if i == 1 and (addr != 0 or blk[32:36] != b"LBYT"):
            raise ValueError("Block 1 does not start with TYBL header at offset 0")
        buf.extend(blk[32 : 32 + psize])
    if bytes(buf) != expected_ug:
        raise ValueError(f"UF2 payload mismatch: {len(buf)} vs {len(expected_ug)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", required=True, type=Path, help="Path to ESPHome raw_firmware.bin")
    ap.add_argument("--out-dir", required=True, type=Path, help="Output directory")
    ap.add_argument("--name", required=True, help="Output base name (e.g. smartplug-1)")
    ap.add_argument("--host-check-ug", type=Path, help="Optional path to compiled host_check_ug binary")
    ap.add_argument("--ltchiptool", default="ltchiptool", help="Path to ltchiptool executable")
    ap.add_argument("--fw", default="esphome:2026.12.2", help="UF2 firmware tag (name:version)")
    ap.add_argument("--lt-version", default="1.14.0", help="UF2 LibreTiny version tag")
    ap.add_argument("--version", default="1.0.0", help="UG header version string (<12 chars)")
    args = ap.parse_args()

    ltchiptool = shutil.which(args.ltchiptool) or args.ltchiptool
    args.out_dir.mkdir(parents=True, exist_ok=True)
    raw = args.raw.read_bytes()
    raw_copy = args.out_dir / f"{args.name}.raw.bin"
    raw_copy.write_bytes(raw)

    ug = build_standard_ug(raw, version=args.version)
    ug_path = args.out_dir / f"{args.name}.ota.ug.bin"
    ug_path.write_bytes(ug)
    print(f"UG: {ug_path} raw={len(raw)} ug={len(ug)} sha256={hashlib.sha256(ug).hexdigest()}")

    if args.host_check_ug:
        subprocess.run([str(args.host_check_ug), str(ug_path), str(raw_copy)], check=True)

    uf2_path = args.out_dir / f"{args.name}-tuya-ota.uf2"
    subprocess.run(
        [
            str(ltchiptool),
            "uf2",
            "write",
            "-o",
            str(uf2_path),
            "-b",
            "generic-ln882h-tuya",
            "-F",
            args.fw,
            "-L",
            args.lt_version,
            "--legacy",
            f"{ug_path}=device:ota",
        ],
        check=True,
    )
    verify_uf2(uf2_path, ug)
    print(f"UF2 VERIFIED: {uf2_path} ({uf2_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
