# Tuya LN882H LAN OTA protocol and UG format

This document describes the flash layout, OTA container format, and stock firmware 1.0.4 behavior observed on Tuya LN882H (2 MiB) smart plugs.

## Flash partition map

Confirmed from a full 2 MiB flash read of a converted WL2S (`LN882HK`) plug:

| Address | Size | Partition | Purpose |
|---|---|---|---|
| `0x000000` | 24 KiB | `boot` | Stock Tuya `TYBL` bootloader |
| `0x006000` | 2 KiB | `conf` | Tuya config (`YTflash_table` pointer to `0x6800`) |
| `0x006800` | 2 KiB | `flash_table` | Tuya partition table (`boot`, `conf`, `app`, `ota`, `tuya_data`) |
| `0x007000` | 1100 KiB | `app` | Application image; `0x007000` to `0x0070FF` is blank `0xFF`, code starts at `0x007100` |
| `0x11A000` | 672 KiB | `ota` | Staging area for `TYBL` UG images |
| `0x1C2000` | 12 KiB | `ln_nvds` | Lightning NVDS (`NVDS[Ver 1.0]`) |
| `0x1C5000` | 16 KiB | `ln_kv` | Lightning KV store |
| `0x1C9000` | 32 KiB | `kvs` | ESPHome preferences |
| `0x1D1000` | 104 KiB | `userdata` | Tuya user data |
| `0x1EB000` | 84 KiB | `tuya` | Encrypted Tuya KV storage |

## Tuya LAN OTA flow (v3.5)

Stock firmware listens on TCP port 6668 and uses Tuya local protocol v3.5.

1. Complete the standard `0x03`, `0x04`, and `0x05` session handshake with the device's 16-byte `localKey`.
2. Send `LAN_OTA_START` (`0x1A`) with `otaChannel: 0`, `otaFileLen`, `otaVersion`, and `fileHmac`.
   - `fileHmac` is `HMAC-SHA256(localKey, UPPER_HEX(SHA256(image)))` as 64 uppercase hex characters.
3. Answer each `LAN_OTA_DATA` (`0x1B`) request with the requested `file_offset` and `data_block_len` (1024 bytes per chunk).
4. After the final chunk, the plug can send `LAN_OTA_END` (`0x1C`) or abort with `ota data proc failed`.

### End-of-transfer behavior on stock 1.0.4

On stock firmware 1.0.4, the device receives all chunks up to the final byte, then often replies `ota data proc failed` without sending `0x1C` or rebooting.

Because all chunks are already written to `0x11A000`, a 5-second power cycle triggers the stock bootloader. The bootloader validates the `TYBL` header and checksums, decompresses the image to `0x007100`, erases the `ota` header, and boots the new app.

## Tuya TYBL UG container format

Stock LN882H firmware expects a Tuya UG container, not a raw Lightning SDK OTA image (`02 00 00 00 ...`).

| Offset | Length | Field |
|---|---|---|
| `0` | 52 bytes | `struct ota_header`: magic `0x5459424C` (`LBYT`), header length `52`, `ota_type = 2` (XZ), `ota_dest = "app"`, `ota_file_len`, version, `raw_data_len`, and 32-bit byte sum of bytes `0..47` |
| `52` | 512 bytes | Check descriptor: 32-bit byte sum of the XZ payload at offset `0`, 32-bit byte sum of the raw app at offset `256` |
| `564` | variable | XZ stream using CRC32 check and an LZMA2 dictionary size of 4 KiB or less |

The total UG size must fit inside the 672 KiB `ota` partition (`688,128` bytes).

## Chunk-2 header precheck workaround

On stock 1.0.4, the OTA receiver checks a valid 52-byte `struct ota_header` (`H0`) at chunk 1 (offset `0..51`) and checks it again at chunk 2 (offset `1024..1075`). A normal XZ stream has arbitrary compressed bytes at offset `1024..1075`, so the receiver aborts on chunk 2.

UG offset `1024` equals XZ stream offset `460` (`1024 - 564 = 460`). `firmware-build/build_custom_ug.py` builds a valid XZ stream from uncompressed LZMA2 chunks so stream offsets map directly to output offsets:

- `S[0:27]`: 12-byte XZ stream header, 12-byte block header, and 3-byte LZMA2 chunk-1 header.
- `S[27:457]`: first 430 bytes of `raw_firmware.bin` (`RAW[0:430]`).
- `S[457:460]`: 3-byte LZMA2 chunk-2 header (length 52).
- `S[460:512]` (UG bytes `1024..1075`): exact copy of `H0`.
- `S[512:]`: remaining app bytes (`RAW[482:]`) in 64 KiB uncompressed LZMA2 chunks, followed by CRC32, XZ index, and footer.

Because chunk lengths are fixed, `len(S)` does not depend on the byte values inside `H0`. When the bootloader decompresses the stream, `H0` lands at raw offset `430..481`. In LibreTiny `generic-ln882h-tuya` builds, bytes `430..481` are unused zero padding between the vector table and code. `build_custom_ug.py` refuses to run if `RAW[430:482]` contains any non-zero byte.

## Offline verification with `host_check_ug`

`firmware-build/host_check_ug.c` runs the same header, byte-sum, and 4 KiB-dictionary XZ checks as the stock Tuya LN882H bootloader.

Compile it against `tuya_bootloader/boot/src/xz_lib` from `tuya/TuyaOpen-ln882h`, then verify any UG image before flashing:

```bash
./host_check_ug out/smartplug-custom.ota.ug.bin out/smartplug-custom.raw.bin
```

A valid image prints `UG_ACCEPTED` and exits with status `0`.
