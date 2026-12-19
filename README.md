# CM3-HM scale for Home Assistant

A custom integration for the **CM3-HM** body composition scale
(made by ICOMON). The scale does not need a connection or pairing: it sends every
measurement in its Bluetooth advertisements. This integration listens passively.
It decodes weight and impedance and computes body composition with the same
algorithm as the vendor's app (ICOMON "WLA07").

Everything runs locally. No cloud account and no extra Python packages are needed.

## Features

* Auto-discovery of the scale through the Home Assistant Bluetooth integration. Works with
  local adapters and ESPHome / Shelly Bluetooth proxies, because passive scanning is enough.
* Weight is rounded the way the scale displays it (0.1 kg steps on the CM3-HM).
* The integration waits up to 5 s after the stable weight for the impedance (bare feet on
  the electrodes) before it computes body composition.
* Sensors:

  | Sensor | Unit | Notes |
  |---|---|---|
  | Weight | kg | |
  | Live weight | kg | disabled by default, changes while you stand on the scale |
  | Impedance | Ω | diagnostic, already corrected like the app does |
  | Heart rate | bpm | disabled by default, only on models that measure it |
  | BMI | kg/m² | needs a height |
  | Body fat, Muscle, Skeletal muscle, Subcutaneous fat, Body water, Protein | % | need the full profile and impedance |
  | Visceral fat | level | |
  | Bone mass, Lean body mass, Target weight | kg | |
  | Basal metabolic rate | kcal | |
  | Body age | years | |
  | Obesity degree | % | weight / standard weight × 100 |
  | Last measurement | timestamp | |

* The last measurement survives restarts. If you change the profile, the integration
  recalculates the values from the stored raw weight and impedance.
* Every measurement also fires an event (see *Several people on one scale*).

## Installation

### HACS
1. In HACS, open **Integrations → ⋮ → Custom repositories** and add this repository as an *Integration*.
2. Install **CM3-HM Scale** and restart Home Assistant.

### Manually
Copy `custom_components/cm3hm` to `<config>/custom_components/` and restart.

## Setup

1. Make sure the **Bluetooth** integration is set up, or an ESPHome Bluetooth proxy is
   within range of the scale.
2. Step on the scale to wake it. Home Assistant shows a *Discovered* card. You can also add the
   integration manually: **Settings → Devices & services → Add integration → CM3-HM**.
3. Enter the profile:
   * **Height** (cm) is required for BMI.
   * **Year of birth** and **sex** are required for body composition. **Month of birth**
     is optional. Age is computed on each measurement day, counting the birthday as the
     1st of the month (mid-year if no month is set), so it is never more than a month off
     (half a year without a month).
   * **Min/Max weight** (optional) sets the range of weights this profile accepts. A
     measurement outside the range does not update the sensors.

You can change the profile later with **Configure**.

## Several people on one scale

One config entry exists per scale, so the sensors belong to one profile. The min/max weight
range keeps other people's weights out. For other household members, use the
`cm3hm_measurement` event, which fires for **every** measurement (also out-of-range
ones):

```yaml
event_type: cm3hm_measurement
data:
  address: "AA:BB:CC:DD:EE:FF"
  timestamp: 1766131200.0   # unix seconds
  weight_kg: 74.8
  impedance: 550.0          # null when the measurement had no impedance
  heart_rate: null
```

Example: write it to an `input_number` for a second person:

```yaml
automation:
  - alias: "Scale → partner"
    triggers:
      - trigger: event
        event_type: cm3hm_measurement
    conditions:
      - "{{ 45 <= trigger.event.data.weight_kg <= 60 }}"
    actions:
      - action: input_number.set_value
        target: { entity_id: input_number.partner_weight }
        data: { value: "{{ trigger.event.data.weight_kg }}" }
```

## How it works / protocol notes

The scale advertises manufacturer data with company id low byte `0xAC`. The second id
byte is an XOR key. The data is the 6-byte MAC followed by 6 obfuscated payload bytes. The
payload is XORed with the key and has a 5-bit checksum and a frame type:

* `0xAD` weight frame: 18-bit grams, scale division, unit, stable flag and capability bits.
* `0xA6` / `0xAF` impedance frames (with optional heart rate).

`cm3hm.py` has no Home Assistant dependencies. It holds the decoder and a port of the
WLA07 body composition algorithm, which was checked against the native library from the
vendor app. The port matched on several thousand test cases with no differences. The same
code is in the standalone `cm3hm_scale.py` script.

## Limitations

* **Adults only**: the app uses a different standard-weight table for people under 18,
  and that table is not ported. Target weight and obesity degree are only correct for adults.
* Only the CM3-HM (broadcast scale, WLA07) was tested. Other ICOMON broadcast scales may
  decode, but they could use other body composition algorithms.
* Body composition values are estimates from bioimpedance, the same values the app shows. They are
  not medical measurements.

## Standalone script

`cm3hm_scale.py` reads the scale without Home Assistant, on any machine that
[bleak](https://github.com/hbldh/bleak) supports (Linux, macOS, Windows):

```sh
pip install bleak
python cm3hm_scale.py --height 170 --age 30 --sex male          # print every measurement
python cm3hm_scale.py --height 170 --age 30 --sex male --json --once
python cm3hm_scale.py --decode ACA011223344556620A184900DA2     # decode one raw advertisement
python cm3hm_scale.py --selftest
```

Other options: `--mac` (only accept one scale), `--timeout`, `--debug` (dump every frame).

## Development

```sh
pip install pytest-homeassistant-custom-component aiousbwatcher pyserial
pytest
```

Not affiliated with ICOMON or any scale vendor.
