# ESPHome guide for LN882H Tuya smart plugs

This guide covers Kickstart setup, hardware pinout, power-meter calibration, LED modes, and safe HTTP OTA updates on LN882H plugs with the stock Tuya bootloader.

## Kickstart setup and AP+STA quirk

LibreTiny Kickstart (`kickstart-ln882h-tuya`) is a generic starter image with no relay, button, or LED pins configured. After flashing Kickstart, the outlet stays off and the LEDs stay dark until you configure pins or flash a device-specific build.

### Joining Wi-Fi from Kickstart

Kickstart release `v26.10.06` uses ESPHome `2026.9.1`, which predates `USE_WIFI_AP_EXCLUSIVE` for LN882X. The LN882H radio cannot run AP and STA modes at the same time.

1. Connect to the open `kickstart-ln882h-tuya` Wi-Fi network and open `http://192.168.4.1`.
2. Enter your 2.4 GHz SSID and password, then click **Save** (the scan list can be empty).
3. Wait 2 seconds after `/wifisave` returns `Saved. Connecting...`. The plug saves your credentials to flash, then fails to enable `AP+STA` mode and stops answering on `192.168.4.1`.
4. Unplug the plug for 5 seconds and plug it back in. On boot, ESPHome loads the saved credentials before starting the AP and joins your 2.4 GHz network in STA mode.

Custom builds compiled with ESPHome `2026.12.2` and LibreTiny `1.14.0` include `USE_WIFI_AP_EXCLUSIVE`.

### Flash backup and Pinscan

Once Kickstart is on your LAN, open `http://<PLUG_IP>/`:

- Download a full 2 MiB flash backup:

  ```bash
  curl -o flash_backup.bin "http://<PLUG_IP>/hub/flash_read"
  ```

- Use the Pinscan controls (`-> Pin`, `-> Pin Mode`, `-> Pin State`) with no load attached.
- Always set `-> Pin Mode` back to `INPUT` before changing `-> Pin`.
- Do not drive `PA08` or `PA09` (boot pins), or `PA12` and `PA07` (BL0937 pulse outputs).

## Confirmed WL2S (`LN882HK`) pinout

Verified live on Tuya product `uqehhcrmk5depvtl` (WL2S / `LN882HK`, 2 MiB flash):

| Function | GPIO | Polarity and notes |
|---|---|---|
| Relay | `PA11` | Active high (`RESTORE_DEFAULT_ON`) |
| Red LED | `PA00` | Active low (`inverted: true`) |
| Blue LED | `PA10` | Active low (`inverted: true`) |
| Button | `PA03` | Active low (`INPUT_PULLUP`, `inverted: true`) |
| BL0937 `CF` (Power) | `PA12` | `inverted: true` |
| BL0937 `CF1` (V/I) | `PA07` | `inverted: true` |
| BL0937 `SEL` | `PB03` | `inverted: true` |

`PA03` is shared with `UART0_RX`. Set `logger: baud_rate: 0` in your YAML so UART0 does not conflict with the button.

## BL0937 calibration

ESPHome's `hlw8012` defaults (`voltage_divider: 2351`, `current_resistor: 0.001`) read about 323 V to 326 V on 220 V mains on this board.

Use these starting values in `esphome/smartplug-ln882h-tuya.yaml`:

- `voltage_divider: 1600` (adjust per unit with `new_divider = current_divider * (actual_v / measured_v)`)
- `current_resistor: 0.001` (1 mOhm shunt resistor)
- `change_mode_every: 2` with `update_interval: 5s` so both Voltage and Current refresh every 10 seconds

## Button and LED modes

`esphome/smartplug-ln882h-tuya.yaml` implements six selectable LED modes in the local web UI (`LED Mode`) and on the physical button:

- **Single click:** toggle the power outlet relay.
- **Double click:** cycle LED modes (`Auto (Stock Tuya)`, `Steady Red`, `Fast Flash (Blue)`, `Slow Flash (Blue)`, `Both On`, `Off`).
- **5-second hold:** restart the plug.

In `Auto (Stock Tuya)` mode:

- Fallback AP active: blue LED flashes slowly (0.5 Hz).
- Connecting to Wi-Fi: blue LED flashes fast (4 Hz).
- Connected to Wi-Fi: blue LED is off and the red LED follows the relay state.

## Safe ongoing HTTP OTA updates

Do not use `esphome upload` or upload ESPHome's stock `firmware.uf2` while the stock Tuya bootloader is installed. The stock UF2 targets `part_table` (`0x006000`) and overwrites Tuya's `YTflash_table`.

Use `firmware-build/build_tuya_uf2.py` to wrap `raw_firmware.bin` as a standard `TYBL` UG inside an `ota`-only UF2 (`0x11A000` only):

```bash
esphome compile esphome/smartplug-ln882h-tuya.yaml

python3 firmware-build/build_tuya_uf2.py \
  --raw path/to/raw_firmware.bin \
  --out-dir out \
  --name smartplug \
  --host-check-ug path/to/host_check_ug

curl -i -F "update=@out/smartplug-tuya-ota.uf2" "http://<PLUG_IP>/update"
```

LibreTiny writes only the `ota` partition and reboots. The stock bootloader verifies all headers and checksums before it erases `app` (`0x007000`), then installs the new image. `boot`, `conf`, `flash_table`, and `ln_nvds` remain untouched.
