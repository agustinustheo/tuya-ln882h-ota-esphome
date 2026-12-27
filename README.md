<div align="center">
  <img src="docs/logo.svg" alt="tuya-ln882h-ota-esphome logo" width="88" height="88" />
  <h1>tuya-ln882h-ota-esphome</h1>
  <p>Flash Tuya LN882H smart plugs to ESPHome over Wi-Fi without opening the case or soldering UART.</p>
  <p>
    <a href="https://github.com/agustinustheo/tuya-ln882h-ota-esphome/actions/workflows/docs.yml"><img src="https://github.com/agustinustheo/tuya-ln882h-ota-esphome/actions/workflows/docs.yml/badge.svg" alt="docs" /></a>
    <a href="https://github.com/agustinustheo/tuya-ln882h-ota-esphome/actions/workflows/tests.yml"><img src="https://github.com/agustinustheo/tuya-ln882h-ota-esphome/actions/workflows/tests.yml/badge.svg" alt="tests" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license" /></a>
  </p>
</div>

## Tested hardware

Tested on WL2S (LN882HK, 2 MiB flash) power-metering plugs running Tuya local protocol v3.5 and stock firmware 1.0.4.

See [docs/research-and-findings.md](docs/research-and-findings.md) for the discovery story and [docs/protocol.md](docs/protocol.md) for the UG format and bootloader details.

## Requirements

- A Tuya LN882H plug on your local network and its 16-byte `localKey`.
- Python 3.11 or newer with the packages in `requirements.txt`.
- `lpv35.py` from [wulfftech/tuya-devices-research](https://github.com/wulfftech/tuya-devices-research) placed in `tools/` or on `PYTHONPATH` (not included here due to license terms).
- ESPHome 2026.12 or newer and `ltchiptool` to build custom firmware and UF2 OTA images.

## Quick start

Unplug any load from the smart plug before you flash it. A failed flash can require serial UART recovery.

### Path A: Flash custom ESPHome directly

Use this path if your plug matches the confirmed WL2S pinout in `docs/esphome-guide.md`.

1. Copy `esphome/secrets.yaml.example` to `esphome/secrets.yaml` and add your 2.4 GHz Wi-Fi credentials.
2. Compile the firmware with ESPHome:

   ```bash
   esphome compile esphome/smartplug-ln882h-tuya.yaml
   ```

3. Build a custom Tuya UG image from `raw_firmware.bin`:

   ```bash
   python3 firmware-build/build_custom_ug.py \
     --raw path/to/raw_firmware.bin \
     --output out/smartplug-custom.ota.ug.bin \
     --out-raw out/smartplug-custom.raw.bin
   ```

4. Check the image offline with `host_check_ug` (see `docs/protocol.md`).
5. Optional: test chunk-2 acceptance without sending the full file:

   ```bash
   python3 tools/lan_ota.py \
     --host <PLUG_IP> \
     --key-file /path/to/local_key.txt \
     --image out/smartplug-custom.ota.ug.bin \
     --max-chunks 3
   ```

6. Stream the full image to the plug:

   ```bash
   python3 tools/lan_ota.py \
     --host <PLUG_IP> \
     --key-file /path/to/local_key.txt \
     --image out/smartplug-custom.ota.ug.bin
   ```

7. If the plug does not reboot on its own after all chunks finish, unplug it for 5 seconds and plug it back in. The stock bootloader validates the staged image, flashes `app`, and boots ESPHome.

### Path B: Flash Kickstart first

Use this path on an unknown LN882H board if you want a full flash backup and GPIO Pinscan before building ESPHome.

1. Download the `ln882h-tuya` raw app binary from [libretiny-eu/esphome-kickstart](https://github.com/libretiny-eu/esphome-kickstart).
2. Wrap it with `firmware-build/build_custom_ug.py` and flash it using `tools/lan_ota.py`.
3. Follow `docs/esphome-guide.md` to join the plug to your Wi-Fi, back up the 2 MiB flash via `/hub/flash_read`, and scan pins.

## Ongoing ESPHome OTA updates

Do not upload ESPHome's default `firmware.uf2` or run `esphome upload` on a plug that still uses the stock Tuya bootloader. That UF2 includes a Lightning SDK partition table for `0x006000` and overwrites Tuya's `YTflash_table`.

Wrap `raw_firmware.bin` as a standard `TYBL` UG inside a single-partition `ota`-only UF2 instead:

```bash
python3 firmware-build/build_tuya_uf2.py \
  --raw path/to/raw_firmware.bin \
  --out-dir out \
  --name smartplug \
  --host-check-ug path/to/host_check_ug

curl -i -F "update=@out/smartplug-tuya-ota.uf2" "http://<PLUG_IP>/update"
```

The plug writes the `TYBL` UG to `0x11A000` and reboots. The stock bootloader checks all sums before it erases `0x007000`, then installs the update.

## Repository layout

```text
.
├── README.md
├── requirements.txt
├── docs/
│   ├── research-and-findings.md          # Discovery story, dead ends ruled out, and why each trick works
│   ├── protocol.md                       # Flash map, TYBL UG format, and chunk-2 workaround
│   └── esphome-guide.md                  # Kickstart quirks, WL2S pinout, calibration, and OTA
├── esphome/
│   ├── smartplug-ln882h-tuya.yaml        # ESPHome config with relay, LED modes, button, and BL0937
│   └── secrets.yaml.example              # Wi-Fi credentials template
├── firmware-build/
│   ├── build_custom_ug.py                # Builds chunk-2-safe Tuya UG images for stock 1.0.4
│   ├── build_tuya_uf2.py                 # Wraps TYBL UG images into ota-only UF2 files
│   ├── host_check_ug.c                   # Host replica of the Tuya LN882H bootloader checks
│   └── adapter_mem_host.c                # Host memory shim for Tuya xz_lib
├── tools/
│   ├── lan_ota.py                        # Tuya v3.5 LAN OTA sender and chunk-probe tool
│   └── ln882h_wifi_flash.py              # AP-v4 schema and LAN OTA protocol helpers
└── tests/
    └── test_builders.py                  # Unit tests for UG image builders
```

## Documentation lint and tests

```bash
vale --config=.github/vale/.vale.ini README.md docs/
python3 -m unittest discover -s tests -v
```

## Ignored files

Firmware binaries (`.bin`, `.uf2`, `.xz`), local keys, and `esphome/secrets.yaml` are excluded in `.gitignore`. Keep keys and credentials out of git.

## License

MIT. See [LICENSE](LICENSE).
