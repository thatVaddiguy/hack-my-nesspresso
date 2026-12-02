# What a Nespresso machine exposes: findings

Summary of community reverse engineering (not official Nespresso documentation),
cross-checked against each other. Verify on your own machine with
`python -m nespresso_hub.ble dump <address>`. Every raw byte is printed.

Sources:
- [renaudallard/homeassistant_nespresso_smart](https://github.com/renaudallard/homeassistant_nespresso_smart): decompiled Nespresso Smart app (Vertuo Next family, Vertuo Up, Barista, Expert)
- [bulldog5046/ha_nespresso_integration](https://github.com/bulldog5046/ha_nespresso_integration): Expert / Prodigio over BLE
- [farminf gist](https://gist.github.com/farminf/94f681eaca2760212f457ac59da99f23) / fsalomon/nespresso-expert-ble: Expert brew frames
- [Fortinet BSides Munich talk](https://filestore.fortinet.com/fortiguard/research/nespresso-bsidesmunich.pdf), [Pen Test Partners on Prodigio](https://www.pentestpartners.com/security-blog/hacking-the-nespresso-prodigio-and-jura-e8-coffee-machines)

## 1. Wi-Fi vs Bluetooth: where the machine actually listens

| | Wi-Fi | Bluetooth LE |
|---|---|---|
| Which machines | Vertuo Next, Pop+, Lattissima, Creatista, Vertuo Up (newer revisions) | All "connected" machines: Expert, Prodigio, Vertuo Next/Pop/Pop+/Lattissima/Creatista, Vertuo Up, Barista |
| What it's for | Outbound link to Nespresso's cloud (AWS IoT): firmware updates, remote descaling start, app sync | Local pairing, status, settings, brew commands |
| Local API | **None documented.** No open HTTP/MQTT service has been published; the machine is a cloud client. | Yes, a documented GATT protocol (below) |

So `wifi_scan.py` can *find* a Wi-Fi machine on your LAN (IP, MAC, hostname,
open ports) but all the data and settings in this project go over Bluetooth.
Run the hub on a computer or Raspberry Pi within Bluetooth range (~5–10 m).

## 2. Discovery

| Family | Advertised service UUID | Name pattern |
|---|---|---|
| Vertuo Next family + Expert/Prodigio ("Venus" GATT) | `06AA1910-F22A-11E3-9DAA-0002A5D5C51B` | `CV1_…`, `Vertuo_CV5_…`, `Expert&Milk_…`, `Prodigio_…` |
| Vertuo Up / Mini | `96600100-526E-4676-A11A-AF1EB848165B` | platform code MC1/MD1/MC2/MD2 |
| Barista | `65241910-0253-11E7-93AE-92361F002671` | W10/W11 |

Platform codes: Next CV1/DV1/CV3/DV3 · Pop CV2/DV2 · Pop+ CV6/DV6 · Lattissima DV5 · Creatista CV5.

## 3. Authentication

8-byte key ("CMID") written to `…3A41`. Official app: `'8' + first 15 hex chars of
SHA-1(random UUID)`. Pairing state at `…3A51`: 0 none, 1 temporary, 2 final, 3 undefined.
First-time onboarding: write `01` to `…3A61` (low TX power, stay within ~1 m), write key,
poll `…3A51` until it leaves 0/3.

**Machines have a limited number of pairing slots (~25 reported; a full table needs JTAG to clear).**
The hub stores its key in `~/.nespresso_hub/keys.json` and reuses it. To share the
Nespresso app's slot, pass your account's 32-hex `pairingKey` as `--seed`.

## 4. Data you can READ

| Data | Characteristic | Models | Notes |
|---|---|---|---|
| Machine state (ready, heating, brewing, descaling, power save, …; 27 states on Vertuo, 16 on Original) | `3A12` (notify) | all | Live push on change |
| Water tank empty | `3A12` | all except Vertuo Up | |
| Descaling needed | `3A12` | all | |
| Used-capsule container full | `3A12` | all | |
| Cleaning needed | `3A12` | Vertuo | |
| Error present | `3A12` | all | detail in `3A23` (layout undocumented, raw hex shown) |
| Milk frother running / milk unit state | `3A12` | Lattissima, Creatista | |
| Brewing unit closed / slider closed | `3A12` / `3A22` | Vertuo / Expert | |
| Capsule counter | `3A15` | Expert, Prodigio, Vertuo Next | `FFFF` = tracking off |
| Capsule stock + "stock low" | `3A12` bits 16–26 | Expert | >1000 = tracking off |
| Water hardness (0–4) | `3A44` byte 2 | all except Barista / Up | |
| Firmware, bootloader, hardware, connectivity versions | `3A21` | all | |
| Machine MAC | `3A21` bytes 8–13 | all | |
| Serial number | `3A31` | all | contains platform code |
| Current Wi-Fi config | `3A29` | Wi-Fi models | 60-byte record, raw |
| Pairing state | `3A51` | all | |

**Not available from the machine:** brew history, per-recipe counts, timestamps.
The hub *derives* history by logging every transition into `brewing` (recipe is known
when the hub issued the brew, otherwise "at machine"), plus descale / tank-empty /
container-full events.

## 5. Settings you can WRITE

| Setting | Frame | Models |
|---|---|---|
| Water hardness 0–4 | `3A44` ← `FF FF <level> FF` | Expert, Prodigio, Vertuo Next family |
| Capsule counter / stock (0–1000) | `3A15` ← 2-byte BE | Expert, Prodigio, Vertuo Next |
| Brew: ristretto/espresso/lungo/hot water/americano | `3A42` ← `03 05 07 04 00 00 00 00 <temp> <recipe>` | Expert, Prodigio (3 recipes), Vertuo Next |
| Brew temperature low/medium/high | byte 8: `01`/`00`/`02` | Expert only |
| Custom recipe (coffee ml + water ml) | `3A42` ← `01 10 08 00 00 01 <coffee BE16> 02 <water BE16>` then brew recipe `07` | Expert only |
| Stop brewing | `3A42` ← `03 06 01 02` | same as brew ("not always" honoured) |
| Bluetooth TX power low | `3A61` ← `01` | Venus GATT |
| Wi-Fi credentials | `3A19` | Wi-Fi models: **sent in clear text**, not implemented here |

Brew recipes: ristretto `00`, espresso `01`, lungo `02`, hot water `04`, americano `05`, custom `07`.
Remote brew is **rejected** by Vertuo Pop and Creatista (and by extension likely Lattissima).

## 6. NOT changeable over the connection

- Auto power-off / standby delay: bytes exist in `3A44` (always read `FF FF`), no write format known.
- Per-button cup volumes: programmed on the machine; Vertuo volumes come from the capsule barcode.
- Starting a descaling cycle: the app does this via the cloud (AWS IoT), not BLE.
- Factory reset: physical only (Vertuo Next/Pop: close head, press button 3× within 2 s).

## 7. Caveats

- Two sources disagree on bit 4 of status byte 0 (error vs capsule jam). The hub treats it as "error present".
- Bit numbering is LSB-first for Vertuo and MSB-first for Expert. This is encoded in `protocol.py` and covered by tests using the worked example from the app decompilation.
- Custom recipe ml limits (15–300 coffee, 0–300 water) are the hub's safety rails, not documented machine limits.
