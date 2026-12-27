# Research findings and conversion story

This document summarizes what was ruled out, how the LN882H LAN OTA quirks were found, and why each workaround works.

If you are adapting these tools for another Tuya LN882H model, start here before testing on hardware.

## 1. Why older Wi-Fi tools do not apply to LN882H

- **`tuya-convert`** targets old ESP8266 firmware with a weak pairing PSK. Tuya patched that flow years ago.
- **`tuya-cloudcutter`** exploits a `token` buffer overflow in `__udp_ap_v3` (`ap_netcfg.c`, UDP 6669). Exploitation requires per-firmware gadget addresses, and all public profiles target Beken or Realtek chips. Tuya patched this overflow in 2022 builds. Seeing gateway IP `192.168.176.1` in AP mode does not prove whether UDP 6669 is patched.
- **`lightleak`** extends the same UDP 6669 overflow to dump flash over UDP. Its stager relies on Beken Fast Connect Info (FCI) flash layout and XiP CRC blocks, so it does not apply to Lightning LN882H.
- **Public LAN OTA references:** ZDI-25-327 (CVE-2025-5748) documented LAN OTA exposure on Tuya SDK builds, and `UnTuyaOS3` implemented the AP-v4 (`0x16`/`0x17`) and LAN OTA (`0x1A`/`0x1B`/`0x1C`) flow for BK7231N and RTL8720CF. No public compatibility data existed for LN882H.

## 2. Finding 1: Stock LN882H firmware accepts LAN OTA, but only in Tuya UG format

Testing on a Tuya LN882HK smart plug (local protocol v3.5, stock firmware 1.0.4) established two facts:

1. After a normal v3.5 `localKey` handshake (`0x03`, `0x04`, `0x05`) on TCP 6668, the plug accepts `LAN_OTA_START` (`0x1A`, `otaChannel: 0`) and requests firmware in 1024-byte `LAN_OTA_DATA` (`0x1B`) blocks.
2. Sending LibreTiny's native Lightning OTA image (`02 00 00 00 ...`, `.ota.bin`) fails immediately. Stock LN882H firmware requires a **Tuya `TYBL` UG container**:
   - 52-byte `struct ota_header` starting with magic `0x5459424C` (`LBYT`), `ota_type = 2` (XZ), `ota_dest = "app"`, file length, raw length, and header byte sum.
   - 512-byte check block holding the 32-bit byte sums of the XZ stream and the decompressed raw app.
   - XZ stream compressed with CRC32 and a dictionary size of 4 KiB or less.

## 3. Finding 2: The stock 1.0.4 chunk-2 header precheck quirk

When a standard Tuya UG image was sent over LAN OTA, the plug accepted chunk 1 (bytes `0..1023`), then aborted on chunk 2 (bytes `1024..2047`) with `ota data proc failed`.

Short staging probes that stopped after 1, 2, or 3 chunks (without sending `0x1C`) isolated the cause:

- Stock 1.0.4 runs its 52-byte `TYBL` header precheck (magic and header byte sum) on **chunk 1** (`0..51`).
- It then runs the same header precheck a second time on **chunk 2** (`1024..1075`).
- In a normal XZ-compressed UG file, bytes `1024..1075` are arbitrary compressed data, so the chunk-2 precheck fails.
- When bytes `1024..1075` were replaced with a valid `TYBL` header, the plug accepted chunk 2 and requested chunk 3. Chunks 3 and onward accepted normal payload bytes.

## 4. Finding 3: Satisfying both the chunk-2 precheck and the XZ bootloader

The stock bootloader still decompresses the entire XZ stream and verifies all checksums before erasing `app`. Simply overwriting bytes `1024..1075` in a compressed file would corrupt the XZ stream.

`firmware-build/build_custom_ug.py` solves both constraints at once:

1. UG offset `1024` sits at offset `460` inside the XZ payload (`1024 - 564 = 460`).
2. Using uncompressed LZMA2 chunks makes XZ stream offsets map linearly to decompressed output offsets:
   - Chunk 1 (`S[27:457]`) emits raw app bytes `0..429`.
   - Chunk 2 (`S[460:512]`, exact UG bytes `1024..1075`) emits a verbatim copy of the 52-byte `TYBL` header `H0`.
   - Subsequent 64 KiB uncompressed LZMA2 chunks emit raw app bytes `482..end`.
3. Because every chunk length is fixed, `len(S)` does not depend on the byte values inside `H0`. There is no circular dependency between length, header sum, and payload sum.
4. When the bootloader decompresses the stream, `H0` lands at raw app offset `430..481`. In LibreTiny `generic-ln882h-tuya` images, bytes `430..481` are unused zero padding between the Cortex-M4F vector table and `.text`.

Before any bytes were sent to hardware, `firmware-build/host_check_ug.c` (compiled with the vendor's `xz_lib` from `tuya/TuyaOpen-ln882h`) verified header sums, XZ sums, 4 KiB-dictionary decompression, and raw app sums offline.

## 5. Finding 4: End-of-transfer tail behavior on stock 1.0.4

During full transfers of both Kickstart (506 chunks) and custom ESPHome (517 chunks), the plug requested every chunk up to the final byte. Right after the last short chunk, stock 1.0.4 returned `ota data proc failed` and did not send `0x1C` or auto-reboot.

The complete `TYBL` UG was already written to the `ota` partition (`0x11A000`). A single 5-second power cycle triggered the stock Tuya bootloader, which verified all sums, decompressed the app into `0x007100`, cleared the `ota` header, and booted the new firmware. This also confirmed that the stock bootloader on these units does not enforce `SIG=TUYA,` signature checks.

## 6. Finding 5: Kickstart AP+STA bug and safe ongoing ESPHome OTAs

Three findings after the first conversion shaped the final workflow:

1. **Kickstart (`ESPHome 2026.9.1`) AP+STA failure:** Calling `/wifisave` in AP mode saves credentials to flash (`global_preferences->sync()`), then tries to enable `WIFI_MODE_APSTA`. LibreTiny's `WiFiGeneric.cpp` rejects `AP+STA` on LN882H and wedges the AP IP stack. Power-cycling the plug once causes it to load the saved credentials before starting the AP and join Wi-Fi cleanly. ESPHome `2026.12.2` fixes this with `USE_WIFI_AP_EXCLUSIVE`.
2. **Why default ESPHome UF2 breaks the stock bootloader:** A full 2 MiB flash backup via `/hub/flash_read` confirmed that the stock Tuya bootloader reads `YTflash_table` at `0x006000` and `0x006800`. Standard `generic-ln882h-tuya` UF2 images from ESPHome include a Lightning SDK `part_table` targeting `0x006000`, which would overwrite `YTflash_table`.
3. **Repeatable HTTP OTA via `ota`-only UF2 (`build_tuya_uf2.py`):** LibreTiny's `lt_ota.c` writes raw UF2 payload blocks straight into the target partition and calls `lt_ota_switch()` without rejecting `TYBL` headers. Wrapping a standard compressed `TYBL` UG into a single-partition `device:ota`-only UF2 lets `POST /update` write directly to `0x11A000` and hand off safely to the stock Tuya bootloader.

## 7. Direct one-shot conversion on a second unit

Because ESPHome `generic-ln882h-tuya` `raw_firmware.bin` builds also have 52 zero bytes at `430..481`, a second identical plug was flashed directly to calibrated ESPHome `2026.12.2`. The entire LAN OTA transfer took 18 seconds and skipped Kickstart. After one power cycle, TCP 6668 closed, HTTP port 80 and ESPHome API port 6053 came up, and voltage readings matched the calibrated first unit within 0.2%.
