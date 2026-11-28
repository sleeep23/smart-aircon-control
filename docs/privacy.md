# Privacy: camera frames never leave the vision loop

A camera pointed at people raises two questions: can someone watch through it,
and is footage kept anywhere. The design answers both by keeping pixels inside
one place and sending only numbers everywhere else.

```
camera ─► vision loop (latest frame only, memory) ─► policy ─► Arduino
              │                                       │
              └─► preview (filtered, loopback only)   └─► logs (JSON: coordinates, decisions)
```

| Data | Where | Kept | Leaves the laptop |
|---|---|---|---|
| Camera frame | vision loop memory | latest frame only | never |
| Preview JPEG | `/stream.mjpg` on `127.0.0.1` | not stored | never (loopback only) |
| Track coordinates, class | policy | while running | to Arduino as sector/angle commands only |
| Decision log | `runs/<session>/` JSONL | rotated, size/age budget | only if a user copies it |
| Thermal frame (32×24) | vision loop memory | latest frame only | never |

Enforced by code, and covered by `tests/test_privacy.py`:

* the web server binds `127.0.0.1` and rejects non-loopback `Host` headers; POSTs need a per-run token;
* nothing writes frames to disk in live mode (the log directory holds only JSON/JSONL);
* the Arduino link carries `V/S/H/X` command lines, never images.

## Preview modes (`--preview`)

| Mode | What the dashboard shows | Use |
|---|---|---|
| `pixelate` (default) | whole frame as a coarse mosaic (24 cells wide) + crisp overlay | normal operation, demos |
| `schematic` | overlay on a flat background, no camera pixels | shared screens, recordings |
| `off` | nothing; `/stream.mjpg` returns 404, control keeps running | privacy-first operation |
| `full` | raw frame | calibration only |

Pixelation covers the whole frame rather than detected people, so a person the
detector misses is still unidentifiable.

![Pixelated preview on a CEPDOF clip](assets/privacy_pixelate_preview.png)

```bash
aircon-web --camera 0 --algorithm yolo26n_v2 --weights yolo26n.pt --classes person --preview off
```

## Thermal-only sensing (`--algorithm thermal_v2`)

The MLX90640 (32×24) cannot resolve a face, so it is the privacy-first sensor.
`ThermalPersonDetector` splits warm blobs by peak temperature:

* person: `28 ≤ peak < 38 °C` (`--person-temp`), above background by ≥ 2.5 K
* heat source: `peak ≥ 45 °C` (`--hot-above`); fed to the objective model every frame
* in between, and the warm ring around anything hotter than a person: ignored

A person touching a stove merges with it and is lost rather than a stove being
taken for a person. Trade-off: no class detail (a dog is a "person"), coarse
position. Measure it against RGB with the same trial protocol before relying on it.

```bash
# replay a recorded session
aircon-web --thermal-npz recordings/<session>/thermal/thermal_raw.npz --algorithm thermal_v2
# live: an ESP32/RP2040 streams "T,<768 comma-separated °C>" lines (Uno lacks the ~20 KB RAM the driver needs)
aircon-web --thermal-serial /dev/cu.usbmodem1101 --algorithm thermal_v2 --preview schematic
```

## Checking it yourself

```bash
lsof -nP -iTCP -sTCP:LISTEN | grep python      # expect 127.0.0.1:<port> only
find runs/<session> -type f | sed 's/.*\.//' | sort | uniq -c   # expect json/jsonl/lock only
```

## Not covered by software

If the laptop's OS is compromised, the attacker can open the camera directly.
A product would add a lens shutter and a camera LED wired to the sensor power,
and keep the vision chip without a network interface, linked to the Wi-Fi chip
by a command-only serial line.
