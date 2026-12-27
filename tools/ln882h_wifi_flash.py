#!/usr/bin/env python3
"""Tuya LN882H AP-v4 and LAN v3.5 OTA protocol helpers.

Stage 1 (AP mode, TLS-PSK on TCP 6668):
  GET_DEV_INFO (0x16), SET_DEV_SCHEMA (0x17) with devId/localKey/secKey = uuid.
Stage 2 (LAN mode, TCP 6668):
  localKey handshake (0x03/0x04/0x05), LAN_OTA_START (0x1A), answer 0x1B chunk
  requests from a Tuya TYBL UG image, receive 0x1C, hold session open.

Built from public protocol implementations:
- UnTuyaOS3 AP flow (tuya-cloudcutter/UnTuyaOS3)
- wulfftech/tuya-devices-research LAN OTA protocol and lpv35.py
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import select
import socket
import ssl
import struct
import sys
import time
from hashlib import md5
from pathlib import Path

import sslpsk3

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lpv35  # noqa: E402

DEFAULT_TARGET = "192.168.176.1"
PORT = 6668
AP_KEY = md5(bytes.fromhex("4f 58 4c 76 73 6c 43 76 55 78 63 54 50 4c 47 4f")).digest()
FRM_AP_CFG_GET_DEV_INFO = 0x16
FRM_AP_CFG_SET_DEV_SCHEMA = 0x17
FRM_LAN_OTA_START = 0x1A
FRM_LAN_OTA_DATA = 0x1B
FRM_LAN_OTA_END = 0x1C
MAX_CHUNK_REQUESTS = 4096


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class FrameReader:
    """Read 6699 frames from a TCP/TLS stream, tolerating coalesced frames."""

    def __init__(self, sock: socket.socket, key: bytes, alt_key: bytes | None = None):
        self.sock = sock
        self.key = key
        self.alt_key = alt_key
        self.buffer = b""
        self.closed = False

    def _decode(self, raw: bytes) -> dict[str, object]:
        info = None
        last_error: Exception | None = None
        for key in (self.key, self.alt_key):
            if key is None:
                continue
            try:
                info = lpv35.parse_frame(raw, key=key, mode=lpv35.MODE_GCM)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        if info is None:
            raise lpv35.FrameError(f"cannot decrypt frame: {last_error}")
        payload = info["payload"]
        return {
            "cmd": info["cmd"],
            "seq": info["seq"],
            "retcode_le": int.from_bytes(payload[:4], "little") if len(payload) >= 4 else None,
            "retcode_be": int.from_bytes(payload[:4], "big") if len(payload) >= 4 else None,
            "body": payload[4:] if len(payload) >= 4 else payload,
        }

    def next_frame(self, timeout: float) -> dict[str, object] | None:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if len(self.buffer) >= 18:
                if self.buffer[:4] != lpv35.PREFIX:
                    raise lpv35.FrameError(f"bad frame prefix {self.buffer[:8].hex()}")
                length = int.from_bytes(self.buffer[14:18], "big")
                total = length + 22
                if length < 28 or total > 0x20000:
                    raise lpv35.FrameError(f"bad frame length {length}")
                if len(self.buffer) >= total:
                    raw, self.buffer = self.buffer[:total], self.buffer[total:]
                    return self._decode(raw)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready, _, _ = select.select([self.sock], [], [], remaining)
            if not ready:
                return None
            data = self.sock.recv(65535)
            if not data:
                self.closed = True
                return {"closed": True}
            self.buffer += data


def send_frame(sock: socket.socket, cmd: int, payload: bytes, seq: int, key: bytes) -> None:
    sock.sendall(lpv35.build_frame(cmd, payload, seq=seq, key=key, mode=lpv35.MODE_GCM))


def wait_for_tcp(target: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            probe = socket.create_connection((target, PORT), timeout=1.0)
            probe.close()
            return
        except OSError:
            time.sleep(0.5)
    raise ConnectionError("TCP 6668 did not reopen after schema update")


def ap_schema(target: str, timeout: float) -> str:
    """Read uuid and install known temporary schema. Returns uuid string."""
    raw = socket.create_connection((target, PORT), timeout=timeout)
    raw.settimeout(timeout)
    tls = None
    try:
        tls = sslpsk3.wrap_socket(
            raw,
            ssl_version=ssl.PROTOCOL_TLSv1_2,
            ciphers="ALL:!ADH:!LOW:!EXP:!MD5:@STRENGTH",
            psk=lambda hint: b"123456",
            server_side=True,
        )
        tls.settimeout(timeout)
        reader = FrameReader(tls, AP_KEY)
        send_frame(tls, FRM_AP_CFG_GET_DEV_INFO, b"", 1, AP_KEY)
        info = reader.next_frame(timeout)
        if not info or info.get("closed"):
            raise ConnectionError("no AP GET_DEV_INFO response")
        if info["cmd"] != FRM_AP_CFG_GET_DEV_INFO or info["retcode_le"] != 0:
            raise RuntimeError(f"GET_DEV_INFO failed: cmd={info['cmd']} rc={info['retcode_le']}")
        dev_info = json.loads(info["body"])
        if not isinstance(dev_info, dict):
            raise ValueError("GET_DEV_INFO body is not a JSON object")
        uuid = str(dev_info["uuid"])
        log(f"AP GET_DEV_INFO succeeded; uuid length={len(uuid)} (value not logged)")
        uuid_file = os.environ.get("LN882H_UUID_FILE")
        if uuid_file:
            fd = os.open(uuid_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(uuid)
            log(f"Saved temporary key to 0600 file {uuid_file}")
        if len(uuid.encode("ascii")) != 16:
            raise ValueError(f"expected 16-byte uuid for temporary key, got {len(uuid)} chars")

        schema = {
            "devId": uuid,
            "secKey": uuid,
            "localKey": uuid,
        }
        send_frame(tls, FRM_AP_CFG_SET_DEV_SCHEMA, json.dumps(schema, separators=(",", ":")).encode(), 2, AP_KEY)
        reply = reader.next_frame(timeout)
        if not reply or reply.get("closed"):
            raise ConnectionError("no SET_DEV_SCHEMA response")
        if reply["cmd"] != FRM_AP_CFG_SET_DEV_SCHEMA or reply["retcode_le"] != 0:
            body_preview = bytes(reply.get("body", b""))[:100]
            raise RuntimeError(
                f"SET_DEV_SCHEMA failed: cmd={reply['cmd']} rc={reply['retcode_le']} body={body_preview!r}"
            )
        log("SET_DEV_SCHEMA accepted; temporary localKey/secKey installed")
        return uuid
    finally:
        if tls is not None:
            try:
                tls.close()
            except OSError:
                pass
        else:
            raw.close()


def compute_file_hmac(image: bytes, sec_key: bytes) -> str:
    """HMAC-SHA256(secKey, uppercase-hex(SHA256(image))), uppercase output."""
    digest = hashlib.sha256(image).hexdigest().upper().encode("ascii")
    return hmac.new(sec_key, digest, hashlib.sha256).hexdigest().upper()


def build_start_body(image_len: int, version: str, file_hmac: str) -> bytes:
    return json.dumps(
        {
            "otaChannel": 0,
            "otaVersion": version,
            "fileHmac": file_hmac,
            "isDiffOta": 0,
            "otaFileLen": image_len,
        },
        separators=(",", ":"),
    ).encode("ascii")


def lan_handshake(sock: socket.socket, local_key: bytes, timeout: float) -> tuple[FrameReader, bytes]:
    if len(local_key) != 16:
        raise ValueError("localKey must be 16 bytes")
    reader = FrameReader(sock, local_key)
    rand_a = os.urandom(16)
    send_frame(sock, lpv35.CMD_HS_NONCE, rand_a, 1, local_key)
    deadline = time.monotonic() + timeout
    while True:
        info = reader.next_frame(max(0.01, deadline - time.monotonic()))
        if info is None:
            raise TimeoutError("no handshake response")
        if info.get("closed"):
            raise ConnectionError("closed during handshake")
        if info["cmd"] == lpv35.CMD_HS_HMAC:
            break
    payload = (
        (info["retcode_be"] or 0).to_bytes(4, "big") + bytes(info["body"])
    )
    rc, rand_b, device_mac = lpv35.parse_hs_resp(payload)
    if rc != 0:
        raise RuntimeError(f"handshake returned retcode {rc}")
    want = lpv35.rand_a_hmac(local_key, rand_a)
    if not hmac.compare_digest(device_mac, want):
        raise RuntimeError("device handshake HMAC mismatch")
    session_key = lpv35.derive_session_key(local_key, rand_b, rand_a)
    # cmd 5 uses localKey; success has no reply.
    send_frame(sock, lpv35.CMD_HS_DONE, lpv35.rand_b_hmac(local_key, rand_b), 2, local_key)
    reader.buffer = b""  # discard unsolicited pre-session status frames
    reader.key = session_key
    reader.alt_key = local_key
    return reader, session_key


def run_lan_transfer(
    sock: socket.socket,
    local_key: bytes,
    sec_key: bytes,
    image: bytes,
    version: str,
    hold_seconds: float,
    total_timeout: float,
) -> bool:
    """Run handshake + full LAN OTA on an already-connected TCP socket."""
    sock.settimeout(max(1.0, total_timeout))
    reader, session_key = lan_handshake(sock, local_key, timeout=8.0)
    log("LAN handshake succeeded; session key derived")
    file_hmac = compute_file_hmac(image, sec_key)
    body = build_start_body(len(image), version, file_hmac)
    log(f"Image: {len(image)} bytes sha256={hashlib.sha256(image).hexdigest()[:16]}...")
    log(f"fileHmac={file_hmac[:16]}... (64 uppercase hex chars)")
    send_frame(sock, FRM_LAN_OTA_START, body, 4, session_key)
    log("Sent LAN_OTA_START 0x1A; waiting for receiver")

    started = time.monotonic()
    deadline = started + total_timeout
    sent_chunks = 0
    sent_bytes = 0
    send_seq = 5
    complete = False
    applied_signal = False

    while time.monotonic() < deadline:
        info = reader.next_frame(min(10.0, max(0.1, deadline - time.monotonic())))
        if info is None:
            if complete:
                continue
            raise TimeoutError("timed out waiting for OTA response/chunk request")
        if info.get("closed"):
            if complete:
                log("Device closed the LAN session after OTA finish (expected during reboot)")
                applied_signal = True
                break
            raise ConnectionError("device closed session before OTA finish")
        cmd = int(info["cmd"])
        if cmd == 0x08:
            continue
        if cmd == FRM_LAN_OTA_START:
            rc = int(info.get("retcode_le") or 0)
            reply_body = bytes(info.get("body") or b"")
            if rc != 0 or reply_body:
                preview = reply_body[:200].decode("utf-8", errors="replace")
                log(f"OTA start rejected: retcode={rc} body={preview!r}")
                return False
            log("OTA start acknowledged (retcode 0)")
            continue
        if cmd == FRM_LAN_OTA_DATA:
            reply_body = bytes(info.get("body") or b"")
            try:
                request = json.loads(reply_body.decode("utf-8"))
                offset = int(request["file_offset"])
                length = int(request["data_block_len"])
            except Exception as exc:  # noqa: BLE001
                preview = reply_body[:200].decode("utf-8", errors="replace")
                log(f"OTA aborted/error from device: {preview!r} ({exc})")
                return False
            if offset < 0 or length <= 0 or offset + length > len(image):
                log(f"Invalid chunk request offset={offset} length={length} image={len(image)}")
                return False
            if sent_chunks >= MAX_CHUNK_REQUESTS:
                log("Too many chunk requests; aborting")
                return False
            chunk = image[offset : offset + length]
            send_frame(sock, FRM_LAN_OTA_DATA, chunk, send_seq, session_key)
            send_seq += 1
            sent_chunks += 1
            sent_bytes += len(chunk)
            if sent_chunks <= 3 or sent_chunks % 32 == 0:
                log(
                    f"Chunk {sent_chunks}: offset={offset} len={len(chunk)} "
                    f"total={sent_bytes}/{len(image)}"
                )
            continue
        if cmd == FRM_LAN_OTA_END:
            complete = True
            log(
                f"OTA_END 0x1C received after {sent_chunks} chunks / {sent_bytes} bytes; "
                f"holding session open up to {hold_seconds:.0f}s for apply"
            )
            hold_deadline = time.monotonic() + hold_seconds
            while time.monotonic() < hold_deadline:
                nxt = reader.next_frame(min(5.0, max(0.1, hold_deadline - time.monotonic())))
                if nxt is None:
                    continue
                if nxt.get("closed"):
                    log("Device closed session while applying/rebooting")
                    applied_signal = True
                    break
                if int(nxt["cmd"]) != 0x08:
                    preview = bytes(nxt.get("body") or b"")[:160].decode("utf-8", errors="replace")
                    log(f"Post-0x1C frame cmd=0x{int(nxt['cmd']):02x} body={preview!r}")
            return sent_bytes == len(image)
        log(f"Skipping unexpected frame cmd=0x{cmd:02x}")

    if not complete:
        log("Timed out before OTA_END 0x1C")
        return False
    return sent_bytes == len(image)


def lan_flash(target: str, local_key: bytes, sec_key: bytes, image: bytes, version: str, hold: float, total_timeout: float) -> bool:
    sock = socket.create_connection((target, PORT), timeout=8.0)
    try:
        return run_lan_transfer(sock, local_key, sec_key, image, version, hold, total_timeout)
    finally:
        try:
            sock.close()
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=DEFAULT_TARGET)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--version", default="9.0.0")
    parser.add_argument("--hold", type=float, default=90.0)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--ap-timeout", type=float, default=10.0)
    parser.add_argument(
        "--stage",
        choices=("all", "schema", "lan"),
        default="all",
        help="schema=AP info+schema only; lan=reuse saved uuid; all=try both in one boot",
    )
    parser.add_argument(
        "--uuid-file",
        type=Path,
        default=Path("/tmp/ln882h-flash/last_uuid.txt"),
        help="0600 file storing the temporary uuid key from the schema stage",
    )
    args = parser.parse_args()

    image = args.image.read_bytes()
    if len(image) < 564 or image[:4] != b"LBYT":
        log("ERROR: image does not start with a Tuya TYBL header (magic 0x5459424C)")
        return 2
    log(f"Starting AP+LAN Wi-Fi flash stage={args.stage} against {args.target}")
    log(f"UG image {len(image)} bytes; sha256={hashlib.sha256(image).hexdigest()}")

    os.environ["LN882H_UUID_FILE"] = str(args.uuid_file)
    if args.stage in ("all", "schema"):
        uuid = ap_schema(args.target, args.ap_timeout)
        if args.stage == "schema":
            log("SCHEMA STAGE COMPLETE: power-cycle the plug, then run --stage lan")
            return 0
    else:
        uuid = args.uuid_file.read_text(encoding="ascii")
        log(f"Loaded temporary key from {args.uuid_file} (length={len(uuid)})")
        if len(uuid) != 16:
            log("ERROR: saved temporary key is not 16 bytes")
            return 2

    temp_key = uuid.encode("ascii")
    if args.stage == "all":
        log("Waiting 5s for socket reconfiguration")
        time.sleep(5.0)
    wait_for_tcp(args.target, timeout=30.0)
    log("TCP 6668 reachable; starting LAN OTA session with temporary key")
    ok = lan_flash(args.target, temp_key, temp_key, image, args.version, args.hold, args.timeout)
    if ok:
        log("SUCCESS: transfer complete and session held through apply")
        return 0
    log("FAILED: transfer did not complete cleanly")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
