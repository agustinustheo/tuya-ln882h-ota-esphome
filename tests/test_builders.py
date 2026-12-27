import lzma
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "firmware-build"))

from build_custom_ug import build_custom_ug  # noqa: E402
from build_tuya_uf2 import build_standard_ug  # noqa: E402


class BuilderTests(unittest.TestCase):
    def _make_sample_raw(self, size: int = 8192) -> bytes:
        buf = bytearray(size)
        for i in range(430):
            buf[i] = (i * 37 + 11) & 0xFF
        # Bytes 430..481 remain zero (unused padding region)
        for i in range(482, size):
            buf[i] = (i * 19 + 5) & 0xFF
        return bytes(buf)

    def test_custom_ug_chunk2_header_and_roundtrip(self):
        raw = self._make_sample_raw(120000)
        ug, rprime, h0 = build_custom_ug(raw, version="9.0.0")

        self.assertEqual(len(h0), 52)
        self.assertEqual(ug[:52], h0)
        self.assertEqual(ug[1024:1076], h0)
        self.assertEqual(struct.unpack_from("<I", h0, 0)[0], 0x5459424C)
        self.assertEqual(struct.unpack_from("<I", h0, 20)[0], len(ug))
        self.assertEqual(struct.unpack_from("<I", h0, 40)[0], len(raw))
        self.assertEqual(sum(h0[:48]) & 0xFFFFFFFF, struct.unpack_from("<I", h0, 48)[0])

        xz = ug[564:]
        self.assertEqual(lzma.decompress(xz, format=lzma.FORMAT_XZ), rprime)
        self.assertEqual(rprime[:430], raw[:430])
        self.assertEqual(rprime[430:482], h0)
        self.assertEqual(rprime[482:], raw[482:])

    def test_custom_ug_rejects_nonzero_padding(self):
        raw = bytearray(self._make_sample_raw(4096))
        raw[450] = 0xAA
        with self.assertRaises(ValueError):
            build_custom_ug(bytes(raw))

    def test_standard_ug_roundtrip_and_sums(self):
        raw = self._make_sample_raw(16384)
        ug = build_standard_ug(raw, version="1.0.1")

        self.assertEqual(ug[:4], b"LBYT")
        self.assertEqual(struct.unpack_from("<I", ug, 20)[0], len(ug))
        self.assertEqual(struct.unpack_from("<I", ug, 40)[0], len(raw))
        self.assertEqual(sum(ug[:48]) & 0xFFFFFFFF, struct.unpack_from("<I", ug, 48)[0])

        xz = ug[564:]
        self.assertEqual(sum(xz) & 0xFFFFFFFF, struct.unpack_from("<I", ug, 52)[0])
        self.assertEqual(sum(raw) & 0xFFFFFFFF, struct.unpack_from("<I", ug, 52 + 256)[0])
        self.assertEqual(lzma.decompress(xz, format=lzma.FORMAT_XZ), raw)


if __name__ == "__main__":
    unittest.main()
