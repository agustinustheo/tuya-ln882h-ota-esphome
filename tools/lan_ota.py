#!/usr/bin/env python3
"""Stream a Tuya TYBL UG image to a Tuya v3.5 LN882H device over LAN OTA (TCP 6668).

Supports full OTA transfer (default) or a short staging probe (--max-chunks N)
that stops without completing the transfer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ln882h_wifi_flash as proto  # noqa: E402


def read_local_key(key_file: Path | None, key_stdin: bool) -> bytes:
    if key_stdin:
        key = sys.stdin.buffer.read().strip()
    elif key_file is not None:
        key = key_file.read_bytes().strip()
    else:
        raise ValueError("Provide --key-file or --key-stdin")
    if len(key) != 16:
        raise ValueError(f"Expected 16-byte localKey, got {len(key)} bytes")
    return key


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", required=True, help="LAN IP address of the target plug")
    ap.add_argument("--port", type=int, default=6668, help="Tuya LAN TCP port (default: 6668)")
    ap.add_argument("--key-file", type=Path, help="File containing the 16-byte device localKey")
    ap.add_argument("--key-stdin", action="store_true", help="Read the 16-byte localKey from stdin")
    ap.add_argument("--image", type=Path, required=True, help="Path to custom Tuya TYBL UG image")
    ap.add_argument("--version", default="9.0.0", help="Version string sent in 0x1A (default: 9.0.0)")
    ap.add_argument("--max-chunks", type=int, default=0, help="Stop after N chunks (0 = full transfer)")
    ap.add_argument("--hold", type=float, default=30.0, help="Seconds to hold session after 0x1C")
    ap.add_argument("--timeout", type=float, default=240.0, help="Overall transfer timeout in seconds")
    args = ap.parse_args()

    key = read_local_key(args.key_file, args.key_stdin)
    image = args.image.read_bytes()
    if len(image) < 564 or image[:4] != b"LBYT":
        print("ERROR: image does not start with Tuya TYBL header (magic 0x5459424C)", file=sys.stderr)
        return 2

    total_chunks = (len(image) + 1023) // 1024
    print(
        f"Target: {args.host}:{args.port} | image={len(image)} bytes ({total_chunks} chunks) "
        f"sha256={hashlib.sha256(image).hexdigest()[:16]}...",
        flush=True,
    )

    sock = reader = session_key = None
    last_err: Exception | None = None
    for attempt in range(1, 10):
        try:
            sock = socket.create_connection((args.host, args.port), timeout=4)
            sock.settimeout(8)
            reader, session_key = proto.lan_handshake(sock, key, timeout=8)
            print(f"handshake OK (attempt {attempt})", flush=True)
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if sock:
                sock.close()
                sock = None
            print(f"handshake attempt {attempt} failed: {exc}; retrying...", flush=True)
            time.sleep(2)
    if reader is None or sock is None or session_key is None:
        raise last_err or RuntimeError("handshake failed")

    try:
        file_hmac = proto.compute_file_hmac(image, key)
        body = proto.build_start_body(len(image), args.version, file_hmac)
        t0 = time.monotonic()
        proto.send_frame(sock, proto.FRM_LAN_OTA_START, body, 4, session_key)
        print(f"sent 0x1A otaFileLen={len(image)} otaVersion={args.version}", flush=True)

        sent = 0
        max_end = 0
        seq = 5
        deadline = time.monotonic() + args.timeout

        while time.monotonic() < deadline:
            info = reader.next_frame(min(10.0, max(0.1, deadline - time.monotonic())))
            if info is None:
                continue
            if info.get("closed"):
                print(
                    f"{time.monotonic()-t0:7.3f}s DEVICE_CLOSED_SESSION sent={sent} max_end={max_end}/{len(image)}",
                    flush=True,
                )
                return 0
            cmd = int(info["cmd"])
            rbody = bytes(info.get("body") or b"")
            dt = time.monotonic() - t0
            if cmd == 0x08:
                continue
            if cmd == 0x1A:
                rc = int(info.get("retcode_le") or 0)
                print(f"{dt:7.3f}s 0x1A reply retcode={rc} body={rbody[:160]!r}", flush=True)
                if rc != 0:
                    return 4
                continue
            if cmd == 0x1B:
                try:
                    req = json.loads(rbody.decode("utf-8"))
                    off = int(req["file_offset"])
                    length = int(req["data_block_len"])
                except Exception:  # noqa: BLE001
                    print(
                        f"{dt:7.3f}s ABORT retcode={info.get('retcode_le')} body={rbody[:200]!r} "
                        f"after sent={sent} chunks max_end={max_end}/{len(image)}",
                        flush=True,
                    )
                    if max_end == len(image):
                        print(
                            "All image bytes were transferred. Power-cycle the plug for 5 seconds "
                            "if it does not reboot automatically.",
                            flush=True,
                        )
                        return 0
                    return 1
                if args.max_chunks and sent >= args.max_chunks:
                    print(
                        f"{dt:7.3f}s PROBE_OK: device requested next chunk offset={off} len={length} "
                        f"after {sent} chunks; stopping early.",
                        flush=True,
                    )
                    return 0
                if off < 0 or length <= 0 or off + length > len(image):
                    print(f"BAD_REQUEST offset={off} len={length} image={len(image)}", flush=True)
                    return 6
                chunk = image[off : off + length]
                proto.send_frame(sock, proto.FRM_LAN_OTA_DATA, chunk, seq, session_key)
                seq += 1
                sent += 1
                max_end = max(max_end, off + len(chunk))
                if sent <= 3 or sent % 100 == 0 or sent >= total_chunks - 5:
                    print(
                        f"{dt:7.3f}s SENT chunk#{sent}/{total_chunks} offset={off} len={len(chunk)} "
                        f"end={off + len(chunk)}/{len(image)}",
                        flush=True,
                    )
                continue
            if cmd == 0x1C:
                print(
                    f"{dt:7.3f}s OTA_END 0x1C received after sent={sent} max_end={max_end}/{len(image)}; "
                    f"holding {args.hold:.0f}s...",
                    flush=True,
                )
                hold_until = time.monotonic() + args.hold
                while time.monotonic() < hold_until:
                    nxt = reader.next_frame(min(5.0, max(0.1, hold_until - time.monotonic())))
                    if nxt and nxt.get("closed"):
                        print(f"{time.monotonic()-t0:7.3f}s device closed session (rebooting)", flush=True)
                        return 0
                return 0
            print(f"{dt:7.3f}s other frame cmd=0x{cmd:02x} body={rbody[:120]!r}", flush=True)

        print("RESULT: TIMEOUT", flush=True)
        return 7
    finally:
        try:
            sock.close()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
